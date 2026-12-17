from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import models
from app.adapters.filing_indexes import directory_entries, feed_entries, permitted_url
from app.db import Base
from app.services.filing_discovery import enqueue_discovery
from app.services.scheduler import run_next_collection_job
from app.storage.object_store import LocalObjectStore

ISIN = "INE017A01032"
DAY = date(2026, 12, 1)
DIRECTORY = b'<a href="/results.pdf">Q1FY27 Results</a><a href="//other.test/r.pdf">Q2FY27 Results</a>'


def test_issuer_quarter_context_and_attachment_identity():
    angel = b'<tr><td>FY2027 - Q2</td><td><a href="https://w3assets.angelone.in/wp-content/uploads/pdf/a.pdf"></a></td><td><a href="https://w3assets.angelone.in/wp-content/uploads/pdf/b.pdf"></a></td></tr>'
    entry, = directory_entries(angel, "INE732I01021", DAY)
    assert entry["period_end"] == "2026-09-30" and entry["url"].endswith("/a.pdf")
    assert not directory_entries(angel, ISIN, DAY)
    stylam = b'<a href="/assets/front/pdf/25-26/q.pdf">Q4 January - March</a>'
    assert directory_entries(stylam, "INE239C01020", DAY)[0]["period_end"] == "2026-03-31"


def test_directory_resolves_period_and_rejects_untrusted_attachments():
    assert directory_entries(DIRECTORY, ISIN, DAY) == [{
        "url": "https://greatship.com/results.pdf", "kind": "quarterly",
        "period_end": "2026-06-30", "label": "Q1FY27 Results",
    }]
    assert not permitted_url("issuer", ISIN, "https://greatship.com@other.test/a.pdf")
    assert not permitted_url("bse", ISIN, "https://www.bseindia.com:8443/xml-data/corpfiling/a.pdf")


def test_exchange_feed_requires_matching_identity_and_publication_date():
    body = b"""<rss><channel><item><title>Example Ltd (123456)</title>
    <scripcode>123456</scripcode><link>https://www.bseindia.com/xml-data/corpfiling/r.pdf</link>
    <description>Financial Results</description><pubDate>01-Dec-2026 11:00:00</pubDate>
    </item></channel></rss>"""
    assert feed_entries(body, "bse", ISIN, "EXAMPLE", "123456", DAY)[0]["published"] == "2026-12-01"
    assert not feed_entries(body, "bse", ISIN, "EXAMPLE", "999999", DAY)
    assert not feed_entries(body, "bse", ISIN, "EXAMPLE", "123456", date(2026, 11, 30))


def test_bse_ownership_feed_uses_submission_and_not_a_future_revision():
    from app.adapters.filing_indexes import EXCHANGE_INDEXES
    body = b"""<rss><channel><item><title>Issuer (500620)</title>
    <link>/XBRLFILES/SHPXBRLDataXML/report.html</link>
    <description>AS ON DATE: 30-09-2026 | SUBMISSION_DT: 10-10-2026 | REVISED FILING DATE: -</description>
    </item></channel></rss>"""
    entry, = feed_entries(body, "bse", ISIN, "GESHIP", "500620", DAY, EXCHANGE_INDEXES["bse"][2])
    assert (entry["published"], entry["period_end"], entry["kind"]) == ("2026-10-10", "2026-09-30", "shareholding")
    assert not feed_entries(body, "bse", ISIN, "GESHIP", "500620", date(2026,10,1), EXCHANGE_INDEXES["bse"][2])


def test_resumed_document_validates_range_and_etag(monkeypatch):
    from app.services.filing_discovery import _fetch
    from app.core.errors import DataValidationError
    import httpx
    from contextlib import contextmanager
    etag = '"one"'
    @contextmanager
    def stream(method, url, **kwargs):
        assert kwargs["headers"]["Range"] == "bytes=4-"
        yield httpx.Response(206, headers={"ETag": etag, "Content-Range": "bytes 4-6/7",
                             "Content-Type": "application/pdf"}, content=b"end", request=httpx.Request(method, url))
    monkeypatch.setattr(httpx, "stream", stream)
    assert _fetch("https://greatship.com/x.pdf", 7, index=False, prefix=b"%PDF", etag=etag)[0] == b"%PDFend"
    with pytest.raises(DataValidationError, match="validator"):
        _fetch("https://greatship.com/x.pdf", 7, index=False, prefix=b"%PDF", etag='"two"')


def test_exchange_ownership_facts_persist_from_hashed_disclosure(db, tmp_path):
    from app.adapters.filing_indexes import EXCHANGE_INDEXES
    from app.services.filing_discovery import _queue, EXTRACT
    url = EXCHANGE_INDEXES["bse"][2]
    body = b"""<rss><channel><item><title>Issuer (500620)</title><link>/XBRLFILES/SHPXBRLDataXML/a.html</link>
      <description>AS ON DATE: 30-09-2026 | SUBMISSION_DT: 10-10-2026 | PR_AND_PRGRP: 0 | PUBLIC_VAL: 100 | EMPTR:</description>
    </item></channel></rss>"""
    store = LocalObjectStore(tmp_path)
    digest = store.put_bytes(body).sha256
    entry, = feed_entries(body, "bse", ISIN, "GESHIP", "500620", DAY, url)
    db.add(models.Company(isin=ISIN, legal_name="Issuer"))
    db.add(models.Instrument(instrument_key="NSE_EQ|" + ISIN, company_isin=ISIN, name="Issuer", exchange="NSE",
                             segment="NSE_EQ", instrument_type="EQ", trading_symbol="GESHIP", instrument_master_object_hash="0"*64))
    db.flush()
    _queue(db, ISIN, "bse", EXTRACT, DAY, dict(entry,index_hash=digest,index_url=url), entry)
    db.commit()
    assert run_next_collection_job(db, store).status == "completed"
    assert {r.original_concept:r.canonical_value for r in db.query(models.NormalizedFinancialRecord)} == {
        "promoter and promoter group":0, "public":100,
    }
    document = db.query(models.SourceDocument).one()
    assert document.source_url == url and document.content_sha256 == digest


def test_discovered_file_runs_through_worker_and_reuses_hash(tmp_path, monkeypatch):
    import pymupdf
    from app.services import filing_discovery

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    store = LocalObjectStore(tmp_path)
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((20, 30), "August 03, 2026 BSE Limited")
        page.insert_text((20, 50), "The Great Eastern Shipping Company Limited")
        page.insert_text((20, 70), "Unaudited financial results for the quarter ended June 30, 2026")
        page.insert_text((20, 90), "Consolidated financial results (INR in crores)")
        for x in [20, 250, 450]:
            page.draw_line((x, 105), (x, 165))
        for y in [105, 135, 165]:
            page.draw_line((20, y), (450, y))
        page.insert_text((30, 123), "Particulars")
        page.insert_text((260, 123), "Quarter ended June 30, 2026")
        page.insert_text((30, 153), "Revenue from operations")
        page.insert_text((260, 153), "7.25")
        content = pdf.tobytes()

    calls = []
    def fetch(url, limit, *, index, **kwargs):
        calls.append(url)
        return (DIRECTORY, "text/html") if index else (content, "application/pdf")
    monkeypatch.setattr(filing_discovery, "_fetch", fetch)
    with Session(engine) as db:
        db.add(models.Company(isin=ISIN, legal_name="GESHIP"))
        db.add(models.Instrument(instrument_key="NSE_EQ|" + ISIN, company_isin=ISIN, name="GESHIP",
                                 exchange="NSE", segment="NSE_EQ", instrument_type="EQ",
                                 trading_symbol="GESHIP", instrument_master_object_hash="0"*64))
        db.commit()
        monkeypatch.setattr(filing_discovery, "EXCHANGE_INDEXES", {})
        ids = enqueue_discovery(db, ISIN, DAY)
        db.commit()
        assert run_next_collection_job(db, store).status == "completed"
        assert run_next_collection_job(db, store).status == "completed"
        assert enqueue_discovery(db, ISIN, DAY)[0]["job_id"] == ids[0]["job_id"]
        assert run_next_collection_job(db, store) is None
        fact = db.query(models.NormalizedFinancialRecord).one()
        assert fact.canonical_value == 72500000 and fact.source == "issuer"
        doc = db.get(models.SourceDocument, fact.source_document_id)
        assert store.read_bytes(doc.content_sha256) == content
        assert doc.filing_date == date(2026, 8, 3) and doc.accounting_basis == "consolidated"
        assert len(calls) == 2



@pytest.mark.parametrize("declared,body,error", [("12", b"short", "Incomplete"), ("bad", b"x", "Content-Length"), ("99", b"x", "Content-Length")])
def test_document_transfer_rejects_incomplete_or_invalid_length(monkeypatch, declared, body, error):
    from contextlib import contextmanager
    import httpx
    from app.services.filing_discovery import _fetch
    from app.core.errors import DataValidationError

    @contextmanager
    def stream(method, url, **kwargs):
        yield httpx.Response(200, headers={"Content-Type": "application/pdf", "Content-Length": declared,
            "ETag": '\"retained\"'}, content=body, request=httpx.Request(method, url))

    monkeypatch.setattr(httpx, "stream", stream)
    saved = []
    with pytest.raises((httpx.ReadError, DataValidationError), match=error):
        _fetch("https://greatship.com/report.pdf", 20, index=False,
               checkpoint=lambda body, etag: saved.append((body, etag)))
    assert saved == ([(body, '\"retained\"')] if error == "Incomplete" else [])


@pytest.mark.parametrize("reason", [
    "Publication date or reporting period is unavailable or inconsistent",
    "No issuer-matched financial PDF table with explicit basis, units and filing period",
])
def test_parser_upgrade_requeues_cached_older_revisions_once(db, monkeypatch, reason):
    from sqlalchemy import select, func
    from app.services import filing_discovery as service
    monkeypatch.setattr(service, "EXCHANGE_INDEXES", {})
    monkeypatch.setattr(service, "ISSUER_DIRECTORIES", {})
    db.add(models.Company(isin=ISIN, legal_name="Issuer"))
    db.flush()
    for revision in (None, "dated_exchange_letter_v2"):
        scope = {"url": "https://greatship.com/result.pdf", "index_hash": "b"*64}
        if revision:
            scope["parser_revision"] = revision
        queued = service._queue(db, ISIN, "issuer", service.EXTRACT, DAY - timedelta(days=1), scope, [revision])
        prior = db.get(models.CollectionJob, queued["job_id"])
        prior.status = "failed"
        prior.error_code = "DataValidationError"
        prior.error_message = reason
        prior.output_refs = {"document_hash": "a"*64, "content_type": "application/pdf"}
    db.commit()
    first = service.enqueue_discovery(db, ISIN, DAY)
    db.commit()
    second = service.enqueue_discovery(db, ISIN, DAY)
    assert len(first) == len(second) == 1
    assert len({j["job_id"] for j in first + second}) == 1
    assert db.scalar(select(func.count()).select_from(models.CollectionJob)) == 3
    replay = db.get(models.CollectionJob, first[0]["job_id"])
    assert replay.scope["parser_revision"] == service.PARSER_REVISION
    assert replay.scope["cached_job_id"] and replay.status == "queued"
