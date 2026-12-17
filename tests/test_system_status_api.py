import httpx
import pytest
from fastapi import FastAPI
from datetime import date, datetime, timezone
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import models
from app.api.routes import router
from app.db import Base, get_db
from app.models import (
    CollectionJob, Company, CompanyDatasetReadiness, CorporateAction, NSEReportImport,
    NSEReportRow, TechnicalPatternResult,
)


@pytest.mark.asyncio
async def test_system_status_reports_database_query_and_never_exposes_credentials(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'status.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(router)

    def override_db():
        with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        health = (await client.get("/api/v1/health")).json()
        assert health["services"]["fastapi"]["status"] == "connected"
        assert health["services"]["postgresql"]["status"] == "connected"
        assert health["services"]["upstox_authenticated_request"]["status"] == "not_checked"
        assert health["services"]["collection_worker"]["status"] == "not_observed"
        assert "database_url" not in str(health).lower()
        assert "access_token" not in str(health).lower()

        settings = (await client.get("/api/v1/settings/status")).json()
        assert settings["editable"] is False
        assert settings["production_qualification_enabled"] is False
        assert settings["market_cap_threshold_crore"] == "5000"
        assert settings["market_cap_floor_crore"] == "5000"
        assert settings["market_cap_ceiling_crore"] == "100000"
        assert settings["market_cap_rule"] == "strictly_greater_than_floor_and_less_than_ceiling"
        assert set(settings["technical_rulebooks"]) == {"VCP", "BULL_FLAG"}
        assert "token" not in str(settings).lower()
    engine.dispose()


@pytest.mark.asyncio
async def test_dashboard_counts_current_results_and_states_unavailable_context(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'dashboard.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    with sessions() as db:
        db.add(Company(isin="INE009A01021", legal_name="Infosys Limited"))
        for identity, as_of, state in (
            ("a" * 64, date(2026, 11, 20), "NEAR_PIVOT"),
            ("b" * 64, date(2026, 11, 23), "FAILED"),
        ):
            db.add(TechnicalPatternResult(
                identity_sha256=identity, company_isin="INE009A01021", pattern="VCP",
                variant="horizontal_resistance", timeframe="1D", as_of=as_of, state=state,
                rulebook_version="1.0-research", rulebook_sha256="c" * 64,
                input_series_sha256="d" * 64, detected_at=datetime(2026, 11, 24, tzinfo=timezone.utc),
                evidence={"fixture": True, "autonomous_research": {
                    "policy_version": "autonomous_research_v1", "pattern_quality": "research_eligible",
                }}, production_qualification_enabled=False,
            ))
        db.commit()
    app = FastAPI()
    app.include_router(router)

    def override_db():
        with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        summary = (await client.get("/api/v1/dashboard/summary")).json()
        assert summary["counts"]["registered_companies"] == 1
        assert summary["counts"]["companies_with_stored_detector_results"] == 1
        assert summary["counts"]["vcp_discoveries"] == 0
        assert summary["counts"]["optional_detection_review_companies"] == 0
        assert "pending_approvals" not in summary["counts"]
        assert summary["market_context"]["status"] == "unavailable"
        assert summary["workflow"]["production_qualification_enabled"] is False
    engine.dispose()


@pytest.mark.asyncio
async def test_operations_summary_reports_coverage_reviews_and_redacted_job_evidence(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'operations.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    archive = "a" * 64
    isin = "INE009A01021"
    with sessions() as db:
        db.add(Company(isin=isin, legal_name="Infosys Limited"))
        db.add(CollectionJob(
            id="failed-job", idempotency_key="b" * 64, company_isin=isin,
            source="upstox", adapter_family="market_data", operation="collect_daily_candles",
            scope={}, requested_from_date=date(2026, 11, 20), requested_to_date=date(2026, 11, 23),
            attempts=2, status="failed", output_refs={}, error_code="connect_error",
            error_message="safe to omit",
        ))
        db.add(CompanyDatasetReadiness(
            company_isin=isin, dataset_family="market_candles_adjusted", state="needs_review",
            missing_periods=[], requirement_policy_version="fixture_v1", observed_coverage={},
        ))
        db.add(CorporateAction(
            company_isin=isin, source="upstox", event_fingerprint="c" * 64,
            raw_event_type="bonus", event_type="bonus", verification_state="verified",
            raw_event={"sensitive_payload": "not returned"}, evidence_object_hash="d" * 64,
        ))
        db.add(NSEReportImport(
            archive_sha256=archive, report_date=date(2026, 11, 23), filename="PR231126.zip",
            object_path="private/object/path", status="imported", family_counts={"security": 1},
            member_inventory=[], import_issues=["fixture issue"],
        ))
        db.add(NSEReportRow(
            archive_sha256=archive, report_date=date(2026, 11, 23), family="security",
            row_sha256="e" * 64, company_isin=isin, symbol="INFY", series="EQ",
            mapping_status="mapped", row_payload={"ISIN": isin},
        ))
        db.commit()
    app = FastAPI()
    app.include_router(router)

    def override_db():
        with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/operations/summary")
        assert response.status_code == 200
        summary = response.json()
        assert summary["job_counts_by_status"] == {"failed": 1}
        assert summary["recent_jobs"][0]["error_code"] == "connect_error"
        assert summary["readiness_counts"] == [{
            "dataset_family": "market_candles_adjusted", "state": "needs_review", "count": 1,
        }]
        assert summary["corporate_action_counts_by_state"] == {"needs_review": 1}
        assert summary["corporate_actions_for_review"][0]["company_isin"] == isin
        assert summary["corporate_actions_for_review"][0]["verification_state"] == "needs_review"
        assert summary["corporate_actions_for_review"][0]["recorded_verification_state"] == "verified"
        assert summary["report_row_counts_by_family"] == {"security": 1}
        assert summary["report_imports"][0]["issue_count"] == 1
        assert "private/object/path" not in str(summary)
        assert "sensitive_payload" not in str(summary)
        assert "safe to omit" not in str(summary)
    engine.dispose()


def test_dashboard_distinguishes_stored_nse_history_from_ready_data(db, monkeypatch):
    from app.api import routes
    from app.models import Instrument, MarketCandleRaw, CompanyDatasetReadiness
    isin = "INE009A01021"
    db.add(Company(isin=isin, legal_name="Issuer"))
    db.add(Instrument(instrument_key="NSE_EQ|"+isin, company_isin=isin, name="Issuer", exchange="NSE",
        segment="NSE_EQ", instrument_type="EQ", trading_symbol="ISSUER", instrument_master_object_hash="a"*64))
    db.add(MarketCandleRaw(company_isin=isin, instrument_key="NSE_EQ|"+isin, timeframe="1D",
        candle_timestamp=datetime(2026,12,3,tzinfo=timezone.utc), candle_date=date(2026,12,3),
        open=100, high=102, low=99, close=101, volume=1000, source="nse",
        payload_hash="a"*64, raw_response_hash="b"*64, instrument_master_snapshot_hash="c"*64))
    db.commit()
    monkeypatch.setattr(routes,"_eligible_companies",lambda db: ({},[{"company_isin":isin}]))
    result = routes.get_dashboard_summary(db)
    assert result["counts"]["price_history_companies"] == 1
    assert result["counts"]["data_ready_companies"] == 0
    db.add(CompanyDatasetReadiness(company_isin=isin,dataset_family="market_candles_adjusted",state="ready",
        requirement_policy_version="fixture",missing_periods=[],observed_coverage={}))
    db.commit()
    assert routes.get_dashboard_summary(db)["counts"]["data_ready_companies"] == 1
