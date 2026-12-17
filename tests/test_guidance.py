from datetime import date, datetime, timezone
from decimal import Decimal

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app import models
from app.api import routes
from app.api.routes import router
from app.config import Settings
from app.db import Base, get_db
from app.models import (
    CollectionJob, Company, ManagementGuidanceResolution, NormalizedFinancialRecord,
    SourceDocument,
)
from app.schemas import GuidanceClaimCreateRequest
from app.services.canonical import digest_bytes
from app.services.guidance import (
    GuidanceInvalid, create_guidance_claim, list_guidance_claims, resolve_guidance_claim,
)
from app.storage.object_store import LocalObjectStore


ISIN = "INE009A01021"
QUOTE = "Management expects revenue growth of at least 10% in Q1 FY2025."
NOW = datetime(2024, 5, 1, tzinfo=timezone.utc)


def _setup(tmp_path, monkeypatch=None):
    engine = create_engine(f"sqlite:///{tmp_path / 'guidance.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    store = LocalObjectStore(tmp_path / "objects")
    evidence = store.put_bytes(f"<html><body><p>{QUOTE}</p><script>fake credential</script></body></html>".encode())
    with sessions() as db:
        db.add(Company(isin=ISIN, legal_name="Infosys Limited"))
        job = CollectionJob(
            id="00000000-0000-4000-8000-000000000001", idempotency_key=digest_bytes(b"00000000-0000-4000-8000-000000000001"),
            company_isin=ISIN, source="nse", adapter_family="filing", operation="parse_filing",
            scope={}, requested_from_date=date(2024, 3, 31), requested_to_date=date(2024, 3, 31),
            status="completed", attempts=1, output_refs={}, created_at=NOW, updated_at=NOW,
        )
        db.add(job)
        db.flush()
        document = SourceDocument(
            id="00000000-0000-4000-8000-000000000002", collection_job_id=job.id, company_isin=ISIN,
            exchange="NSE", source="nse", source_document_id="fixture-guidance.html",
            source_url="https://example.invalid/private?credential=never-return-this",
            document_type="financial_filing", reporting_period_label="Q4 FY2024",
            period_start=date(2024, 1, 1), period_end=date(2024, 3, 31),
            filing_date=date(2024, 5, 1), audited_status="unaudited", accounting_basis="consolidated",
            revision_identity="original", content_sha256=evidence.sha256, storage_key=evidence.sha256,
            content_type="text/html", parse_status="parsed", parsed_object_hash=evidence.sha256,
            metadata_json={}, ingested_at=NOW,
        )
        db.add(document)
        db.commit()
    if monkeypatch:
        monkeypatch.setattr(routes, "get_settings", lambda: Settings(
            database_url="sqlite+pysqlite:///:memory:", data_objects_dir=tmp_path / "objects",
        ))
    return engine, sessions, store, evidence.sha256


def _payload(*, target_end=date(2027, 3, 31), target_start=date(2027, 1, 1), quote=QUOTE):
    return GuidanceClaimCreateRequest(
        source_document_id="00000000-0000-4000-8000-000000000002", source_quote=quote,
        source_location="Page 12, paragraph 3", metric_concept="revenue_growth_pct",
        comparison_operator="minimum", target_value=Decimal("10"), accounting_basis="consolidated",
        baseline_period_start=target_start.replace(year=target_start.year - 1),
        baseline_period_end=target_end.replace(year=target_end.year - 1),
        target_period_start=target_start, target_period_end=target_end,
        target_period_type="quarterly", guidance_change="new",
    )


def test_guidance_claim_requires_exact_hash_verified_source_and_never_returns_source_url(tmp_path):
    engine, sessions, store, source_hash = _setup(tmp_path)
    with sessions() as db:
        with pytest.raises(GuidanceInvalid, match="not found"):
            create_guidance_claim(db, company_isin=ISIN,
                                  payload=_payload(quote="Management expects earnings to improve."),
                                  object_store=store)
        claim = create_guidance_claim(db, company_isin=ISIN, payload=_payload(), object_store=store)
        db.commit()
        assert claim["source_evidence_sha256"] == source_hash
        assert claim["status"] == "open"
        assert "source_url" not in claim
        assert list_guidance_claims(db, company_isin=ISIN)["reliability_indicator"]["value"] is None
    engine.dispose()


def test_guidance_resolution_uses_verified_comparable_filing_actuals_idempotently(tmp_path):
    engine, sessions, store, source_hash = _setup(tmp_path)
    with sessions() as db:
        claim = create_guidance_claim(
            db, company_isin=ISIN,
            payload=_payload(target_start=date(2024, 4, 1), target_end=date(2024, 6, 30)),
            object_store=store,
        )
        for label, start, end, value in (
            ("baseline", date(2023, 4, 1), date(2023, 6, 30), "100"),
            ("target", date(2024, 4, 1), date(2024, 6, 30), "120"),
        ):
            db.add(NormalizedFinancialRecord(
                id=digest_bytes(label.encode()), source_identity_hash=digest_bytes(label.encode()),
                company_isin=ISIN, source="nse", financial_concept="revenue_from_operations",
                original_concept="Revenue from operations", original_value_raw=value,
                original_numeric_value=Decimal(value), original_unit="INR crore",
                scale_to_canonical=Decimal("10000000"), canonical_value=Decimal(value) * 10000000,
                canonical_unit="INR", currency="INR", accounting_basis="consolidated",
                period_start=start, period_end=end, period_type="quarterly",
                source_document_id="00000000-0000-4000-8000-000000000002", source_fact_id=None, source_job_id=None,
                source_evidence_hash=source_hash, source_available_at=NOW, source_publication_date=date(2024, 5, 1),
                revision_identity="original", source_dimensions={"html_table": "1"},
                validation_state="normalized", validation_issues=[], source_ref="fixture:table-1",
                normalization_policy_version="financial_normalization_v2",
            ))
        db.flush()
        first = resolve_guidance_claim(db, claim_id=claim["claim_id"], object_store=store)
        second = resolve_guidance_claim(db, claim_id=claim["claim_id"], object_store=store)
        db.commit()
        assert first["status"] == "met"
        assert Decimal(first["actual_value"]) == Decimal("20")
        assert second["status"] == "met"
        assert db.scalar(select(func.count()).select_from(ManagementGuidanceResolution)) == 1
    engine.dispose()


@pytest.mark.asyncio
async def test_guidance_api_is_loopback_only_and_claim_write_is_evidence_checked(tmp_path, monkeypatch):
    engine, sessions, _, _ = _setup(tmp_path, monkeypatch)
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
        created = await client.post(f"/api/v1/companies/{ISIN}/guidance-claims", json=_payload().model_dump(mode="json"))
        assert created.status_code == 200
        assert "source_url" not in created.json()
        resolved = await client.post(
            f"/api/v1/companies/{ISIN}/guidance-claims/{created.json()['claim_id']}/resolve",
        )
        assert resolved.status_code == 200
        assert resolved.json()["status"] == "open"
        invalid = _payload(quote="Invented management statement.")
        rejected = await client.post(f"/api/v1/companies/{ISIN}/guidance-claims", json=invalid.model_dump(mode="json"))
        assert rejected.status_code == 422
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("192.0.2.9", 1234)),
        base_url="http://test",
    ) as client:
        denied = await client.get(f"/api/v1/companies/{ISIN}/guidance-claims")
        assert denied.status_code == 403
    engine.dispose()

