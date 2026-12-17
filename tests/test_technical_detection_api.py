from datetime import date, datetime, timezone

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import models
from app.api.routes import router
from app.db import Base, get_db
from app.models import Company, CompanyDatasetReadiness, Instrument, TechnicalPatternResult


@pytest.mark.asyncio
async def test_global_screener_detection_list_filters_stored_results(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'screener.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    with sessions() as db:
        db.add(Company(isin="INE009A01021", legal_name="Infosys Limited"))
        db.add(Instrument(
            instrument_key="NSE_EQ|INE009A01021", company_isin="INE009A01021",
            exchange="NSE", segment="NSE_EQ", instrument_type="EQ", trading_symbol="INFY",
            name="Infosys Limited", active_in_latest_master=True, symbol_history=[],
            instrument_master_object_hash="a" * 64, source="fixture",
        ))
        db.add(TechnicalPatternResult(
            identity_sha256="b" * 64, company_isin="INE009A01021", pattern="VCP",
            variant="horizontal_resistance", timeframe="1D", as_of=date(2026, 11, 23),
            state="DATA_BLOCKED", rulebook_version="1.0-research", rulebook_sha256="c" * 64,
            input_series_sha256="d" * 64, detected_at=datetime(2026, 11, 24, tzinfo=timezone.utc),
            evidence={"reason": "fixture"}, production_qualification_enabled=False,
        ))
        db.commit()
    app = FastAPI()
    app.include_router(router)

    def override_db():
        with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        result = await client.get("/api/v1/technical-detections?pattern=VCP&state=data_blocked&exchange=NSE&search=Infosys")
        assert result.status_code == 200
        payload = result.json()
        assert payload["total"] == 1
        assert payload["items"][0]["company_name"] == "Infosys Limited"
        assert payload["items"][0]["state"] == "DATA_BLOCKED"
        empty = await client.get("/api/v1/technical-detections?state=BREAKOUT_VOLUME_CONFIRMED")
        assert empty.json()["total"] == 0
        blocked = await client.get("/api/v1/technical-detections?readiness=blocked")
        assert blocked.json()["total"] == 1
        with sessions() as db:
            db.add(CompanyDatasetReadiness(
                company_isin="INE009A01021", dataset_family="market_candles_adjusted",
                state="ready", missing_periods=[], requirement_policy_version="fixture_v1",
                observed_coverage={},
            ))
            db.commit()
        ready = await client.get("/api/v1/technical-detections?readiness=ready")
        assert ready.json()["total"] == 1
        assert (await client.get("/api/v1/technical-detections?readiness=blocked")).json()["total"] == 0
    engine.dispose()
