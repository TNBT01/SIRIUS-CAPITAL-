import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import app.services.market_history as market_history
import app.services.scheduler as scheduler
from app.adapters.upstox import UpstoxMarketDataAdapter
from app.config import Settings
from app.db import Base, get_db
from app.main import app
from app.models import CollectionJob, Company, FetchEvent, FinancialFact, Instrument, MarketCandleAdjusted, MarketCandleRaw
from app.storage.object_store import LocalObjectStore


ISIN = "INE999Z01018"
INSTRUMENT_KEY = f"BSE_EQ|{ISIN}"
MASTER_ROW = {
    "isin": ISIN,
    "exchange": "BSE",
    "segment": "BSE_EQ",
    "instrument_type": "A",
    "instrument_key": INSTRUMENT_KEY,
    "trading_symbol": "FIXTURECO",
    "name": "Fixture Listed Company",
}


class ImmediateLimiter:
    async def reserve(self, db, **fields):
        event = FetchEvent(**fields, outcome="started", attempted_at=datetime.now(timezone.utc))
        db.add(event)
        db.commit()
        db.refresh(event)
        return event


@pytest.mark.asyncio
async def test_daily_candle_api_worker_persists_only_reviewable_raw_data(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'market_history.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    store = LocalObjectStore(tmp_path / "objects")
    master_body = json.dumps([MASTER_ROW]).encode()
    master_hash = store.put_bytes(master_body).sha256
    with sessions() as db:
        db.add(Company(isin=ISIN, legal_name="Fixture Listed Company"))
        db.add(Instrument(
            instrument_key=INSTRUMENT_KEY,
            company_isin=ISIN,
            exchange="BSE",
            segment="BSE_EQ",
            instrument_type="A",
            trading_symbol="FIXTURECO",
            name="Fixture Listed Company",
            active_in_latest_master=True,
            symbol_history=[{"symbol": "FIXTURECO", "observed_at": "2026-11-24T00:00:00+00:00"}],
            instrument_master_object_hash=master_hash,
            source="upstox",
        ))
        db.commit()

    def override_get_db():
        with sessions() as db:
            yield db

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    secret = "fixture-upstox-token"
    response_body = json.dumps({
        "status": "success",
        "data": {"candles": [
            ["2025-01-03T00:00:00+05:30", 100, 102, 99, 101, 500, 0],
            ["2025-01-06T00:00:00+05:30", 101, 104, 100, 103, 700, 0],
        ]},
    }).encode()
    requests = []

    def handler(request):
        requests.append(request)
        assert request.headers["Authorization"] == f"Bearer {secret}"
        assert request.url.raw_path.decode() == (
            f"/v3/historical-candle/BSE_EQ%7C{ISIN}/days/1/2025-01-06/2025-01-03"
        )
        assert not request.url.params
        return httpx.Response(200, content=response_body, headers={"Content-Type": "application/json"})

    adapter = UpstoxMarketDataAdapter(
        store, settings=Settings(upstox_access_token=secret), limiter=ImmediateLimiter(),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(market_history, "create_adapter", lambda family, source, **kwargs: adapter)
    monkeypatch.setattr(market_history, "get_settings", lambda: Settings(upstox_access_token=secret))

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            path = f"/api/v1/companies/{ISIN}/market-data/daily-candles/collect"
            missing_mapping = await client.post(path, json={
                "exchange": "NSE", "from_date": "2025-01-03", "to_date": "2025-01-06",
            })
            assert missing_mapping.status_code == 422

            too_wide = await client.post(path, json={
                "exchange": "BSE", "from_date": "2014-12-31", "to_date": "2025-01-01",
            })
            assert too_wide.status_code == 422

            request_body = {"exchange": "BSE", "from_date": "2025-01-03", "to_date": "2025-01-06"}
            first = await client.post(path, json=request_body)
            duplicate = await client.post(path, json=request_body)
            assert first.status_code == duplicate.status_code == 200
            assert first.json()["status"] == "queued"
            assert duplicate.json()["job_id"] == first.json()["job_id"]
            assert requests == []

            def run_worker():
                with sessions() as db:
                    return scheduler.run_next_collection_job(db, store)

            processed = await asyncio.to_thread(run_worker)
            assert (processed.status, processed.job_id) == ("completed", first.json()["job_id"])
            assert len(requests) == 1
            status = await client.get(f"/api/v1/jobs/{processed.job_id}")
            job = status.json()
            result = job["result"]
            assert job["status"] == "completed"
            assert result["company_isin"] == ISIN
            assert result["source"] == "upstox"
            assert result["source_url"].endswith("/days/1/2025-01-06/2025-01-03")
            assert result["exchange"] == "BSE" and result["segment"] == "BSE_EQ"
            assert result["instrument_key"] == INSTRUMENT_KEY
            assert result["instrument_master_snapshot_sha256"] == master_hash
            assert result["requested_window"] == {"from_date": "2025-01-03", "to_date": "2025-01-06"}
            assert result["latest_returned_candle_date"] == "2025-01-06"
            assert result["returned_candles"] == result["raw_rows_inserted"] == 2
            assert result["response_validation_status"] == "passed"
            assert result["price_basis_status"] == result["data_readiness"] == "needs_review"
            assert result["calendar_status"] == "calendar_unverified"
            assert result["adjusted_series_status"] == "not_generated"
            raw_hash = job["output_refs"]["raw_candle_response"]
            assert result["raw_response_sha256"] == raw_hash
            assert job["output_refs"]["instrument_master_snapshot"] == master_hash
            assert store.read_bytes(raw_hash) == response_body

            with sessions() as db:
                rows = db.scalars(select(MarketCandleRaw).order_by(MarketCandleRaw.candle_date)).all()
                event = db.scalar(select(FetchEvent).where(FetchEvent.job_id == processed.job_id))
                persisted_job = db.get(CollectionJob, processed.job_id)
                assert len(rows) == 2
                assert [row.candle_date.isoformat() for row in rows] == ["2025-01-03", "2025-01-06"]
                assert all(row.company_isin == ISIN and row.instrument_key == INSTRUMENT_KEY for row in rows)
                assert all(row.raw_response_hash == raw_hash and row.instrument_master_snapshot_hash == master_hash for row in rows)
                assert persisted_job.scope["exchange"] == "BSE"
                assert persisted_job.scope["instrument_key"] == INSTRUMENT_KEY
                assert persisted_job.scope["from_date"] == "2025-01-03"
                assert event.operation == "historical_candles"
                assert event.requested_from_date.isoformat() == "2025-01-03"
                assert event.requested_to_date.isoformat() == "2025-01-06"
                assert db.query(MarketCandleAdjusted).count() == 0
                assert db.query(FinancialFact).count() == 0
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous_override
        engine.dispose()


def test_listing_date_register_matches_both_symbol_and_isin():
    from app.services.listing_dates import parse_register, listed_since
    from types import SimpleNamespace
    register = SimpleNamespace(listings=parse_register(
        b"SYMBOL, SERIES, DATE OF LISTING, ISIN NUMBER\nEXAMPLE,EQ,10-APR-2026,INE017A01032\n"))
    assert listed_since(register, "INE017A01032", "EXAMPLE") == "2026-04-10"
    assert listed_since(register, "INE017A01032", "ANOTHER") is None

