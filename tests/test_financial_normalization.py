import json
import pytest
from datetime import date
from decimal import Decimal

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.db import Base
from app.models import (
    CollectionJob, Company, FinancialFact, FinancialReconciliation, NormalizedFinancialRecord, SourceDocument,
)
from app.services.canonical import digest_bytes
from app.services.fundamentals import _summarize_income_statement
from app.services.financial_normalization import (
    normalize_company_financial_sources, normalize_nse_document,
    normalize_upstox_autonomous_statement, normalize_upstox_income_statement,
)
from app.storage.object_store import LocalObjectStore


ISIN = "INE002A01018"
PERIOD_START = date(2026, 4, 1)
PERIOD_END = date(2026, 6, 30)


def _job(*, source, operation, basis="consolidated", job_id, company_isin=ISIN):
    return CollectionJob(
        id=job_id,
        idempotency_key=digest_bytes(job_id.encode()),
        company_isin=company_isin,
        source=source,
        adapter_family="filing" if source == "nse" else "market_data",
        operation=operation,
        scope={"accounting_basis": basis},
        requested_from_date=PERIOD_START,
        requested_to_date=PERIOD_END,
        status="completed",
        attempts=1,
        output_refs={},
    )


def _filing_fact(*, source_doc_id, label, value, row, period_type="quarterly", unit="INR_lakhs"):
    context = f"nsehtml_t1_r{row}_c1_{period_type}"
    return FinancialFact(
        source_document_id=source_doc_id,
        company_isin=ISIN,
        fact_identity_hash=digest_bytes(context.encode()),
        raw_label=label,
        normalized_metric_name=label.casefold(),
        xbrl_qname="nse-html:" + label.casefold().replace(" ", "_"),
        context_ref=context,
        unit_ref="html_" + unit,
        dimensions={"html_table": "1", "html_row": str(row), "period_type": period_type},
        value_raw=str(value),
        numeric_value=Decimal(value),
        text_value=None,
        unit=unit,
        period_start=PERIOD_START,
        period_end=PERIOD_END,
        accounting_basis="consolidated",
        revision_identity="original",
        source_ref=f"https://nse.invalid/filing#context={context}",
    )


def test_financial_normalization_maps_documented_upstox_categories_and_is_idempotent(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'financial_normalization.sqlite'}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Company(isin=ISIN, legal_name="Fixture Issuer"))
        second_isin = "INE003A01020"
        db.add(Company(isin=second_isin, legal_name="Second Fixture Issuer"))
        filing_job = _job(source="nse", operation="discover_download_parse_ixbrl", job_id="nse-job-normalized")
        provider_job = _job(source="upstox", operation="collect_quarterly_income_statement", job_id="upstox-job-normalized")
        second_provider_job = _job(source="upstox", operation="collect_quarterly_income_statement", job_id="upstox-job-second", company_isin=second_isin)
        db.add_all((filing_job, provider_job, second_provider_job))
        db.flush()
        document = SourceDocument(
            id="source-document-normalized", collection_job_id=filing_job.id, company_isin=ISIN, exchange="NSE",
            source="nse", source_document_id="fixture-filing.html", source_url="https://nse.invalid/filing.html",
            document_type="financial_filing", reporting_period_label="Q1 FY2027", period_start=PERIOD_START,
            period_end=PERIOD_END, filing_date=date(2026, 7, 23), audited_status="audited",
            accounting_basis="consolidated", revision_identity="original", content_sha256="c" * 64,
            storage_key="c" * 64, content_type="text/html", parse_status="parsed", parsed_object_hash="d" * 64,
            metadata_json={},
        )
        db.add(document)
        db.flush()
        db.add_all([
            _filing_fact(source_doc_id=document.id, label="Revenue from operations", value="4821100", row=6),
            _filing_fact(source_doc_id=document.id, label="Total income", value="4919500", row=8),
            _filing_fact(source_doc_id=document.id, label="Total profit before tax", value="1102800", row=26),
            _filing_fact(source_doc_id=document.id, label="Total profit (loss) for period", value="777500", row=42),
            _filing_fact(source_doc_id=document.id, label="Profit or loss, attributable to owners of parent", value="776900", row=46),
            _filing_fact(source_doc_id=document.id, label="Revenue from operations", value="4821100", row=6, period_type="year_to_date"),
        ])
        db.flush()

        response = {
            "status": "success",
            "data": {
                "type": "consolidated", "time_period": "quarterly", "units_in": "crore",
                "income_statement": [
                    {"category": "revenue", "history": [{"period": "Jun 2026", "value": 49195.0}]},
                    {"category": "operating_profit", "history": [{"period": "Jun 2026", "value": 11028.0}]},
                    {"category": "net_profit", "history": [{"period": "Jun 2026", "value": 7775.0}]},
                ],
                "full_statement": [],
            },
        }
        body = json.dumps(response).encode()
        response_hash = digest_bytes(body)
        provider_job.output_refs = {"income_statement_raw": response_hash}
        second_provider_job.output_refs = {"income_statement_raw": response_hash}
        db.flush()

        assert normalize_nse_document(db, document) == 6
        assert normalize_upstox_income_statement(db, provider_job, body) == 3
        assert normalize_upstox_income_statement(db, second_provider_job, body) == 3
        assert normalize_nse_document(db, document) == 0
        assert normalize_upstox_income_statement(db, provider_job, body) == 0
        db.commit()

        records = db.scalars(select(NormalizedFinancialRecord).where(
            NormalizedFinancialRecord.company_isin == ISIN,
        )).all()
        provider_revenue = next(record for record in records if record.source == "upstox" and record.original_concept == "revenue")
        nse_revenue = next(record for record in records if record.source == "nse" and record.financial_concept == "revenue_from_operations" and record.period_type == "quarterly")
        nse_total_income = next(record for record in records if record.source == "nse" and record.financial_concept == "total_income")
        assert provider_revenue.financial_concept == "revenue_from_operations"
        assert provider_revenue.validation_state == "normalized"
        assert provider_revenue.normalization_policy_version == "financial_normalization_autonomous_v1"
        assert provider_revenue.original_numeric_value == Decimal("49195.0")
        assert provider_revenue.canonical_value == Decimal("491950000000.000000000000")
        assert provider_revenue.original_unit == "crore" and provider_revenue.canonical_unit == "INR"
        assert provider_revenue.source_evidence_hash == response_hash
        assert provider_revenue.period_start == PERIOD_START and provider_revenue.period_end == PERIOD_END
        assert nse_revenue.canonical_value == Decimal("482110000000.000000000000")
        assert nse_total_income.canonical_value == provider_revenue.canonical_value
        assert any(record.source == "nse" and record.period_type == "year_to_date" for record in records)

        reconciliations = db.scalars(select(FinancialReconciliation).where(
            FinancialReconciliation.company_isin == ISIN,
        )).all()
        assert not reconciliations
        assert db.scalar(select(func.count()).select_from(NormalizedFinancialRecord)) == 12
        assert db.scalar(select(func.count()).select_from(NormalizedFinancialRecord).where(
            NormalizedFinancialRecord.company_isin == second_isin,
        )) == 3
        assert db.scalar(select(func.count()).select_from(FinancialReconciliation)) == 0
    engine.dispose()


def test_upstox_period_labels_create_separate_quarter_and_annual_ranges():
    from app.services.financial_normalization import _upstox_period

    quarter = _upstox_period({"period": "Jun 2026", "value": 10}, "quarterly")
    year = _upstox_period({"period": "Mar 2026", "value": 40}, "annual")
    assert quarter == (date(2026, 4, 1), date(2026, 6, 30))
    assert year == (date(2025, 4, 1), date(2026, 3, 31))


def test_upstox_null_statement_value_is_reported_as_missing_instead_of_failing_the_job():
    body = json.dumps({"status": "success", "data": {
        "type": "consolidated", "time_period": "yearly", "units_in": "crore",
        "income_statement": [
            {"category": category, "history": [{"period": "Mar 2026", "value": value}]}
            for category, value in (("revenue", 10), ("operating_profit", 2), ("net_profit", 1))
        ],
        "full_statement": [{"particular": "Revenue", "history": [{"period": "Mar 2026", "value": None}]}],
    }}).encode()

    categories, full_statement, issues = _summarize_income_statement(body, "consolidated", "yearly")

    assert len(categories) == 3
    assert full_statement == [{"particular": "Revenue", "periods": []}]
    assert issues == ["empty_annual_history:Revenue"]


def test_normalizer_recovers_failed_statement_from_its_stored_successful_response(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'recover_stored_response.sqlite'}")
    Base.metadata.create_all(engine)
    store = LocalObjectStore(tmp_path / "objects")
    with Session(engine) as db:
        db.add(Company(isin=ISIN, legal_name="Fixture Issuer"))
        job = _job(source="upstox", operation="collect_annual_income_statement", job_id="failed-upstox-income")
        body = json.dumps({"status": "success", "data": {
            "type": "consolidated", "time_period": "yearly", "units_in": "crore",
            "income_statement": [
                {"category": category, "history": [{"period": "Mar 2026", "value": value}]}
                for category, value in (("revenue", 10), ("operating_profit", 2), ("net_profit", 1))
            ],
            "full_statement": [{"particular": "Revenue", "history": [{"period": "Mar 2026", "value": None}]}],
        }}).encode()
        job.status = "failed"
        job.error_code = "data_validation_error"
        job.output_refs = {"income_statement_raw": store.put_bytes(body).sha256}
        db.add(job)
        db.flush()

        result = normalize_company_financial_sources(db, store, ISIN)

        assert result["upstox_records_created"] == 3, result
        assert result["issues"] == []
        assert job.status == "completed_with_issues"
        assert job.error_code is None and job.error_message is None
        assert job.result_json["recovered_from_stored_response"] is True
        assert db.scalar(select(func.count()).select_from(NormalizedFinancialRecord)) == 3
    engine.dispose()


def test_autonomous_upstox_normalization_preserves_eps_units_and_maps_statement_lines(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'autonomous_financials.sqlite'}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Company(isin=ISIN, legal_name="Fixture Issuer"))
        income = _job(source="upstox", operation="collect_annual_income_statement", job_id="autonomous-income")
        cash = _job(source="upstox", operation="collect_cash_flow", job_id="autonomous-cash")
        balance = _job(source="upstox", operation="collect_balance_sheet", job_id="autonomous-balance")
        db.add_all((income, cash, balance))
        db.flush()

        def store(job, key, data):
            body = json.dumps({"status": "success", "data": {
                "type": "consolidated", "units_in": "crore", **data,
            }}).encode()
            job.output_refs = {key: digest_bytes(body)}
            db.flush()
            return body

        annual = [{"period": "Mar 2023", "value": 10}, {"period": "Mar 2024", "value": 11},
                  {"period": "Mar 2025", "value": 12}, {"period": "Mar 2026", "value": 13}]
        income_body = store(income, "income_statement_raw", {
            "time_period": "yearly",
            "income_statement": [
                {"category": "revenue", "history": annual},
                {"category": "Basic EPS", "history": [{"period": item["period"], "value": 8.5} for item in annual]},
            ], "full_statement": [
                {"particular": label, "history": [{"period": item["period"], "value": value}
                                                    for item in annual]}
                for label, value in (
                    ("Total Revenue", 14), ("Total Expenses", 9), ("Other Income", 1),
                    ("Profit Before Tax", 4), ("Profit After Tax", 3), ("EPS - Basic", 8.5),
                    ("EPS - Diluted", 2.4), ("Operating Profit", 5), ("EBITDA", 6),
                    ("Total Assets", 50), ("Current Liabilities", 10),
                    ("Shareholders' Equity", 30), ("Total Borrowings", 12),
                    ("Cash and Cash Equivalents", 4),
                )
            ],
        })
        cash_body = store(cash, "cash_flow_raw", {
            "time_period": "yearly",
            "cash_flow": [{"category": "operating", "history": [{"period": "Mar 2026", "value": 5}]}],
            "full_statement": [],
        })
        balance_body = store(balance, "balance_sheet_raw", {
            "time_period": "yearly",
            "history": [
                {"period": "Mar 2025", "total_asset": 40, "total_liability": 8},
                {"period": "Mar 2026", "total_asset": 50, "total_liability": 10},
            ],
            "full_statement": [
                {"particular": "Total Assets", "history": [{"period": "Mar 2026", "value": 50}]},
                {"particular": "Current Liabilities", "history": [{"period": "Mar 2026", "value": 10}]},
            ],
        })
        assert normalize_upstox_autonomous_statement(db, income, income_body) == 64
        assert normalize_upstox_autonomous_statement(db, cash, cash_body) == 1
        assert normalize_upstox_autonomous_statement(db, balance, balance_body) == 4
        rows = db.scalars(select(NormalizedFinancialRecord)).all()
        eps = next(row for row in rows if row.financial_concept == "eps_basic")
        revenue = next(row for row in rows if row.financial_concept == "revenue_from_operations")
        ocf = next(row for row in rows if row.financial_concept == "operating_cash_flow")
        total_liabilities = next(row for row in rows if row.financial_concept == "total_liabilities"
                                 and row.period_end == date(2026, 3, 31))
        current_liabilities = next(row for row in rows if row.financial_concept == "current_liabilities")
        assert {row.financial_concept for row in rows} >= {
            "total_income", "total_expenses", "other_income", "profit_before_tax", "net_profit",
            "eps_basic", "eps_diluted", "operating_profit", "ebitda", "total_assets",
            "current_liabilities", "shareholders_equity", "total_debt", "cash_and_cash_equivalents",
        }
        assert eps.canonical_value == Decimal("8.5") and eps.canonical_unit == "INR/share"
        assert revenue.canonical_value == Decimal("100000000") and revenue.period_type == "annual"
        assert ocf.canonical_value == Decimal("50000000")
        assert total_liabilities.canonical_value == Decimal("100000000")
        assert current_liabilities.canonical_value == Decimal("100000000")
        assert all(row.validation_state == "normalized" for row in rows)
    engine.dispose()


def test_nse_concept_mapping_preserves_discontinued_operations_and_eps_scope():
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from app.services.financial_normalization import NORMALIZATION_POLICY_VERSION, _from_nse_fact

    document = SimpleNamespace(
        company_isin=ISIN, source="nse", id="fixture-document", collection_job_id=None, content_sha256="a" * 64,
        ingested_at=datetime(2026, 7, 23, tzinfo=timezone.utc), filing_date=date(2026, 7, 23),
        revision_identity="original", accounting_basis="consolidated", reporting_period_label="Q1 FY2027",
    )
    labels = {
        "Profit before tax": "profit_before_tax",
        "Total profit before tax": "profit_before_tax",
        "Basic earnings (loss) per share from continuing operations": "eps_basic",
        "Basic earnings (loss) per share from continuing and discontinued operations": "eps_basic_continuing_and_discontinued_operations",
        "Basic earnings (loss) per share from discontinued operations": "eps_basic_discontinued_operations",
        "Diluted earnings (loss) per share from continuing operations": "eps_diluted",
        "Diluted earnings (loss) per share from continuing and discontinued operations": "eps_diluted_continuing_and_discontinued_operations",
        "Diluted earnings (loss) per share from discontinued operations": "eps_diluted_discontinued_operations",
        "Net profit (loss) from discontinued operation after tax": "net_profit_discontinued_operations",
        "Profit (loss) from discontinued operations before tax": "profit_before_tax_discontinued_operations",
        "Profit or loss, attributable to owners of parent": "profit_attributable_to_parent",
        "Total profit or loss, attributable to non-controlling interests": "profit_attributable_to_non_controlling_interests",
    }
    results = {}
    for index, (label, expected) in enumerate(labels.items()):
        unit = "INR/share" if "per share" in label.casefold() else "INR"
        fact = SimpleNamespace(
            id=f"fact-{index}", unit=unit, raw_label=label, numeric_value=Decimal("1"), value_raw="1",
            dimensions={"period_type": "quarterly"}, text_value=None,
            period_start=PERIOD_START, period_end=PERIOD_END, context_ref=f"ctx-{index}",
            unit_ref=unit, source_ref=f"fixture#{index}",
        )
        record = _from_nse_fact(document, fact)
        assert record["financial_concept"] == expected
        assert record["validation_state"] == "normalized"
        assert record["normalization_policy_version"] == NORMALIZATION_POLICY_VERSION == "financial_normalization_v3"
        results[label] = record["financial_concept"]

    assert len(set(results.values())) == len(results) - 1
    assert results["Basic earnings (loss) per share from continuing operations"] != results[
        "Basic earnings (loss) per share from continuing and discontinued operations"
    ]


def test_ocr_value_retains_evidence_and_requires_review():
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from app.services.financial_normalization import _from_nse_fact
    fact = _filing_fact(source_doc_id="ocr-doc", label="Revenue from operations", value=Decimal("725"), row=1)
    fact.dimensions = {**fact.dimensions, "ocr": "True"}
    doc = SimpleNamespace(company_isin=ISIN, source="issuer", accounting_basis="consolidated",
        id="ocr-doc", collection_job_id="ocr-job", content_sha256="a"*64,
        ingested_at=datetime.now(timezone.utc), filing_date=date(2026,8,1), revision_identity="original")
    record = _from_nse_fact(doc, fact)
    assert record["validation_state"] == "needs_review"
    assert "ocr_value_requires_corroboration" in record["validation_issues"]
    assert record["canonical_value"] == Decimal("72500000")
    assert record["source_dimensions"]["ocr"] == "True"


@pytest.mark.parametrize("total,aligned", [(617,1),(618,0)])
def test_summary_revenue_is_excluded_only_when_explicit_totals_prove_other_income(db,total,aligned):
    from app.services.financial_normalization import align_upstox_summary_totals
    db.add(Company(isin=ISIN, legal_name="Issuer"))
    job = _job(source="upstox", operation="collect_annual_income_statement", job_id="alignment")
    body = json.dumps({"status":"success", "data":{"type":"consolidated", "units_in":"crore", "time_period":"yearly",
        "income_statement":[{"category":"revenue","history":[{"period":"Mar 2026","value":617}]}],
        "full_statement":[{"particular":label,"history":[{"period":"Mar 2026","value":value}]} for label,value in
                          [("Revenue",610),("Other Income",7),("Total Revenue",total)]]}}).encode()
    job.output_refs = {"income_statement_raw":digest_bytes(body)}
    db.add(job)
    db.flush()
    normalize_upstox_autonomous_statement(db, job, body)
    assert align_upstox_summary_totals(db, ISIN) == aligned
    assert align_upstox_summary_totals(db, ISIN) == 0
    rows = db.scalars(select(NormalizedFinancialRecord)).all()
    summary = next(r for r in rows if r.original_concept == "revenue")
    detail = next(r for r in rows if r.original_concept == "Revenue")
    assert summary.canonical_value == Decimal("6170000000") and summary.validation_state == ("needs_review" if aligned else "normalized")
    assert detail.canonical_value == Decimal("6100000000") and detail.validation_state == "normalized"
    assert bool(summary.source_dimensions.get("semantic_alignment_evidence")) == bool(aligned)
