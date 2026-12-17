from datetime import date
from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import monotonic

import httpx
import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.adapters.nse_filings import NSEFilingAdapter, NSEListingEntry, parse_financial_document, parse_ixbrl
from app.core.errors import DataValidationError
from app.models import CollectionJob, Company, FetchEvent, FinancialFact, SourceDocument
from app.db import Base
from app.services.canonical import canonical_json_bytes, digest_bytes
from app.services.filings import collect_nse_filing, reprocess_nse_filing_source
from app.storage.object_store import LocalObjectStore


FIXTURE = Path(__file__).parent / "fixtures" / "nse_ril_ixbrl_sample.html"
REAL_NSE_DOC = Path(__file__).resolve().parents[1] / "data" / "objects" / "81" / "817489b50ad86fa63465a05446c6916f67277fdec12bd3dcb9468cc755972717"
REAL_NSE_DOC_HASH = "817489b50ad86fa63465a05446c6916f67277fdec12bd3dcb9468cc755972717"
DOCUMENT_URL = "https://nsearchives.nseindia.com/corporate/ixbrl/INTEGRATED_FILING_INDAS_TEST_iXBRL_WEB.html"


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'filings.sqlite'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def listing_entry(*, revision="original", url=DOCUMENT_URL):
    return NSEListingEntry(
        company_isin="INE002A01018",
        company_name="RELIANCE INDUSTRIES LIMITED",
        source_url=url,
        reporting_period_label="Q1 FY27",
        period_start=date(2026, 4, 1),
        period_end=date(2026, 6, 30),
        filing_date=date(2026, 7, 17),
        audited_status="unaudited",
        accounting_basis="standalone",
        revision_identity=revision,
    )


def adapter_for(response_factory, calls):
    def handler(request):
        calls.append(request.url)
        return response_factory()

    return NSEFilingAdapter(client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)))


def test_nse_filing_is_stored_parsed_and_idempotent(db, tmp_path):
    body = FIXTURE.read_bytes()
    calls = []
    adapter = adapter_for(lambda: httpx.Response(200, headers={"Content-Type": "text/html; charset=utf-8"}, content=body), calls)
    candidate = adapter.discover(listing_entry())
    store = LocalObjectStore(tmp_path / "objects")

    first = collect_nse_filing(db, store, candidate, adapter)
    second = collect_nse_filing(db, store, candidate, adapter)

    assert first.status == second.status == "completed"
    assert first.source_document_id == second.source_document_id
    assert first.content_sha256 == digest_bytes(body)
    assert len(calls) == 1
    assert db.scalar(select(func.count()).select_from(CollectionJob)) == 1
    assert db.scalar(select(func.count()).select_from(FetchEvent)) == 1
    document = db.get(SourceDocument, first.source_document_id)
    assert document.parse_status == "parsed"
    assert document.storage_key == document.content_sha256
    assert document.parsed_object_hash == digest_bytes(store.read_bytes(document.parsed_object_hash))
    assert store.read_bytes(document.content_sha256) == body
    assert db.scalar(select(func.count()).select_from(FinancialFact)) == 3

    revenue = db.scalar(select(FinancialFact).where(FinancialFact.xbrl_qname == "in-gaap:RevenueFromOperations"))
    assert revenue.raw_label == "Revenue from operations"
    assert revenue.normalized_metric_name == "revenue from operations"
    assert revenue.numeric_value == Decimal("166013")
    assert revenue.unit == "iso4217:INR"
    assert revenue.dimensions == {"in-gaap:BusinessSegmentsAxis": "in-gaap:OilToChemicalsMember"}
    assert revenue.period_start == date(2026, 4, 1)
    assert revenue.period_end == date(2026, 6, 30)

    loss = db.scalar(select(FinancialFact).where(FinancialFact.xbrl_qname == "in-gaap:ProfitLoss"))
    assert loss.numeric_value == Decimal("-125")
    text_fact = db.scalar(select(FinancialFact).where(FinancialFact.xbrl_qname == "in-gaap:AuditOpinion"))
    assert text_fact.text_value == "Unmodified opinion"
    parsed_once = parse_ixbrl(body, candidate)
    parsed_twice = parse_ixbrl(body, candidate)
    assert digest_bytes(canonical_json_bytes([fact.__dict__ for fact in parsed_once])) == digest_bytes(
        canonical_json_bytes([fact.__dict__ for fact in parsed_twice])
    )
    changed_metadata = NSEListingEntry(**{**listing_entry().__dict__, "filing_date": date(2026, 7, 18)})
    with pytest.raises(DataValidationError, match="conflicts with previously stored provenance"):
        collect_nse_filing(db, store, adapter.discover(changed_metadata), adapter)
    assert len(calls) == 1


def test_failed_parse_keeps_immutable_document_and_marks_job_failed(db, tmp_path):
    body = b"<html><body>not an iXBRL filing</body></html>"
    calls = []
    adapter = adapter_for(lambda: httpx.Response(200, headers={"Content-Type": "text/html"}, content=body), calls)
    candidate = adapter.discover(listing_entry())
    store = LocalObjectStore(tmp_path / "objects")

    result = collect_nse_filing(db, store, candidate, adapter)

    assert result.status == "failed"
    assert result.error_code == "DataValidationError"
    job = db.get(CollectionJob, result.job_id)
    document = db.get(SourceDocument, result.source_document_id)
    assert job.status == "failed"
    assert document.parse_status == "failed"
    assert document.content_sha256 == digest_bytes(body)
    assert store.read_bytes(document.storage_key) == body
    assert db.scalar(select(func.count()).select_from(FinancialFact)) == 0
    assert db.scalar(select(FetchEvent).where(FetchEvent.job_id == job.id)).outcome == "success"


def test_content_dispatch_preserves_standard_xbrl_and_parses_rendered_indas_filing():
    xbrl = b'''<?xml version="1.0"?><xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:in-gaap="https://example.test/gaap">
      <xbrli:context id="q1"><xbrli:entity><xbrli:identifier scheme="isin">INE002A01018</xbrli:identifier></xbrli:entity>
        <xbrli:period><xbrli:startDate>2026-04-01</xbrli:startDate><xbrli:endDate>2026-06-30</xbrli:endDate></xbrli:period></xbrli:context>
      <xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
      <in-gaap:Revenue contextRef="q1" unitRef="INR">123.45</in-gaap:Revenue></xbrli:xbrl>'''
    fact = parse_financial_document(xbrl, NSEFilingAdapter().discover(listing_entry()))[0]
    assert fact.numeric_value == Decimal("123.45")
    assert fact.unit == "iso4217:INR"

    assert REAL_NSE_DOC.exists()
    body = REAL_NSE_DOC.read_bytes()
    assert digest_bytes(body) == REAL_NSE_DOC_HASH
    candidate = NSEFilingAdapter().discover(NSEListingEntry(
        company_isin="INE009A01021",
        company_name="INFOSYS LIMITED",
        source_url="https://nsearchives.nseindia.com/corporate/ixbrl/INTEGRATED_FILING_INDAS_INFOSYS_iXBRL_WEB.html",
        reporting_period_label="Q1 FY2027",
        period_start=date(2026, 4, 1),
        period_end=date(2026, 6, 30),
        filing_date=date(2026, 7, 23),
        audited_status="audited",
        accounting_basis="consolidated",
        revision_identity="original",
    ))
    facts = parse_financial_document(body, candidate)
    main = [fact for fact in facts if fact.dimensions["html_table"] == "1"]
    for label, expected in {
        "revenue from operations": Decimal("4821100"),
        "other income": Decimal("98400"),
        "total income": Decimal("4919500"),
        "total expenses": Decimal("3816700"),
        "total profit before tax": Decimal("1102800"),
        "total tax expenses": Decimal("325300"),
        "total profit (loss) for period": Decimal("777500"),
        "profit or loss, attributable to owners of parent": Decimal("776900"),
        "basic earnings (loss) per share from continuing operations": Decimal("19.19"),
        "diluted earnings (loss) per share from continuing operations": Decimal("19.17"),
        "paid-up equity share capital": Decimal("202500"),
        "face value of equity share capital": Decimal("5"),
    }.items():
        fact = next(item for item in main if item.normalized_metric_name == label and item.dimensions["period_type"] == "quarterly")
        assert fact.numeric_value == expected
        assert fact.period_start == date(2026, 4, 1)
        assert fact.period_end == date(2026, 6, 30)
    assert next(item for item in main if item.normalized_metric_name == "revenue from operations" and item.dimensions["period_type"] == "quarterly").numeric_value / 100 == Decimal("48211")
    assert next(item for item in main if item.normalized_metric_name == "basic earnings (loss) per share from continuing operations").unit == "INR_per_share"
    assert next(item for item in main if item.normalized_metric_name == "face value of equity share capital").unit == "INR_per_share"
    assert any(item.numeric_value == Decimal("-10300") for item in main)
    assert any(item.value_raw == "0" and item.numeric_value == Decimal("0") for item in main)
    assert any(item.value_raw == "" and item.numeric_value is None for item in facts)
    duplicate_revenue = [item for item in facts if item.normalized_metric_name == "revenue from operations"]
    assert len(duplicate_revenue) > 2
    assert len({item.context_ref for item in duplicate_revenue}) == len(duplicate_revenue)


def test_indas_html_supports_annual_standalone_units_and_empty_values():
    body = '''<html><table>
      <tr><td>ISIN</td><td>INE002A01018</td></tr>
      <tr><td>Description of presentation currency</td><td>INR</td></tr>
      <tr><td>Level of rounding used in financial results</td><td>Crores</td></tr>
      <tr><td>Reporting Type</td><td>Annual</td></tr>
      <tr><td>Nature of report standalone or consolidated</td><td>Standalone</td></tr>
      <tr><td>Whether results are audited or unaudited for the quarter ended</td><td>Unaudited</td></tr>
    </table><table>
      <tr><td>Particulars</td><td>Year ended (dd-mm-yyyy)</td><td>Year to date figures for current period ended</td></tr>
      <tr><td>A</td><td>Date of start of reporting period</td><td>01-04-2025</td><td>01-04-2025</td></tr>
      <tr><td>B</td><td>Date of end of reporting period</td><td>31-03-2026</td><td>31-03-2026</td></tr>
      <tr><td>C</td><td>Whether results are audited or unaudited</td><td>Unaudited</td><td>Unaudited</td></tr>
      <tr><td>D</td><td>Nature of report standalone or consolidated</td><td>Standalone</td><td>Standalone</td></tr>
      <tr><td>1</td><td>Revenue from operations</td><td>(1,23,456.78)</td><td>-</td></tr>
    </table></html>'''.encode("utf-8")
    candidate = NSEFilingAdapter().discover(NSEListingEntry(
        company_isin="INE002A01018", company_name="RELIANCE INDUSTRIES LIMITED", source_url=DOCUMENT_URL,
        reporting_period_label="FY2026", period_start=date(2025, 4, 1), period_end=date(2026, 3, 31),
        filing_date=date(2026, 7, 17), audited_status="unaudited", accounting_basis="standalone",
        revision_identity="original",
    ))
    facts = parse_financial_document(body, candidate)
    annual, ytd = [fact for fact in facts if fact.normalized_metric_name == "revenue from operations"]
    assert annual.numeric_value == Decimal("-123456.78") and annual.unit == "INR_crores"
    assert annual.dimensions["period_type"] == "annual"
    assert ytd.value_raw == "-" and ytd.numeric_value is None
    assert ytd.dimensions["period_type"] == "year_to_date"


def test_reprocess_filing_from_immutable_source_preserves_original_attempt(db, tmp_path):
    body = REAL_NSE_DOC.read_bytes()
    store = LocalObjectStore(tmp_path / "objects")
    store.put_bytes(body)
    company_isin = "INE009A01021"
    job_id = "0d333fb9-794c-4b0f-9bcb-4c7a6a4b72c1"
    source_document_id = "test-nse-infosys-document"
    start, end, filed = date(2026, 4, 1), date(2026, 6, 30), date(2026, 7, 23)
    source_url = "https://nsearchives.nseindia.com/corporate/ixbrl/INTEGRATED_FILING_INDAS_INFOSYS_iXBRL_WEB.html"
    db.add(Company(isin=company_isin, legal_name="INFOSYS LIMITED"))
    db.add(CollectionJob(
        id=job_id, idempotency_key="a" * 64, company_isin=company_isin, source="nse", adapter_family="filing",
        operation="discover_download_parse_ixbrl", scope={}, requested_from_date=start, requested_to_date=end,
        attempts=1, status="failed", output_refs={}, error_code="DataValidationError",
        error_message="NSE iXBRL document contains no inline XBRL facts",
    ))
    db.flush()
    db.add(SourceDocument(
        id=source_document_id, collection_job_id=job_id, company_isin=company_isin, exchange="NSE", source="nse",
        source_document_id="INTEGRATED_FILING_INDAS_INFOSYS_iXBRL_WEB.html", source_url=source_url,
        document_type="integrated_filing_financial_ixbrl", reporting_period_label="Q1 FY2027", period_start=start,
        period_end=end, filing_date=filed, audited_status="audited", accounting_basis="consolidated",
        revision_identity="original", content_sha256=REAL_NSE_DOC_HASH, storage_key=REAL_NSE_DOC_HASH,
        content_type="text/html", parse_status="failed", metadata_json={"listing_metadata": {
            "company_name": "INFOSYS LIMITED", "reporting_period_label": "Q1 FY2027", "period_start": start.isoformat(),
            "period_end": end.isoformat(), "filing_date": filed.isoformat(), "audited_status": "audited",
            "accounting_basis": "consolidated", "revision_identity": "original",
        }},
    ))
    db.add(FetchEvent(
        job_id=job_id, source="nse", adapter_family="filing", operation="download_ixbrl", endpoint=source_url,
        requested_from_date=start, requested_to_date=end, attempt_no=1, outcome="success", http_status=200,
        response_sha256=REAL_NSE_DOC_HASH, response_object_hash=REAL_NSE_DOC_HASH, egress_profile_id="direct-default",
        classification_evidence={},
    ))
    db.commit()

    first = reprocess_nse_filing_source(db, store, source_document_id)
    second = reprocess_nse_filing_source(db, store, source_document_id)
    job = db.get(CollectionJob, job_id)
    document = db.get(SourceDocument, source_document_id)
    assert first.status == second.status == "completed"
    assert first.fact_count > 100
    assert job.attempts == 1 and job.status == "completed"
    assert job.result_json["reprocessing"]["original_status"] == "failed"
    assert job.result_json["reprocessing"]["original_error_code"] == "DataValidationError"
    assert job.result_json["reprocessing"]["legacy_ixbrl_parser_error"] == "NSE iXBRL document contains no inline XBRL facts"
    assert db.scalar(select(func.count()).select_from(FetchEvent).where(FetchEvent.job_id == job_id)) == 1
    assert db.scalar(select(func.count()).select_from(FinancialFact)) == first.fact_count
    assert document.parse_status == "parsed" and document.content_sha256 == REAL_NSE_DOC_HASH


def test_filing_challenge_is_recorded_without_storing_or_bypassing_it(db, tmp_path):
    calls = []
    adapter = adapter_for(
        lambda: httpx.Response(403, headers={"Content-Type": "text/html", "X-Reference-Id": "safe-id"},
                               content=b"captcha challenge"),
        calls,
    )
    result = collect_nse_filing(
        db, LocalObjectStore(tmp_path / "objects"), adapter.discover(listing_entry()), adapter,
    )

    assert result.status == "paused"
    event = db.scalar(select(FetchEvent).where(FetchEvent.job_id == result.job_id))
    assert event.outcome == "paused"
    assert event.error_class == "403-challenge"
    assert event.classification_evidence["classification"] == "403-challenge"
    assert event.classification_evidence["challenge_markers"] == ["captcha", "challenge"]
    assert event.classification_evidence["redacted_response_headers"] == {
        "content-type": "text/html", "content-length": "17", "x-reference-id": "safe-id",
    }
    assert db.scalar(select(func.count()).select_from(SourceDocument)) == 0
    assert len(calls) == 1
    assert collect_nse_filing(db, LocalObjectStore(tmp_path / "objects"), adapter.discover(listing_entry()), adapter).status == "paused"
    assert len(calls) == 1


def test_rate_limit_waits_for_retry_after_without_a_duplicate_fetch(db, tmp_path):
    calls = []
    adapter = adapter_for(
        lambda: httpx.Response(429, headers={"Retry-After": "3600"}, content=b"rate limited"), calls,
    )
    candidate = adapter.discover(listing_entry())
    store = LocalObjectStore(tmp_path / "objects")

    started = monotonic()
    first = collect_nse_filing(db, store, candidate, adapter)
    second = collect_nse_filing(db, store, candidate, adapter)
    elapsed = monotonic() - started

    event = db.scalar(select(FetchEvent).where(FetchEvent.job_id == first.job_id))
    assert first.status == "failed"
    assert second.status == "waiting"
    assert 3600 - elapsed - 1 <= second.retry_after_seconds <= 3600
    assert event.classification_evidence["retry_after"] == "3600"
    assert len(calls) == 1


def test_filing_discovery_rejects_unapproved_urls_and_incomplete_metadata():
    adapter = NSEFilingAdapter()
    with pytest.raises(DataValidationError, match="approved static iXBRL archive"):
        adapter.discover(listing_entry(url="https://example.org/corporate/ixbrl/REPORT_iXBRL_WEB.html"))
    with pytest.raises(DataValidationError, match="must state standalone or consolidated"):
        adapter.discover(NSEListingEntry(
            **{**listing_entry().__dict__, "accounting_basis": "unknown"},
        ))


def test_revised_filing_is_a_new_immutable_document_version(db, tmp_path):
    body = FIXTURE.read_bytes()
    calls = []
    adapter = adapter_for(lambda: httpx.Response(200, headers={"Content-Type": "text/html"}, content=body), calls)
    store = LocalObjectStore(tmp_path / "objects")

    original = collect_nse_filing(db, store, adapter.discover(listing_entry()), adapter)
    revised = collect_nse_filing(db, store, adapter.discover(listing_entry(revision="revised:1")), adapter)

    assert original.status == revised.status == "completed"
    assert original.source_document_id != revised.source_document_id
    assert db.scalar(select(func.count()).select_from(SourceDocument)) == 2
    assert db.scalar(select(func.count()).select_from(FinancialFact)) == 6
    assert len(calls) == 2


def test_identical_concurrent_filing_runs_fetch_once(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'concurrent.sqlite'}", connect_args={"timeout": 10})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    body = FIXTURE.read_bytes()
    entered = Event()
    release = Event()
    calls = []

    def handler(request):
        calls.append(request.url)
        entered.set()
        assert release.wait(5)
        return httpx.Response(200, headers={"Content-Type": "text/html"}, content=body)

    adapter = NSEFilingAdapter(client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    candidate = adapter.discover(listing_entry())
    store = LocalObjectStore(tmp_path / "objects")

    def run():
        with sessions() as session:
            return collect_nse_filing(session, store, candidate, adapter)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(run)
            assert entered.wait(5)
            second = pool.submit(run)
            assert second.result(timeout=5).status == "running"
            release.set()
            assert first.result(timeout=10).status == "completed"
    finally:
        release.set()
        engine.dispose()

    with sessions() as session:
        assert len(calls) == 1
        assert session.scalar(select(func.count()).select_from(CollectionJob)) == 1
        assert session.scalar(select(func.count()).select_from(FetchEvent)) == 1
        assert session.scalar(select(func.count()).select_from(SourceDocument)) == 1
        assert session.scalar(select(func.count()).select_from(FinancialFact)) == 3
