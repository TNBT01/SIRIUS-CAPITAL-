from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.api.routes as routes
import app.services.scheduler as scheduler
from app.db import Base, get_db
from app.adapters.nse_filings import NSEFilingAdapter
from app.main import app
from app.storage.object_store import LocalObjectStore


FIXTURE = Path(__file__).parent / "fixtures" / "nse_ril_ixbrl_sample.html"
DOCUMENT_URL = "https://nsearchives.nseindia.com/corporate/ixbrl/INTEGRATED_FILING_INDAS_TEST_iXBRL_WEB.html"


@pytest.mark.asyncio
async def test_nse_filing_api_collects_tracks_job_and_rejects_unapproved_url(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'filing_api.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)

    def override_get_db():
        with sessions() as db:
            yield db

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    body = FIXTURE.read_bytes()
    calls = []

    def handler(request):
        calls.append(request.url)
        return httpx.Response(200, headers={"Content-Type": "text/html"}, content=body)

    adapter = NSEFilingAdapter(client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(routes, "create_adapter", lambda family, source: adapter)
    monkeypatch.setattr(scheduler, "create_adapter", lambda family, source: adapter)
    monkeypatch.setattr(routes, "get_settings", lambda: SimpleNamespace(data_objects_dir=tmp_path / "objects"))

    payload = {
        "company_isin": "INE002A01018",
        "company_name": "RELIANCE INDUSTRIES LIMITED",
        "source_url": DOCUMENT_URL,
        "reporting_period_label": "Q1 FY27",
        "period_start": "2026-04-01",
        "period_end": "2026-06-30",
        "filing_date": "2026-07-17",
        "audited_status": "unaudited",
        "accounting_basis": "standalone",
        "revision_identity": "original",
    }
    assert {route.path for route in routes.router.routes} >= {
        "/api/v1/filings/nse/collect",
        "/api/v1/companies/{isin}/documents",
        "/api/v1/documents/{document_id}/facts",
    }
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            response = await client.post("/api/v1/filings/nse/collect", json=payload)
            assert response.status_code == 200
            result = response.json()
            assert result["status"] == "queued"
            assert len(calls) == 0

            status = await client.get(f"/api/v1/jobs/{result['job_id']}")
            assert status.status_code == 200
            assert status.json()["status"] == "queued"
            assert status.json()["adapter_family"] == "filing"

            duplicate = await client.post("/api/v1/filings/nse/collect", json=payload)
            assert duplicate.status_code == 200
            assert duplicate.json()["job_id"] == result["job_id"]
            assert duplicate.json()["status"] == "queued"
            assert len(calls) == 0

            with sessions() as db:
                processed = scheduler.run_next_collection_job(db, LocalObjectStore(tmp_path / "objects"))
            assert processed.status == "completed"
            assert processed.fact_count == 3
            assert len(calls) == 1

            status = await client.get(f"/api/v1/jobs/{result['job_id']}")
            assert status.status_code == 200
            assert status.json()["status"] == "completed"
            assert status.json()["attempts"] == 1
            assert status.json()["result"]["source_document_id"] == processed.source_document_id

            documents = await client.get("/api/v1/companies/INE002A01018/documents")
            assert documents.status_code == 200
            assert len(documents.json()) == 1
            document = documents.json()[0]
            assert document["content_sha256"] == processed.content_sha256
            assert document["parse_status"] == "parsed"

            facts = await client.get(f"/api/v1/documents/{processed.source_document_id}/facts")
            assert facts.status_code == 200
            revenue = next(fact for fact in facts.json() if fact["xbrl_qname"] == "in-gaap:RevenueFromOperations")
            assert revenue["numeric_value"] == "166013.000000000000"
            assert revenue["source_document_sha256"] == processed.content_sha256
            assert revenue["source_document_ingested_at"]
            assert revenue["source_document_parse_status"] == "parsed"
            assert revenue["period_end"] == "2026-06-30"

            assert (await client.get("/api/v1/documents/missing/facts")).status_code == 404

            rejected = await client.post(
                "/api/v1/filings/nse/collect",
                json={**payload, "source_url": "https://example.org/report.html"},
            )
            assert rejected.status_code == 422
            assert len(calls) == 1
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous_override
        engine.dispose()
