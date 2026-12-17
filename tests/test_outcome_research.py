from datetime import date, datetime, time, timezone
from decimal import Decimal
import os
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app import models
from app.api.routes import router
from app.db import Base, get_db
from app.models import (
    Company, CompanyDatasetReadiness, Instrument, MarketCandleRaw,
    OutcomeObservation, TechnicalPatternResult,
)
from app.services.canonical import digest_bytes
from app.services.exchange_calendar import import_trading_calendar
from app.services.outcome_research import (
    create_outcome_observation, create_outcome_research_run, outcome_cohort_summary,
)


ISIN = "INE009A01021"
KEY = f"NSE_EQ|{ISIN}"
DETECTION = "d" * 64
NOW = datetime(2024, 4, 1, 11, tzinfo=timezone.utc)


def _setup(tmp_path, *, raw_ready=True):
    engine = create_engine(f"sqlite:///{tmp_path / 'outcomes.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    with sessions() as db:
        db.add(Company(isin=ISIN, legal_name="Infosys Limited"))
        db.add(Instrument(
            instrument_key=KEY, company_isin=ISIN, exchange="NSE", segment="NSE_EQ",
            instrument_type="EQ", trading_symbol="INFY", name="Infosys Limited",
            active_in_latest_master=True, symbol_history=[], instrument_master_object_hash="a" * 64,
            source="fixture",
        ))
        db.add(TechnicalPatternResult(
            identity_sha256=DETECTION, company_isin=ISIN, pattern="VCP",
            variant="horizontal_resistance", timeframe="1D", as_of=date(2024, 4, 1),
            state="NEAR_PIVOT", rulebook_version="1.0-research", rulebook_sha256="b" * 64,
            input_series_sha256="c" * 64, pivot_known_at=NOW, detected_at=NOW,
            evidence={"fixture": True}, production_qualification_enabled=False,
        ))
        db.add_all([
            CompanyDatasetReadiness(
                company_isin=ISIN, dataset_family="market_candles_raw",
                state="ready" if raw_ready else "needs_review", missing_periods=[],
                requirement_policy_version="raw-test-v1",
                observed_coverage={
                    "price_basis_status": "raw_tradable_verified" if raw_ready else "unverified",
                    "series_selection_status": "single_series", "exchange_calendar_status": "verified",
                    "freshness_status": "within_limit",
                }, calculated_at=NOW,
            ),
            CompanyDatasetReadiness(
                company_isin=ISIN, dataset_family="corporate_actions", state="ready",
                missing_periods=[], requirement_policy_version="actions-test-v1",
                observed_coverage={"independent_verification_status": "verified",
                                   "unresolved_material_event_count": 0}, calculated_at=NOW,
            ),
        ])
        import_trading_calendar(
            db, exchange="NSE", segment="NSE_EQ", calendar_year=2024,
            coverage_start=date(2024, 1, 1), coverage_end=date(2024, 12, 31),
            session_dates=[date(2024, 4, day) for day in range(1, 6)],
            source_ref="fixture:verified-calendar", source_published_on=date(2023, 12, 1),
        )
        if raw_ready:
            values = [
                (date(2024, 4, 1), "100", "101", "99", "100", "800"),
                (date(2024, 4, 2), "110", "120", "95", "115", "1000"),
                (date(2024, 4, 3), "115", "121", "105", "118", "1100"),
                (date(2024, 4, 4), "118", "125", "108", "120", "1200"),
            ]
            for day, open_, high, low, close, volume in values:
                db.add(MarketCandleRaw(
                    company_isin=ISIN, instrument_key=KEY, timeframe="1D",
                    candle_timestamp=datetime.combine(day, time.min, timezone.utc), candle_date=day,
                    open=Decimal(open_), high=Decimal(high), low=Decimal(low), close=Decimal(close),
                    volume=Decimal(volume), source="fixture_official_daily", payload_hash="e" * 64,
                    raw_response_hash="f" * 64, instrument_master_snapshot_hash="a" * 64,
                    fetched_at=datetime.combine(day, time(11), timezone.utc),
                ))
        db.commit()
    return engine, sessions


def test_outcome_observation_uses_raw_next_open_and_reports_daily_metrics_idempotently(tmp_path):
    engine, sessions = _setup(tmp_path)
    with sessions() as db:
        first = create_outcome_observation(
            db, detection_identity=DETECTION, round_trip_cost_bps=Decimal("10"),
            round_trip_slippage_bps=Decimal("5"),
        )
        second = create_outcome_observation(
            db, detection_identity=DETECTION, round_trip_cost_bps=Decimal("10"),
            round_trip_slippage_bps=Decimal("5"),
        )
        db.add(TechnicalPatternResult(
            identity_sha256="f" * 64, company_isin=ISIN, pattern="BULL_FLAG", variant=None,
            timeframe="1D", as_of=date(2024, 4, 2), state="NEAR_PIVOT",
            rulebook_version="1.0-research", rulebook_sha256="b" * 64,
            input_series_sha256="9" * 64, pivot_known_at=NOW, detected_at=datetime(2024, 4, 2, 11, tzinfo=timezone.utc),
            evidence={"fixture": True}, production_qualification_enabled=False,
        ))
        overlapping = create_outcome_observation(
            db, detection_identity="f" * 64, round_trip_cost_bps=Decimal("10"),
            round_trip_slippage_bps=Decimal("5"),
        )
        db.commit()
        assert first["status"] == "completed"
        assert first["entry_date"] == "2024-04-02"
        assert first["result"]["entry"]["price"] == "110.00000000"
        assert Decimal(first["result"]["entry"]["gap_from_prior_close_pct"]) == Decimal("10")
        horizons = first["result"]["horizons"]
        assert Decimal(horizons["1"]["maximum_favorable_excursion_pct"]) > Decimal("9")
        assert Decimal(horizons["1"]["maximum_adverse_excursion_pct"]) < Decimal("-13")
        assert horizons["1"]["target_touches"]["8"]["touched"] is True
        assert horizons["1"]["target_touches"]["10"]["touched"] is False
        assert horizons["2"]["target_touches"]["10"]["touched"] is True
        assert Decimal(horizons["1"]["net_close_return_pct"]) < Decimal(horizons["1"]["close_return_pct"])
        assert first["result"]["target_before_stop"].startswith("not_evaluated")
        assert first["result"]["production_qualification_enabled"] is False
        assert second["observation_id"] == first["observation_id"]
        assert overlapping["observation_id"] == first["observation_id"]
        assert overlapping["pattern_tags"] == ["VCP:horizontal_resistance"]
        assert db.scalar(select(func.count()).select_from(OutcomeObservation)) == 1
        summary = outcome_cohort_summary(
            db, round_trip_cost_bps=Decimal("10"), round_trip_slippage_bps=Decimal("5"),
        )
        assert summary["unique_episode_count"] == 1
        assert summary["horizons"]["1"]["sample_count"] == 1
        assert summary["horizons"]["1"]["target_touches"]["8"]["wilson_95_interval_pct"]
        assert summary["probability_estimates_enabled"] is False
        run = create_outcome_research_run(
            db, round_trip_cost_bps=Decimal("10"), round_trip_slippage_bps=Decimal("5"),
            development_end=date(2024, 4, 1), calibration_end=date(2024, 4, 2),
            test_end=date(2024, 4, 4),
        )
        retry = create_outcome_research_run(
            db, round_trip_cost_bps=Decimal("10.0"), round_trip_slippage_bps=Decimal("5.0"),
            development_end=date(2024, 4, 1), calibration_end=date(2024, 4, 2),
            test_end=date(2024, 4, 4),
        )
        assert run["run_id"] == retry["run_id"]
        assert run["result"]["evaluation_type"] == "chronological_descriptive_holdout_no_model"
        assert run["result"]["partitions"]["development"]["unique_episode_count"] == 1
    engine.dispose()


def test_unverified_raw_price_basis_persists_a_blocker_without_calculating_returns(tmp_path):
    engine, sessions = _setup(tmp_path, raw_ready=False)
    with sessions() as db:
        result = create_outcome_observation(
            db, detection_identity=DETECTION, round_trip_cost_bps=Decimal("0"),
            round_trip_slippage_bps=Decimal("0"),
        )
        db.commit()
        assert result["status"] == "blocked"
        assert "raw_tradable_candle_readiness_not_ready" in result["result"]["blockers"]
        assert result["result"]["probability_estimates_enabled"] is False
        assert result["entry_date"] is None
        assert not result["result"].get("horizons")
    engine.dispose()


@pytest.mark.asyncio
async def test_outcome_api_is_local_only_and_rejects_missing_detection(tmp_path):
    engine, sessions = _setup(tmp_path, raw_ready=False)
    app = FastAPI()
    app.include_router(router)

    def override_db():
        with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)), base_url="http://test",
    ) as client:
        response = await client.post("/api/v1/technical-detections/" + "0" * 64 + "/outcome-observation",
                                    json={"round_trip_cost_bps": "0", "round_trip_slippage_bps": "0"})
        assert response.status_code == 404
        run = await client.post("/api/v1/outcome-research/runs", json={
            "round_trip_cost_bps": "0", "round_trip_slippage_bps": "0",
            "development_end": "2024-04-01", "calibration_end": "2024-04-02",
            "test_end": "2024-04-03",
        })
        assert run.status_code == 200
        assert run.json()["status"] == "insufficient_data"
        assert (await client.get("/api/v1/outcome-research/runs")).json()["total"] == 1
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("192.0.2.9", 1234)), base_url="http://test",
    ) as client:
        denied = await client.get("/api/v1/outcome-research/observations")
        assert denied.status_code == 403
    engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
@pytest.mark.asyncio
async def test_postgresql_outcome_api_persists_blocked_observation_idempotently():
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"outcome_api_test_{uuid4().hex}"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        identity = "9" * 64
        with sessions() as db:
            db.add(Company(isin=ISIN, legal_name="Fixture Infosys"))
            db.add(TechnicalPatternResult(
                identity_sha256=identity, company_isin=ISIN, pattern="VCP",
                variant="horizontal_resistance", timeframe="1D", as_of=date(2024, 4, 1),
                state="DATA_BLOCKED", rulebook_version="1.0-research", rulebook_sha256="b" * 64,
                input_series_sha256="c" * 64, detected_at=NOW, evidence={},
                production_qualification_enabled=False,
            ))
            db.commit()

        app = FastAPI()
        app.include_router(router)

        def override_db():
            with sessions() as session:
                yield session

        app.dependency_overrides[get_db] = override_db
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
            base_url="http://test",
        ) as client:
            path = f"/api/v1/technical-detections/{identity}/outcome-observation"
            payload = {"round_trip_cost_bps": "25", "round_trip_slippage_bps": "10"}
            first = await client.post(path, json=payload)
            repeated = await client.post(path, json=payload)
            listing = await client.get("/api/v1/outcome-research/observations?limit=100")

        assert first.status_code == repeated.status_code == listing.status_code == 200
        assert first.json()["status"] == "blocked"
        assert first.json()["observation_id"] == repeated.json()["observation_id"]
        assert "raw_tradable_candle_readiness_not_ready" in first.json()["result"]["blockers"]
        assert first.json()["result"]["probability_estimates_enabled"] is False
        assert listing.json()["total"] == 1
        assert listing.json()["items"][0]["observation_id"] == first.json()["observation_id"]
        with sessions() as db:
            assert db.scalar(select(func.count()).select_from(OutcomeObservation)) == 1
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()
