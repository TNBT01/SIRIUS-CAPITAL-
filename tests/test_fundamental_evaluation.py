from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.routes import router
from app.db import Base, get_db
from app.models import (
    ApprovalBatch, ApprovalDecision, ApprovalDecisionDetection, CollectionJob, Company,
    FinancialReconciliation, FundamentalEvaluation, NormalizedFinancialRecord,
    SourceDocument, TechnicalPatternResult,
)
from app.services.canonical import digest_bytes
from app.services.fundamental_evaluation import (
    EvaluationNotEligible, _cashflow_metrics, _derive_annual_metrics, _evaluate_v1_research_policy,
    _growth_observation,
    evaluate_company, list_fundamental_queue, list_potential_trade_candidates,
)
from app.storage.object_store import LocalObjectStore


ISIN = "INE009A01021"
NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


def _engine_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'fundamental.sqlite'}")
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, expire_on_commit=False)


def _research_detection(db):
    detection = TechnicalPatternResult(
        identity_sha256="a" * 64, company_isin=ISIN, pattern="VCP", variant="horizontal_resistance",
        timeframe="1D", as_of=date(2026, 7, 31), state="NEAR_PIVOT", rulebook_version="research-v1",
        rulebook_sha256="b" * 64, input_series_sha256="c" * 64, detected_at=NOW,
        evidence={"autonomous_research": {"policy_version": "autonomous_research_v1",
                                           "price_basis": "provider_supplied_methodology_unspecified"}},
        production_qualification_enabled=False,
    )
    db.add(detection)
    db.flush()
    return detection


def _source_document(db, body_hash):
    job = CollectionJob(
        id="filing-fixture-job", idempotency_key=digest_bytes(b"filing-fixture-job"),
        company_isin=ISIN, source="nse", adapter_family="filing", operation="parse_filing",
        scope={}, requested_from_date=date(2026, 6, 30), requested_to_date=date(2026, 6, 30),
        status="completed", attempts=1, output_refs={}, created_at=NOW, updated_at=NOW,
    )
    db.add(job)
    db.flush()
    document = SourceDocument(
        id="filing-fixture-document", collection_job_id=job.id, company_isin=ISIN,
        exchange="NSE", source="nse", source_document_id="fixture-report.html",
        source_url="https://nse.invalid/fixture-report.html", document_type="financial_filing",
        reporting_period_label="Q1 FY2027", period_start=date(2026, 4, 1), period_end=date(2026, 6, 30),
        filing_date=date(2026, 7, 23), audited_status="unaudited", accounting_basis="consolidated",
        revision_identity="original", content_sha256=body_hash, storage_key=body_hash,
        content_type="text/html", parse_status="parsed", parsed_object_hash=body_hash,
        metadata_json={}, ingested_at=NOW,
    )
    db.add(document)
    db.flush()
    return document


def _record(document, concept, value, *, start, end, period_type="quarterly", identity=None, source="nse",
            validation_state="normalized", validation_issues=None, basis="consolidated"):
    identity = identity or digest_bytes(f"{concept}:{start}:{end}:{value}".encode())
    canonical_unit = "INR/share" if concept in {"eps_basic", "eps_diluted"} else "INR"
    return NormalizedFinancialRecord(
        id=identity, source_identity_hash=identity, company_isin=ISIN, source=source,
        financial_concept=concept if source == "nse" else f"provider_reported:{concept}",
        original_concept=concept, original_value_raw=str(value), original_numeric_value=Decimal(str(value)),
        original_unit="INR crore", scale_to_canonical=Decimal("10000000"),
        canonical_value=Decimal(str(value)) * (Decimal("1") if canonical_unit == "INR/share" else Decimal("10000000")),
        canonical_unit=canonical_unit, currency="INR",
        accounting_basis=basis, period_start=start, period_end=end, period_type=period_type,
        source_document_id=document.id if source == "nse" else None,
        source_fact_id=None, source_job_id=None,
        source_evidence_hash=document.content_sha256 if source == "nse" else "e" * 64,
        source_available_at=NOW, source_publication_date=document.filing_date if source == "nse" else None,
        revision_identity="original", source_dimensions={"html_table": "1"},
        validation_state=validation_state, validation_issues=validation_issues or [],
        source_ref="fixture-source-ref", normalization_policy_version="financial_normalization_v2",
    )


def _seed_valid_inputs(db, object_store):
    db.add(Company(isin=ISIN, legal_name="Infosys Limited"))
    _research_detection(db)
    evidence = object_store.put_bytes(b"verified parsed filing fixture")
    document = _source_document(db, evidence.sha256)
    periods = [
        (date(2025, 4, 1), date(2025, 6, 30), "100"),
        (date(2026, 4, 1), date(2026, 6, 30), "120"),
    ]
    records = []
    for start, end, revenue in periods:
        multiplier = Decimal(revenue) / Decimal(100)
        records.extend([
            _record(document, "revenue_from_operations", revenue, start=start, end=end),
            _record(document, "profit_before_tax", str(Decimal("20") * multiplier), start=start, end=end),
            _record(document, "profit_attributable_to_parent", str(Decimal("15") * multiplier), start=start, end=end),
            _record(document, "eps_basic", str(Decimal("10") * multiplier), start=start, end=end),
            _record(document, "operating_cash_flow", str(Decimal("18") * multiplier), start=start, end=end),
        ])
    db.add_all(records)
    db.flush()
    return document, records


def test_fundamental_evaluation_uses_verified_facts_and_returns_research_review_when_policy_evidence_is_missing(tmp_path):
    engine, sessions = _engine_db(tmp_path)
    store = LocalObjectStore(tmp_path / "objects")
    with sessions() as db:
        document, records = _seed_valid_inputs(db, store)
        db.commit()

        first = evaluate_company(db, company_isin=ISIN, accounting_basis="consolidated", object_store=store)
        db.commit()
        second = evaluate_company(db, company_isin=ISIN, accounting_basis="consolidated", object_store=store)
        db.commit()

        result = first["result"]
        revenue = result["branches"][1]["metrics"]
        yoy = next(item for item in revenue if item["metric"] == "revenue_quarterly_yoy")
        assert yoy["value"] == "20"
        assert yoy["status"] == "calculated_no_threshold"
        assert yoy["evidence"][0]["source_evidence_sha256"] == document.content_sha256
        assert result["branches"][3]["status"] == "calculated_research_only"
        assert any(item["metric"] == "net_profit_margin" for item in result["branches"][3]["metrics"])
        cashflow = result["branches"][4]["metrics"]
        assert any(item["metric"] == "operating_cash_flow_to_pat" for item in cashflow)
        assert result["verdict"] == "needs_review"
        assert result["threshold_rulebook"]["status"] == "research_only"
        assert result["research_policy"]["version"] == "fundamental_autonomous_v1_2026_11"
        assert any(item["criterion"] == "roe" and item["state"] == "review_required"
                   for item in result["research_policy"]["checks"])
        assert result["composition"]["qualifies_potential_trade_candidate"] is False
        assert result["composition"]["research_qualifies"] is False
        assert result["production_qualification_enabled"] is False
        assert first["evaluation_id"] == second["evaluation_id"]
        assert db.scalar(select(func.count()).select_from(FundamentalEvaluation)) == 1
        assert len(first["result"]["data_quality"]["rejected_record_reasons"]) == 0
        assert len(records) == 10
    engine.dispose()


def test_unapproved_company_and_unresolved_reconciliation_are_excluded(tmp_path):
    engine, sessions = _engine_db(tmp_path)
    store = LocalObjectStore(tmp_path / "objects")
    with sessions() as db:
        db.add(Company(isin=ISIN, legal_name="Infosys Limited"))
        evidence = store.put_bytes(b"verified parsed filing fixture")
        document = _source_document(db, evidence.sha256)
        current = _record(document, "revenue_from_operations", "100",
                          start=date(2026, 4, 1), end=date(2026, 6, 30))
        prior = _record(document, "revenue_from_operations", "90",
                        start=date(2025, 4, 1), end=date(2025, 6, 30))
        provider = _record(document, "revenue", "100", start=date(2026, 4, 1),
                           end=date(2026, 6, 30), source="upstox", validation_state="needs_review",
                           validation_issues=["provider_concept_semantics_unresolved"], identity="f" * 64)
        db.add_all((current, prior, provider))
        db.flush()
        db.add(FinancialReconciliation(
            id="9" * 64, company_isin=ISIN, provider_record_id=provider.id, filing_record_id=current.id,
            comparison_status="numeric_difference_semantics_unresolved", provider_value=Decimal("1"),
            filing_value=Decimal("2"), difference=Decimal("-1"), currency="INR",
            policy_version="financial_normalization_v2", evidence_json={}, compared_at=NOW,
        ))
        db.commit()
        with pytest.raises(EvaluationNotEligible):
            evaluate_company(db, company_isin=ISIN, accounting_basis="consolidated", object_store=store)

        _research_detection(db)
        db.commit()
        result = evaluate_company(db, company_isin=ISIN, accounting_basis="consolidated", object_store=store)
        db.commit()
        data_quality = result["result"]["data_quality"]
        assert data_quality["eligible_source_record_count"] == 1
        assert any(item["reason"] == "source_reconciliation_semantics_unresolved"
                   for item in data_quality["rejected_record_reasons"])
        assert any(item["reason"] == "source_semantics_not_approved"
                   for item in data_quality["rejected_record_reasons"])
        assert result["result"]["branches"][1]["status"] == "review"
        assert result["verdict"] == "needs_review"
    engine.dispose()


def test_later_autonomous_detector_result_removes_an_older_detection_from_evaluation_queue(tmp_path):
    engine, sessions = _engine_db(tmp_path)
    with sessions() as db:
        db.add(Company(isin=ISIN, legal_name="Infosys Limited"))
        _research_detection(db)
        db.add(TechnicalPatternResult(
            identity_sha256="1" * 64, company_isin=ISIN, pattern="VCP",
            variant="horizontal_resistance", timeframe="1D", as_of=date(2026, 8, 1),
            state="FAILED", rulebook_version="research-v1", rulebook_sha256="b" * 64,
            input_series_sha256="c" * 64, detected_at=NOW,
            evidence={"autonomous_research": {"policy_version": "autonomous_research_v1"}},
            production_qualification_enabled=False,
        ))
        db.commit()
        assert list_fundamental_queue(db)["total_companies"] == 0
        with pytest.raises(EvaluationNotEligible):
            evaluate_company(db, company_isin=ISIN, accounting_basis="consolidated",
                             object_store=LocalObjectStore(tmp_path / "objects"))
    engine.dispose()


def test_upstox_balance_totals_derive_equity_and_roe_with_formula_evidence():
    from types import SimpleNamespace

    def record(identity, concept, value, year, period_type="annual"):
        period_end = date(year, 3, 31)
        return SimpleNamespace(
            id=identity, financial_concept=concept, canonical_value=Decimal(value), canonical_unit="INR",
            accounting_basis="consolidated", period_start=date(year - 1, 4, 1), period_end=period_end,
            period_type=period_type, source="upstox", source_document_id=None, source_job_id="job",
            source_evidence_hash=identity, source_publication_date=period_end,
            source_available_at=NOW, original_concept=concept, revision_identity=identity,
            source_dimensions={},
        )

    inputs = {
        "total_assets": [record("a25", "total_assets", "553", 2025), record("a26", "total_assets", "600", 2026)],
        "total_liabilities": [record("l25", "total_liabilities", "102", 2025),
                              record("l26", "total_liabilities", "120", 2026)],
        "net_profit": [record("quarter-p26", "net_profit", "5", 2026, "quarterly"),
                       record("p26", "net_profit", "45", 2026)],
    }
    calculated = _derive_annual_metrics(inputs)
    equity = next(row for row in calculated["shareholders_equity"] if row.period_end == date(2026, 3, 31))
    assert len(calculated["return_on_equity"]) == 1
    roe = calculated["return_on_equity"][0]
    assert equity.canonical_value == Decimal("480")
    assert equity.canonical_unit == "INR"
    assert roe.period_end == date(2026, 3, 31)
    assert roe.canonical_value == Decimal("45") / ((Decimal("451") + Decimal("480")) / 2) * 100
    assert roe.source_dimensions["formula"] == "annual_net_profit / average_opening_closing_equity * 100"


def test_large_growth_and_cashflow_ratios_retain_reported_base_values_and_period_alignment():
    def record(identity, concept, value, start, end):
        return SimpleNamespace(
            id=identity, financial_concept=concept, canonical_value=Decimal(value), canonical_unit="INR",
            accounting_basis="consolidated", period_start=start, period_end=end,
            period_type="annual", source="upstox", source_document_id=None,
            source_evidence_hash=identity, source_publication_date=None,
            original_concept=concept, source_dimensions={},
        )

    prior = record("pat-fy24", "net_profit", "18300000", date(2023, 4, 1), date(2024, 3, 31))
    current = record("pat-fy25", "net_profit", "1948500000", date(2024, 4, 1), date(2025, 3, 31))
    cashflow = record("ocf-fy24", "operating_cash_flow", "1856900000", date(2023, 4, 1), date(2024, 3, 31))

    growth = _growth_observation("net_profit_annual_yoy", current, prior)
    ratio = _cashflow_metrics({"operating_cash_flow": [cashflow], "net_profit": [prior]})[0]

    assert growth["value"] == "10547.540984"
    assert [item["value"] for item in growth["evidence"]] == ["1948500000", "18300000"]
    assert ratio["value"] == "10146.994536"
    assert [item["value"] for item in ratio["evidence"]] == ["1856900000", "18300000"]
    assert ratio["period"]["start"] == "2023-04-01" and ratio["period"]["end"] == "2024-03-31"


def test_three_year_revenue_cagr_requires_contiguous_annual_periods(tmp_path):
    engine, sessions = _engine_db(tmp_path)
    store = LocalObjectStore(tmp_path / "objects")
    with sessions() as db:
        db.add(Company(isin=ISIN, legal_name="Infosys Limited"))
        _research_detection(db)
        evidence = store.put_bytes(b"verified annual filing fixture")
        document = _source_document(db, evidence.sha256)
        values = [(2023, "100"), (2024, "110"), (2025, "121"), (2026, "133.1")]
        db.add_all(_record(
            document, "revenue_from_operations", value,
            start=date(year - 1, 4, 1), end=date(year, 3, 31), period_type="annual",
        ) for year, value in values)
        db.commit()
        result = evaluate_company(db, company_isin=ISIN, accounting_basis="consolidated", object_store=store)
        cagr = next(metric for metric in result["result"]["branches"][1]["metrics"]
                    if metric["metric"] == "revenue_annual_cagr")
        assert cagr["value"] == "10"
        assert cagr["years"] == 3
        assert cagr["status"] == "calculated_no_threshold"
    engine.dispose()


@pytest.mark.asyncio
async def test_fundamental_api_is_local_only_and_evaluates_without_approval(tmp_path):
    engine, sessions = _engine_db(tmp_path)
    with sessions() as db:
        db.add(Company(isin=ISIN, legal_name="Infosys Limited"))
        db.commit()
    app = FastAPI()
    app.include_router(router)

    def override_db():
        with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
                                 base_url="http://test") as client:
        queue = await client.get("/api/v1/fundamental-evaluation/queue")
        assert queue.status_code == 200
        assert queue.json()["total_companies"] == 0
        blocked = await client.post(f"/api/v1/companies/{ISIN}/fundamental-evaluations", json={
            "accounting_basis": "consolidated",
        })
        assert blocked.status_code == 409
        with sessions() as session:
            _research_detection(session)
            session.commit()
        approved_queue = await client.get("/api/v1/fundamental-evaluation/queue")
        assert approved_queue.json()["total_companies"] == 1
        evaluated = await client.post(f"/api/v1/companies/{ISIN}/fundamental-evaluations", json={
            "accounting_basis": "consolidated",
        })
        assert evaluated.status_code == 200
        assert evaluated.json()["verdict"] == "needs_review"
        assert evaluated.json()["result"]["composition"]["qualifies_potential_trade_candidate"] is False
        stored = await client.get(f"/api/v1/companies/{ISIN}/fundamental-evaluations")
        assert stored.json()["total"] == 1
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("192.0.2.9", 1234)),
                                 base_url="http://test") as client:
        denied = await client.get("/api/v1/fundamental-evaluation/queue")
        assert denied.status_code == 403
    engine.dispose()


def test_negative_sales_growth_is_a_hard_rejection_even_when_other_v1_evidence_is_missing():
    evidence_hash = "e" * 64

    class Record:
        def __init__(self, concept, period_end, value, period_type="quarterly"):
            self.id = f"{concept}-{period_end}"
            self.source = "nse"
            self.source_document_id = "document"
            self.source_evidence_hash = evidence_hash
            self.source_publication_date = date(2026, 1, 1)
            self.original_concept = concept
            self.financial_concept = concept
            self.canonical_value = Decimal(value)
            self.canonical_unit = "INR"
            self.period_end = period_end
            self.period_type = period_type

    sales = [
        Record("revenue_from_operations", date(2025, 6, 30), "100"),
        Record("revenue_from_operations", date(2025, 9, 30), "100"),
        Record("revenue_from_operations", date(2026, 6, 30), "90"),
        Record("revenue_from_operations", date(2026, 9, 30), "95"),
        Record("revenue_from_operations", date(2026, 12, 31), "99"),
    ]
    policy = _evaluate_v1_research_policy({"revenue_from_operations": sales}, "Technology")
    sales_check = next(item for item in policy["checks"] if item["criterion"] == "quarterly_sales_yoy")
    assert sales_check["state"] == "failed"
    assert policy["verdict"] == "weak_fundamentals"
    assert "quarterly_sales_yoy_below_policy" in policy["rejection_reasons"]
    assert sales_check["reason"] == "comparable_prior_year_period_missing"
    assert policy["review_reasons"]


@pytest.mark.parametrize("sector", ["Technology", "NBFC"])
def test_stale_roe_does_not_establish_a_mandatory_failure(sector):
    older_roe = SimpleNamespace(
        id="roe-25", financial_concept="return_on_equity", canonical_value=Decimal(4),
        canonical_unit="percent", period_type="annual", period_end=date(2025, 3, 31),
        source="nse", source_document_id="filing", source_evidence_hash="e" * 64,
        source_publication_date=date(2025, 5, 1), original_concept="ROE", source_dimensions={},
    )
    latest_assets = SimpleNamespace(period_type="annual", period_end=date(2026, 3, 31), source="nse")
    policy = _evaluate_v1_research_policy({"return_on_equity": [older_roe], "total_assets": [latest_assets]}, sector)
    check = next(item for item in policy["checks"] if item["criterion"] == "roe")
    assert check["state"] == "review_required"
    assert check["reason"] == "latest_fiscal_year_evidence_missing"
    assert policy["verdict"] == "needs_review"

    policy = _evaluate_v1_research_policy({"return_on_equity": [older_roe]}, sector)
    assert policy["verdict"] == "weak_fundamentals"


def test_missing_optional_sector_label_does_not_create_a_fundamental_review_blocker():
    policy = _evaluate_v1_research_policy({}, None)

    assert not any(check["criterion"] == "company_sector_scope" for check in policy["checks"])
    assert "sector_evidence_missing" not in policy["review_reasons"]


def test_depository_uses_financial_policy_without_lending_metrics():
    policy = _evaluate_v1_research_policy({}, "Depository services")
    assert policy["version"] == "financial_sector_research_v1_2026_11"
    assert {check["criterion"] for check in policy["checks"]} == {
        "annual_net_profit_growth", "roe", "quarterly_eps_yoy", "financial_subsector_metrics",
    }


def test_latest_eps_failure_is_decisive_with_a_missing_adjacent_quarter():
    def eps(end, value):
        return SimpleNamespace(
            id=end.isoformat(), financial_concept="eps_basic", canonical_value=Decimal(value),
            canonical_unit="INR/share", period_type="quarterly", period_end=end, source="nse",
            source_document_id="filing", source_evidence_hash="e" * 64,
            source_publication_date=date(2026, 11, 1), original_concept="Basic EPS", source_dimensions={},
        )

    prior = eps(date(2025, 9, 30), 10)
    latest = eps(date(2026, 9, 30), 11)
    policy = _evaluate_v1_research_policy({"eps_basic": [prior, latest]}, "Technology")
    check = next(item for item in policy["checks"] if item["criterion"] == "quarterly_eps_yoy")
    assert check["state"] == "failed"
    assert check["value"] == ["10"]
    assert check["reason"] == "requires_2_comparable_quarterly_periods"
    assert policy["verdict"] == "weak_fundamentals"


def test_watchlist_reports_missing_latest_session_prices_without_strong_evaluations(tmp_path, monkeypatch):
    engine, factory = _engine_db(tmp_path)
    monkeypatch.setattr("app.services.fundamental_evaluation.current_research_detections",
                        lambda db: [{"company_isin": ISIN}])
    monkeypatch.setattr("app.services.exchange_calendar.latest_completed_session",
                        lambda *args, **kwargs: {"session_date": "2026-11-27"})
    monkeypatch.setattr("app.services.exchange_calendar.next_trading_session",
                        lambda *args, **kwargs: "2026-11-30")

    with factory() as db:
        result = list_potential_trade_candidates(db)

    assert result["strong_evaluation_count"] == 0
    assert result["items"] == []
    assert "latest_completed_session_price_missing" in result["blocked_by"]
    engine.dispose()


def test_worker_reevaluates_current_candidate_after_fundamental_collection(db, tmp_path, monkeypatch):
    from app.worker import run_once

    db.add(Company(isin=ISIN, legal_name="Infosys Limited"))
    _research_detection(db)
    job = CollectionJob(
        id="worker-fundamental-job", idempotency_key=digest_bytes(b"worker-fundamental-job"),
        company_isin=ISIN, source="upstox", adapter_family="market_data",
        operation="collect_quarterly_income_statement", scope={"accounting_basis": "consolidated"},
        requested_from_date=date(2026, 6, 30), requested_to_date=date(2026, 6, 30),
        status="completed", attempts=1, output_refs={}, created_at=NOW, updated_at=NOW,
    )
    db.add(job)
    db.commit()

    class SessionContext:
        def __enter__(self):
            return db

        def __exit__(self, exc_type, exc_value, traceback):
            return False

    settings = SimpleNamespace(data_objects_dir=tmp_path / "worker-objects")
    monkeypatch.setattr("app.worker.get_settings", lambda: settings)
    monkeypatch.setattr("app.worker.SessionLocal", SessionContext)
    monkeypatch.setattr("app.worker.queue_due_daily_run", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.worker.process_next_daily_run", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.worker.run_next_collection_job", lambda *args, **kwargs:
                        SimpleNamespace(job_id=job.id, status=job.status))
    monkeypatch.setattr("app.worker._refresh_readiness", lambda *args, **kwargs: {"status": "updated"})
    monkeypatch.setattr("app.worker._write_heartbeat", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.services.financial_normalization.normalize_company_financial_sources",
                        lambda *args, **kwargs: {"nse_records_created": 2, "upstox_records_created": 3,
                                                 "issues": []})
    monkeypatch.setattr("app.services.fundamental_evaluation.evaluate_company", lambda *args, **kwargs: {
        "evaluation_id": "candidate-evaluation", "verdict": "needs_review",
    })

    result = run_once(initialize=False)
    assert result["fundamental_workflow"] == {
        "status": "evaluated", "verdict": "needs_review", "evaluation_id": "candidate-evaluation",
        "normalized_records_created": 5, "normalization_issue_count": 0,
    }
