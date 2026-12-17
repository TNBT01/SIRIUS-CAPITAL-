from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base, get_db
from app.main import app
from app.models import Company, Instrument, MarketCandleAdjusted, TechnicalPatternResult
from app.services.technical_detections import persist_daily_patterns


@pytest.mark.asyncio
async def test_technical_detections_are_read_only_and_paginated(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'detections.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    isin = "INE009A01021"
    with sessions() as db:
        db.add(Company(isin=isin, legal_name="Infosys Limited"))
        persist_daily_patterns(db, company_isin=isin, rows=[], readiness_approved=False,
                               block_reasons=["no_approved_adjusted_series"], as_of=date(2026, 11, 23),
                               detected_at=datetime(2026, 11, 23, 14, tzinfo=timezone.utc))
        db.commit()

    def override_get_db():
        with sessions() as db:
            yield db

    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            first = await client.get(f"/api/v1/companies/{isin.lower()}/technical-detections?limit=1")
            assert first.status_code == 200
            assert first.json()["total"] == 3
            assert first.json()["items"][0]["state"] == "DATA_BLOCKED"
            assert first.json()["items"][0]["production_qualification_enabled"] is False
            blocked_chart = await client.get(
                f"/api/v1/technical-detections/{first.json()['items'][0]['identity_sha256']}/chart-evidence"
            )
            assert blocked_chart.status_code == 200
            assert blocked_chart.json()["matched"] is False
            assert blocked_chart.json()["candles"] == []
            page = await client.get(f"/api/v1/companies/{isin}/technical-detections?pattern=VCP&offset=1")
            assert page.json()["total"] == 2
            assert page.json()["items"][0]["pattern"] == "VCP"
            assert (await client.get(f"/api/v1/companies/{isin}/technical-detections?pattern=IPO_BASE")).status_code == 422
            with sessions() as db:
                assert db.query(TechnicalPatternResult).count() == 3
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous
        engine.dispose()


@pytest.mark.asyncio
async def test_detection_chart_returns_only_the_verified_hashed_adjusted_input(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'chart-evidence.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    isin, instrument_key = "INE009A01021", "NSE_EQ|FIXTURE"
    bars = []
    with sessions() as db:
        db.add(Company(isin=isin, legal_name="Infosys Limited"))
        db.flush()
        db.add(Instrument(
            instrument_key=instrument_key, company_isin=isin, exchange="NSE", segment="NSE_EQ",
            instrument_type="EQ", trading_symbol="FIXTURE", name="Fixture", active_in_latest_master=True,
            symbol_history=[], instrument_master_object_hash="a" * 64, source="fixture",
        ))
        for offset in range(3):
            candle_date = date(2026, 11, 20) + timedelta(days=offset)
            timestamp = datetime.combine(candle_date, datetime.min.time(), tzinfo=timezone.utc)
            bar = {
                "date": candle_date, "candle_timestamp": timestamp, "open": 100 + offset,
                "high": 102 + offset, "low": 99 + offset, "close": 101 + offset,
                "volume": 1000 + offset, "source": "fixture", "series_hash": "b" * 64,
                "policy_version": "fixture_v1", "raw_series_input_hash": "c" * 64,
            }
            bars.append(bar)
            db.add(MarketCandleAdjusted(
                company_isin=isin, instrument_key=instrument_key, timeframe="1D",
                candle_timestamp=timestamp, candle_date=candle_date,
                open=Decimal(str(bar["open"])), high=Decimal(str(bar["high"])),
                low=Decimal(str(bar["low"])), close=Decimal(str(bar["close"])),
                volume=Decimal(str(bar["volume"])), source="fixture", policy_version="fixture_v1",
                policy_hash="d" * 64, raw_series_input_hash="c" * 64, series_hash="b" * 64,
                series_object_hash="e" * 64, verification_state="verified", corporate_actions_applied=[],
            ))
        persist_daily_patterns(db, company_isin=isin, rows=bars, readiness_approved=True)
        db.commit()
        detection = db.query(TechnicalPatternResult).first()
        identity = detection.identity_sha256

    def override_get_db():
        with sessions() as db:
            yield db

    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(f"/api/v1/technical-detections/{identity}/chart-evidence")
            assert response.status_code == 200
            evidence = response.json()
            assert evidence["matched"] is True
            assert evidence["price_basis"] == "policy_adjusted"
            assert evidence["verification_states"] == ["verified"]
            assert [row["date"] for row in evidence["candles"]] == [bar["date"].isoformat() for bar in bars]

            with sessions() as db:
                candle = db.query(MarketCandleAdjusted).order_by(MarketCandleAdjusted.candle_date).first()
                candle.verification_state = "needs_review"
                db.commit()
            unverified = await client.get(f"/api/v1/technical-detections/{identity}/chart-evidence")
            assert unverified.status_code == 200
            assert unverified.json()["matched"] is False
            assert unverified.json()["reason"] == "adjusted_series_verification_not_ready"
            assert unverified.json()["candles"] == []

            with sessions() as db:
                candle = db.query(MarketCandleAdjusted).order_by(MarketCandleAdjusted.candle_date).first()
                candle.verification_state = "verified"
                candle.close = Decimal("101.5")
                db.commit()
            mismatch = await client.get(f"/api/v1/technical-detections/{identity}/chart-evidence")
            assert mismatch.status_code == 200
            assert mismatch.json()["matched"] is False
            assert mismatch.json()["reason"] == "input_series_hash_changed"
            assert mismatch.json()["candles"] == []
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous
        engine.dispose()
