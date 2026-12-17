from datetime import date
from app.models import Company, Instrument, CollectionJob
from app.services import filing_discovery as service
from app.services.scheduler import run_next_collection_job
from app.storage.object_store import LocalObjectStore


def test_invalid_pdf_evidence_schedules_deduplicated_authorized_sources(db, tmp_path, monkeypatch):
    isin = "INE017A01032"
    db.add(Company(isin=isin, legal_name="Issuer"))
    db.add(Instrument(instrument_key="NSE_EQ|"+isin, company_isin=isin, name="Issuer", exchange="NSE",
        segment="NSE_EQ", instrument_type="EQ", trading_symbol="ISSUER", instrument_master_object_hash="a"*64))
    db.flush()
    monkeypatch.setattr(service, "EXCHANGE_INDEXES", {"bse": (service.BSE_REGISTRY,)})
    queued = service._queue(db, isin, "issuer", service.EXTRACT, date(2026,12,3), {"url":"https://untrusted.test/a.pdf"}, ["invalid"])
    db.commit()
    result = run_next_collection_job(db, LocalObjectStore(tmp_path))
    assert result.status == "failed"
    failed = db.get(CollectionJob, queued["job_id"])
    fallback, = failed.result_json["authorized_source_fallback_jobs"]
    job = db.get(CollectionJob, fallback["job_id"])
    assert job.source == "bse" and job.operation == service.DISCOVER and job.status == "queued"
    assert job.scope["url"] == service.BSE_REGISTRY
