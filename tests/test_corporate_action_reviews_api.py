import base64
import json
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import sessionmaker

from app.db import Base, get_db
from app.main import app
from app.models import Company, CorporateAction, CorporateActionReview
from app.services.corporate_actions import effective_action_verification_state
from app.services.readiness import _action_readiness
from app.services.corporate_action_reviews import MAX_EVIDENCE_BYTES
from app.storage.object_store import LocalObjectStore


ISIN = "INE009A01021"
SOURCE = b"%PDF-1.7\nAuthorized issuer corporate-action notice\n"


def headers(metadata, content_type):
    encoded = base64.b64encode(json.dumps(metadata).encode()).decode()
    return {"content-type": content_type, "x-review-metadata": encoded}


@pytest.mark.asyncio
async def test_local_corporate_action_review_is_audited_idempotent_and_evidence_backed(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'action-review.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions() as db:
        db.add(Company(isin=ISIN, legal_name="Infosys Limited"))
        action = CorporateAction(
            company_isin=ISIN, source="upstox", event_fingerprint="a" * 64,
            raw_event_type="Bonus", event_type="bonus", ratio_raw="1:1",
            normalized_share_multiplier=Decimal("2"), ratio_convention="provider ratio",
            ex_date=date(2026, 10, 1), verification_state="verified",
            raw_event={"name": "Bonus"}, evidence_object_hash="b" * 64,
        )
        db.add(action)
        db.commit()
        action_id = action.id
        assert effective_action_verification_state(action) == "needs_review"

    def override_db():
        with sessions() as db:
            yield db

    previous_db = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_db
    monkeypatch.setattr("app.api.routes.get_settings", lambda: SimpleNamespace(data_objects_dir=tmp_path / "objects"))
    metadata = {
        "decision": "verify", "confirmed": True, "source_kind": "issuer",
        "source_title": "Corporate action notice", "source_reference": "https://www.infosys.com/investors/notice.pdf",
        "published_date": "2026-09-01", "share_multiplier": "2",
        "ratio_convention": "1 bonus share for each 1 existing share; multiplier 2",
        "reason": "Issuer notice matches the stored event and ex-date.",
    }
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            first = await client.post(
                f"/api/v1/corporate-actions/{action_id}/reviews",
                content=SOURCE, headers=headers(metadata, "application/pdf"),
            )
            assert first.status_code == 200, first.text
            payload = first.json()
            assert payload["actor_id"] == "local-user"
            assert payload["evidence_sha256"] == sha256(SOURCE).hexdigest()
            assert payload["source_reference"] == metadata["source_reference"]
            assert "Authorized issuer" not in first.text

            repeat = await client.post(
                f"/api/v1/corporate-actions/{action_id}/reviews",
                content=SOURCE, headers=headers(metadata, "application/pdf"),
            )
            assert repeat.status_code == 200 and repeat.json()["id"] == payload["id"]
            with sessions() as db:
                stored_action = db.get(CorporateAction, action_id)
                assert stored_action.verification_state == "verified"
                assert stored_action.independent_evidence_object_hash == payload["evidence_sha256"]
                assert effective_action_verification_state(stored_action) == "verified"
                assert db.scalar(select(func.count()).select_from(CorporateActionReview)) == 1

            history = await client.get(f"/api/v1/corporate-actions/{action_id}/reviews")
            assert history.status_code == 200 and len(history.json()["items"]) == 1
            recent = await client.get("/api/v1/corporate-action-reviews?limit=10")
            assert recent.status_code == 200
            assert recent.json()["items"][0]["company_name"] == "Infosys Limited"
            with sessions() as db:
                coverage = _action_readiness(db, ISIN, {}, "c" * 64, datetime(2026, 11, 26, tzinfo=timezone.utc))
                assert coverage["state"] != "ready"
            assert LocalObjectStore(tmp_path / "objects").read_bytes(payload["evidence_sha256"]) == SOURCE

            rejected = await client.post(
                f"/api/v1/corporate-actions/{action_id}/reviews",
                content=b"Source copy for second review",
                headers=headers({**metadata, "decision": "defer", "reason": "Date needs confirmation."}, "text/plain"),
            )
            assert rejected.status_code == 200
            with sessions() as db:
                stored_action = db.get(CorporateAction, action_id)
                assert stored_action.verification_state == "needs_review"
                assert stored_action.independent_evidence_object_hash is None
                assert db.scalar(select(func.count()).select_from(CorporateActionReview)) == 2

            bad_url = await client.post(
                f"/api/v1/corporate-actions/{action_id}/reviews",
                content=SOURCE,
                headers=headers({**metadata, "source_reference": "https://issuer.example/notice?access_token=hidden"}, "application/pdf"),
            )
            assert bad_url.status_code == 422
            assert "hidden" not in bad_url.text

            unconfirmed = await client.post(
                f"/api/v1/corporate-actions/{action_id}/reviews",
                content=SOURCE, headers=headers({**metadata, "confirmed": False}, "application/pdf"),
            )
            assert unconfirmed.status_code == 422

            oversized = await client.post(
                f"/api/v1/corporate-actions/{action_id}/reviews", content=b"x" * (MAX_EVIDENCE_BYTES + 1),
                headers=headers(metadata, "application/pdf"),
            )
            assert oversized.status_code == 413
            wrong_format = await client.post(
                f"/api/v1/corporate-actions/{action_id}/reviews", content=b"not a PDF",
                headers=headers(metadata, "application/pdf"),
            )
            assert wrong_format.status_code == 415

        remote_transport = httpx.ASGITransport(app=app, client=("192.0.2.15", 12345))
        async with httpx.AsyncClient(transport=remote_transport, base_url="http://test") as remote:
            assert (await remote.get("/api/v1/corporate-action-reviews")).status_code == 403
    finally:
        if previous_db is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous_db
        engine.dispose()
