from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest

from app.db import get_db
from app.main import app
from app.models import (
    CollectionJob, Company, CompanyDatasetReadiness, CorporateAction, FinancialFact,
    Instrument, MarketCandleAdjusted, MarketCandleRaw, SourceDocument,
)
from app.services.readiness import _company_projection, calculate_company_readiness
from app.services.exchange_calendar import expected_sessions, seed_nse_2026_calendar


NOW = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)
ISIN = "INE123A01011"
KEY = f"NSE_EQ|{ISIN}"


def _job(db, *, operation, scope, result_json, suffix, status="completed"):
    job = CollectionJob(
        id=f"readiness-job-{suffix}", idempotency_key=suffix.ljust(64, "0"),
        company_isin=ISIN, source="upstox", adapter_family="market_data", operation=operation,
        scope=scope, requested_from_date=date(2026, 3, 31), requested_to_date=date(2026, 3, 31),
        attempts=1, status=status, output_refs={}, result_json=result_json,
        created_at=NOW, updated_at=NOW,
    )
    db.add(job)
    db.flush()
    return job


def test_readiness_is_policy_deterministic_and_statement_basis_specific(db):
    db.add(Company(isin=ISIN, legal_name="Fixture Company"))
    _job(db, operation="collect_quarterly_income_statement",
         scope={"accounting_basis": "standalone", "time_period": "quarterly"},
         result_json={"quarterly_periods": [{"particular": "Revenue", "periods": ["Q1 FY26"]}]},
         suffix="a")
    _job(db, operation="collect_quarterly_income_statement",
         scope={"accounting_basis": "consolidated", "time_period": "quarterly"},
         result_json={"quarterly_periods": [{"particular": "Revenue", "periods": ["Q1 FY26"]}]},
         suffix="b")
    db.commit()

    request = {
        "expected_periods": {
            "financial_income_quarterly_standalone": ["Q2 FY26", "Q1 FY26", "Q1 FY26"],
            "financial_income_quarterly_consolidated": ["Q1 FY26"],
        },
    }
    result = calculate_company_readiness(db, company_isin=ISIN, now=NOW, **request)
    db.commit()
    rows = {row["dataset_family"]: row for row in result["datasets"]}
    standalone = rows["financial_income_quarterly_standalone"]
    consolidated = rows["financial_income_quarterly_consolidated"]
    assert standalone["state"] == "partial"
    assert standalone["missing_periods"] == [
        {"period": "Q2 FY26", "status": "missing", "reason": "expected_period_not_observed"},
    ]
    assert consolidated["state"] == "ready"
    assert result["company_projection"]["technical_screening_eligible"] is False
    assert result["company_projection"]["fundamentals_requirements_independent_of_technical"] is True
    again = calculate_company_readiness(db, company_isin=ISIN, now=NOW, **request)
    db.commit()
    assert again["requirement_policy_sha256"] == result["requirement_policy_sha256"]
    assert db.query(CompanyDatasetReadiness).count() == len(result["datasets"])


def test_company_profile_readiness_uses_identity_provenance_content_and_freshness(db):
    db.add(Company(isin=ISIN, legal_name="Fixture Company"))
    evidence_hash = "c" * 64
    job = _job(
        db, operation="collect_company_profile", scope={}, suffix="profile",
        result_json={
            "company_isin": ISIN, "source": "upstox", "company_profile": "A meaningful company description.",
            "sector": "Information Technology", "raw_response_sha256": evidence_hash,
            "collected_at": (NOW - timedelta(days=2)).isoformat(),
            "response_validation_status": "passed", "response_validation_issues": [],
        },
    )
    job.output_refs = {"company_profile_raw": evidence_hash}
    db.commit()

    unconfigured = calculate_company_readiness(db, company_isin=ISIN, now=NOW)
    profile = next(row for row in unconfigured["datasets"] if row["dataset_family"] == "company_profile")
    assert profile["state"] == "needs_review"
    assert profile["missing_periods"] == []
    assert profile["observed_coverage"]["failure_reasons"] == ["profile_freshness_policy_not_configured"]

    ready = calculate_company_readiness(db, company_isin=ISIN, now=NOW, profile_max_age_days=3)
    profile = next(row for row in ready["datasets"] if row["dataset_family"] == "company_profile")
    assert profile["state"] == "ready"
    assert profile["observed_coverage"]["source_evidence_sha256"] == evidence_hash

    stale = calculate_company_readiness(db, company_isin=ISIN, now=NOW, profile_max_age_days=1)
    profile = next(row for row in stale["datasets"] if row["dataset_family"] == "company_profile")
    assert profile["state"] == "needs_review"
    assert profile["observed_coverage"]["failure_reasons"] == ["profile_exceeds_configured_freshness_window"]


def test_market_readiness_blocks_unverified_actions_and_mixed_provider_series(db):
    db.add(Company(isin=ISIN, legal_name="Fixture Company"))
    db.add(Instrument(
        instrument_key=KEY, company_isin=ISIN, exchange="NSE", segment="NSE_EQ",
        instrument_type="EQ", trading_symbol="FIXTURE", name="Fixture Company",
        active_in_latest_master=True, symbol_history=[], instrument_master_object_hash="a" * 64,
        source="upstox",
    ))
    db.flush()
    dates = [date(2026, 11, 23), date(2026, 11, 24)]
    for candle_date in dates:
        timestamp = datetime.combine(candle_date, datetime.min.time(), tzinfo=timezone.utc)
        db.add(MarketCandleRaw(
            company_isin=ISIN, instrument_key=KEY, timeframe="1D", candle_timestamp=timestamp,
            candle_date=candle_date, open=Decimal("100"), high=Decimal("102"), low=Decimal("99"),
            close=Decimal("101"), volume=Decimal("1000"), source="upstox",
            payload_hash="b" * 64, raw_response_hash="c" * 64,
            instrument_master_snapshot_hash="a" * 64, fetched_at=NOW,
        ))
        db.add(MarketCandleAdjusted(
            company_isin=ISIN, instrument_key=KEY, timeframe="1D", candle_timestamp=timestamp,
            candle_date=candle_date, open=Decimal("100"), high=Decimal("102"), low=Decimal("99"),
            close=Decimal("101"), volume=Decimal("1000"), source="upstox",
            policy_version="fixture_v1", policy_hash="d" * 64, raw_series_input_hash="e" * 64,
            series_hash="f" * 64, series_object_hash="1" * 64,
            verification_state="needs_review", corporate_actions_applied=[],
        ))
    db.add(MarketCandleRaw(
        company_isin=ISIN, instrument_key=KEY, timeframe="1D",
        candle_timestamp=datetime.combine(dates[-1], datetime.min.time(), tzinfo=timezone.utc),
        candle_date=dates[-1], open=Decimal("100"), high=Decimal("102"), low=Decimal("99"),
        close=Decimal("101"), volume=Decimal("1000"), source="other_provider",
        payload_hash="2" * 64, raw_response_hash="3" * 64,
        instrument_master_snapshot_hash="a" * 64, fetched_at=NOW,
    ))
    db.add(CorporateAction(
        company_isin=ISIN, source="upstox", event_fingerprint="4" * 64,
        raw_event_type="Bonus", event_type="bonus", verification_state="needs_review",
        raw_event={"name": "Bonus"}, evidence_object_hash="5" * 64, fetched_at=NOW,
    ))
    db.commit()

    result = calculate_company_readiness(
        db, company_isin=ISIN, exchange="NSE", lookback_bars=2, max_age_days=5, now=NOW,
    )
    rows = {row["dataset_family"]: row for row in result["datasets"]}
    adjusted = rows["market_candles_adjusted"]
    raw = rows["market_candles_raw"]
    assert adjusted["state"] == "needs_review"
    assert "adjusted_price_series_not_verified" in adjusted["observed_coverage"]["failure_reasons"]
    assert "material_corporate_action_needs_review" in adjusted["observed_coverage"]["failure_reasons"]
    assert raw["observed_coverage"]["series_selection_status"] == "ambiguous"
    assert "multiple_provider_series_require_explicit_selection" in raw["observed_coverage"]["failure_reasons"]
    assert result["company_projection"]["technical_screening_eligible"] is False


def test_market_readiness_uses_exact_exchange_sessions_and_keeps_raw_basis_unverified(db):
    db.add(Company(isin=ISIN, legal_name="Fixture Company"))
    db.add(Instrument(
        instrument_key=KEY, company_isin=ISIN, exchange="NSE", segment="NSE_EQ",
        instrument_type="EQ", trading_symbol="FIXTURE", name="Fixture Company",
        active_in_latest_master=True, symbol_history=[], instrument_master_object_hash="a" * 64,
        source="upstox",
    ))
    seed_nse_2026_calendar(db)
    for candle_date in (date(2026, 11, 23), date(2026, 11, 24)):
        db.add(MarketCandleRaw(
            company_isin=ISIN, instrument_key=KEY, timeframe="1D",
            candle_timestamp=datetime.combine(candle_date, datetime.min.time(), tzinfo=timezone.utc),
            candle_date=candle_date, open=Decimal("100"), high=Decimal("102"), low=Decimal("99"),
            close=Decimal("101"), volume=Decimal("1000"), source="upstox",
            payload_hash=("b" if candle_date.day == 23 else "d") * 64,
            raw_response_hash=("c" if candle_date.day == 23 else "e") * 64,
            instrument_master_snapshot_hash="a" * 64, fetched_at=NOW,
        ))
    db.commit()

    result = calculate_company_readiness(db, company_isin=ISIN, exchange="NSE", now=NOW)
    raw = next(row for row in result["datasets"] if row["dataset_family"] == "market_candles_raw")
    assert raw["observed_coverage"]["exchange_calendar_status"] == "verified"
    assert raw["observed_coverage"]["latest_completed_session"]["session_date"] == "2026-11-23"
    assert raw["observed_coverage"]["unexpected_session_dates"] == ["2026-11-24"]
    assert "candle_dates_not_in_exchange_trading_calendar" in raw["observed_coverage"]["failure_reasons"]
    assert raw["observed_coverage"]["price_basis_status"] == "unverified"
    assert raw["state"] == "partial"
    assert result["company_projection"]["technical_screening_eligible"] is False


def test_verified_adjusted_series_can_pass_readiness_without_raw_or_fundamental_readiness(db):
    db.add(Company(isin=ISIN, legal_name="Fixture Company"))
    db.add(Instrument(
        instrument_key=KEY, company_isin=ISIN, exchange="NSE", segment="NSE_EQ",
        instrument_type="EQ", trading_symbol="FIXTURE", name="Fixture Company",
        active_in_latest_master=True, symbol_history=[], instrument_master_object_hash="a" * 64,
        source="upstox",
    ))
    seed_nse_2026_calendar(db)
    calendar = expected_sessions(
        db, exchange="NSE", segment="NSE_EQ", from_date=date(2026, 1, 1), to_date=date(2026, 11, 23),
    )
    for session_date in map(date.fromisoformat, calendar["session_dates"][-130:]):
        db.add(MarketCandleAdjusted(
            company_isin=ISIN, instrument_key=KEY, timeframe="1D",
            candle_timestamp=datetime.combine(session_date, datetime.min.time(), timezone.utc),
            candle_date=session_date, open=Decimal("100"), high=Decimal("102"),
            low=Decimal("99"), close=Decimal("101"), volume=Decimal("1000"), source="upstox",
            policy_version="fixture_v1", policy_hash="d" * 64, raw_series_input_hash="e" * 64,
            series_hash="f" * 64, series_object_hash="1" * 64,
            verification_state="verified", corporate_actions_applied=[],
        ))
    db.commit()

    result = calculate_company_readiness(
        db, company_isin=ISIN, exchange="NSE", lookback_bars=130, max_age_days=5, now=NOW,
    )
    states = {row["dataset_family"]: row["state"] for row in result["datasets"]}
    assert states["market_candles_adjusted"] == "needs_review"
    assert states["market_candles_raw"] == "not_started"
    assert result["company_projection"]["technical_screening_eligible"] is False
    assert "corporate_action_coverage_not_ready" in result["company_projection"]["technical_block_reasons"]
    assert states["financial_income_quarterly_consolidated"] == "not_started"


def test_technical_projection_requires_action_coverage_but_not_fundamental_readiness():
    adjusted = {
        "dataset_family": "market_candles_adjusted", "state": "ready",
        "requirement_policy_version": "technical_lookback_v2:1D", "observed_coverage": {},
    }
    projection = _company_projection([
        adjusted, {"dataset_family": "corporate_actions", "state": "needs_review"},
        {"dataset_family": "financial_income_quarterly_consolidated", "state": "not_started"},
    ])
    assert projection["technical_screening_eligible"] is False
    assert "corporate_action_coverage_not_ready" in projection["technical_block_reasons"]
    projection = _company_projection([
        adjusted, {"dataset_family": "corporate_actions", "state": "ready"},
        {"dataset_family": "financial_income_quarterly_consolidated", "state": "not_started"},
    ])
    assert projection["technical_screening_eligible"] is True
    assert projection["fundamentals_requirements_independent_of_technical"] is True


def test_market_readiness_rejects_invalid_ohlc_and_volume(db):
    db.add(Company(isin=ISIN, legal_name="Fixture Company"))
    db.add(Instrument(
        instrument_key=KEY, company_isin=ISIN, exchange="NSE", segment="NSE_EQ",
        instrument_type="EQ", trading_symbol="FIXTURE", name="Fixture Company",
        active_in_latest_master=True, symbol_history=[], instrument_master_object_hash="a" * 64,
        source="upstox",
    ))
    seed_nse_2026_calendar(db)
    db.add(MarketCandleRaw(
        company_isin=ISIN, instrument_key=KEY, timeframe="1D",
        candle_timestamp=datetime(2026, 11, 23, 0, tzinfo=timezone.utc),
        candle_date=date(2026, 11, 23), open=Decimal("100"), high=Decimal("98"),
        low=Decimal("99"), close=Decimal("101"), volume=Decimal("-1"), source="upstox",
        payload_hash="b" * 64, raw_response_hash="c" * 64,
        instrument_master_snapshot_hash="a" * 64, fetched_at=NOW,
    ))
    db.commit()

    result = calculate_company_readiness(db, company_isin=ISIN, exchange="NSE", now=NOW)
    raw = next(row for row in result["datasets"] if row["dataset_family"] == "market_candles_raw")
    invalid = {item["reason"] for item in raw["observed_coverage"]["invalid_candles"]}
    assert invalid == {"ohlc_inconsistent", "negative_volume"}
    assert raw["state"] == "needs_review"


def test_filing_conflicts_and_revision_inventory_are_reported_without_overwrite(db):
    db.add(Company(isin=ISIN, legal_name="Fixture Company"))
    job = _job(db, operation="collect_quarterly_income_statement",
               scope={"accounting_basis": "standalone", "time_period": "quarterly"},
               result_json={"quarterly_periods": [{"particular": "Revenue", "periods": ["Q4 FY25"]}]},
               suffix="c")
    docs = [
        ("nse", "nse-original", "original", "100"),
        ("nse", "nse-revision-1", "revision-1", "105"),
        ("bse", "bse-original", "original", "120"),
    ]
    for index, (source, source_id, revision, value) in enumerate(docs):
        document_id = f"document-{index}"
        db.add(SourceDocument(
            id=document_id, collection_job_id=job.id, company_isin=ISIN, exchange=source.upper(),
            source=source, source_document_id=source_id,
            source_url=f"https://{source}.example/{source_id}", document_type="financial_filing",
            reporting_period_label="Q4 FY25", period_start=date(2025, 1, 1),
            period_end=date(2025, 3, 31), filing_date=date(2025, 5, 1),
            audited_status="audited", accounting_basis="standalone", revision_identity=revision,
            content_sha256=str(index + 1) * 64, storage_key=str(index + 1) * 64,
            content_type="text/html", parse_status="parsed", parsed_object_hash=str(index + 4) * 64,
            metadata_json={}, ingested_at=NOW,
        ))
        db.add(FinancialFact(
            source_document_id=document_id, company_isin=ISIN, fact_identity_hash=str(index + 7) * 64,
            raw_label="Revenue from operations", normalized_metric_name="revenue_from_operations",
            xbrl_qname="in-gaap:RevenueFromOperations", context_ref=f"context-{index}", unit_ref="INR",
            dimensions={}, value_raw=value, numeric_value=Decimal(value), text_value=None, unit="INR",
            period_start=date(2025, 1, 1), period_end=date(2025, 3, 31),
            accounting_basis="standalone", revision_identity=revision, source_ref=f"#{index}",
        ))
    db.commit()

    result = calculate_company_readiness(db, company_isin=ISIN, now=NOW, expected_periods={
        "financial_income_quarterly_standalone": ["Q4 FY25"],
        "documents": ["2025-03-31"],
    })
    db.commit()
    rows = {row["dataset_family"]: row for row in result["datasets"]}
    financial = rows["financial_income_quarterly_standalone"]
    assert financial["state"] == "needs_review"
    assert financial["observed_coverage"]["source_reconciliation_status"] == "conflict"
    source_values = financial["observed_coverage"]["source_reconciliation_issues"][0]["source_values"]
    assert {source: sorted(Decimal(value) for value in values) for source, values in source_values.items()} == {
        "bse": [Decimal("120")], "nse": [Decimal("100"), Decimal("105")],
    }
    documents = rows["documents"]
    assert documents["state"] == "ready"
    assert len(documents["observed_coverage"]["revisions"]) == 3
    assert {revision["revision_identity"] for revision in documents["observed_coverage"]["revisions"]} == {
        "original", "revision-1",
    }
    assert db.query(SourceDocument).count() == 3


@pytest.mark.asyncio
async def test_readiness_api_recalculates_and_projects_any_mapped_company(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.db import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'readiness_api.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions() as db:
        db.add(Company(isin=ISIN, legal_name="Fixture Company"))
        db.commit()

    def override_get_db():
        with sessions() as db:
            yield db

    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            payload = {
                "timeframe": "1W", "lookback_bars": 30, "max_age_days": 5,
                "expected_periods": {"financial_income_quarterly_standalone": ["Q1 FY26"]},
            }
            response = await client.post(f"/api/v1/companies/{ISIN.lower()}/readiness/recalculate", json=payload)
            assert response.status_code == 200
            body = response.json()
            assert body["company_isin"] == ISIN
            assert body["company_projection"]["technical_screening_eligible"] is False
            assert body["requirement_policy_sha256"]

            stored = await client.get(f"/api/v1/companies/{ISIN}/readiness")
            assert stored.status_code == 200
            assert len(stored.json()) == len(body["datasets"])
            family = await client.get(
                f"/api/v1/companies/{ISIN}/readiness/financial_income_quarterly_standalone"
            )
            assert family.status_code == 200
            assert family.json()["missing_periods"][0]["period"] == "Q1 FY26"
            summary = await client.get(f"/api/v1/companies/{ISIN}/readiness/summary")
            assert summary.status_code == 200
            assert summary.json()["technical_screening_eligible"] is False
            assert summary.json()["fundamentals_requirements_independent_of_technical"] is True
            bad_policy = await client.post(f"/api/v1/companies/{ISIN}/readiness/recalculate", json={
                "expected_periods": {"unknown_family": []},
            })
            assert bad_policy.status_code == 422
            assert (await client.get("/api/v1/companies/INE000A01010/readiness/summary")).status_code == 404
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous
        engine.dispose()


def test_legacy_phase0_readiness_cannot_project_as_phase3_technical_eligible():
    from app.services.readiness import _company_projection

    summary = _company_projection([{
        "dataset_family": "market_candles_adjusted", "state": "ready",
        "requirement_policy_version": "weekday_candidates_v1", "observed_coverage": {},
    }])
    assert summary["technical_screening_eligible"] is False
    assert summary["technical_block_reasons"] == [
        "adjusted_readiness_policy_not_phase3_versioned", "corporate_action_coverage_not_ready",
    ]
