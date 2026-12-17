from datetime import date, datetime, timezone
import os
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db import Base, get_db
from app.main import app
from app.models import (
    ApprovalBatch, ApprovalDecision, ApprovalDecisionDetection, Company, TechnicalPatternResult,
)


def _detection(identity, isin, pattern, state, as_of=date(2026, 11, 23)):
    return TechnicalPatternResult(
        identity_sha256=f"{identity:064x}", company_isin=isin, pattern=pattern, variant=None,
        timeframe="1D", as_of=as_of, state=state,
        rulebook_version="1.0-research", rulebook_sha256="a" * 64,
        input_series_sha256="b" * 64, pivot_known_at=None,
        detected_at=datetime(2026, 11, 23, 14, tzinfo=timezone.utc), evidence={},
        production_qualification_enabled=False,
    )


@pytest.mark.asyncio
async def test_approval_snapshot_confirmation_idempotency_and_local_boundary(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'approvals.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions() as db:
        db.add_all([
            Company(isin="INE009A01021", legal_name="Infosys Limited"),
            Company(isin="INE040A01034", legal_name="HDFC Bank Limited"),
        ])
        db.add_all([
            _detection(1, "INE009A01021", "VCP", "FORMING"),
            _detection(2, "INE009A01021", "BULL_FLAG", "BREAKOUT_ATTEMPT"),
            _detection(3, "INE040A01034", "VCP", "DATA_BLOCKED"),
        ])
        db.commit()

    def override_get_db():
        with sessions() as db:
            yield db

    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    try:
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 1234))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            queue = await client.get("/api/v1/approval-queue?as_of=2026-11-23")
            assert queue.status_code == 200
            assert queue.json()["total_companies"] == 1
            assert len(queue.json()["items"][0]["detection_ids"]) == 2
            assert queue.json()["excluded"][0]["reason"] == "data_blocked"

            body = {"idempotency_key": "9bd0b2a3-a6bf-43ee-8f9c-50a9c1f64986", "as_of": "2026-11-23"}
            snapshot = await client.post("/api/v1/approval-batches/snapshot", json=body)
            assert snapshot.status_code == 200
            assert snapshot.json()["snapshot"]["company_count"] == 1
            retry = await client.post("/api/v1/approval-batches/snapshot", json=body)
            assert retry.json()["batch_id"] == snapshot.json()["batch_id"]
            conflict = await client.post("/api/v1/approval-batches/snapshot", json={
                **body, "as_of": "2026-11-22",
            })
            assert conflict.status_code == 409
            with sessions() as db:
                db.add(_detection(4, "INE040A01034", "VCP", "FORMING"))
                db.commit()

            path = f"/api/v1/approval-batches/{snapshot.json()['batch_id']}/commit"
            assert (await client.post(path, json={
                "decision": "approved", "confirmed": True, "expected_company_count": 0,
            })).status_code == 409
            assert (await client.post(path, json={
                "decision": "approved", "expected_company_count": 1,
            })).status_code == 422
            payload = {"decision": "approved", "confirmed": True, "expected_company_count": 1}
            committed = await client.post(path, json=payload)
            assert committed.status_code == 200
            assert committed.json()["result"]["decisions_saved_count"] == 1
            assert committed.json()["result"]["excluded_after_snapshot"][0]["reason"] == "discovered_after_snapshot"
            repeated = await client.post(path, json=payload)
            assert repeated.json()["result"] == committed.json()["result"]
            assert (await client.post(path, json={**payload, "decision": "rejected"})).status_code == 409

            history = await client.get("/api/v1/approval-batches")
            assert history.status_code == 200
            assert len(history.json()[0]["decisions"]) == 1
            assert history.json()[0]["decisions"][0]["actor_id"] == "local-user"
            pending_after_snapshot = (await client.get("/api/v1/approval-queue?as_of=2026-11-23")).json()
            assert [item["company_isin"] for item in pending_after_snapshot["items"]] == ["INE040A01034"]
            with sessions() as db:
                assert len(db.scalars(select(ApprovalBatch)).all()) == 1
                assert len(db.scalars(select(ApprovalDecision)).all()) == 1
                assert len(db.scalars(select(ApprovalDecisionDetection)).all()) == 2

        remote = httpx.ASGITransport(app=app, client=("192.0.2.20", 1234))
        async with httpx.AsyncClient(transport=remote, base_url="http://test") as client:
            assert (await client.get("/api/v1/approval-queue")).status_code == 403
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous
        engine.dispose()


@pytest.mark.asyncio
async def test_selected_approval_keeps_other_candidates_pending_and_records_reason(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'selected_approvals.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions() as db:
        db.add_all([
            Company(isin="INE009A01021", legal_name="Infosys Limited"),
            Company(isin="INE040A01034", legal_name="HDFC Bank Limited"),
        ])
        db.add_all([
            _detection(11, "INE009A01021", "VCP", "FORMING"),
            _detection(12, "INE040A01034", "VCP", "NEAR_PIVOT"),
        ])
        db.commit()

    def override_get_db():
        with sessions() as db:
            yield db

    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    try:
        transport = httpx.ASGITransport(app=app, client=("::1", 1234))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            snapshot = await client.post("/api/v1/approval-batches/snapshot", json={
                "idempotency_key": "8e914af9-2627-43c3-8910-b9a0e8ed32d5",
                "as_of": "2026-11-23", "selected_company_isins": ["INE009A01021"],
            })
            assert snapshot.status_code == 200
            assert snapshot.json()["snapshot"]["company_count"] == 1
            assert any(item["reason"] == "not_selected" for item in snapshot.json()["snapshot"]["excluded"])
            result = await client.post(f"/api/v1/approval-batches/{snapshot.json()['batch_id']}/commit", json={
                "decision": "rejected", "confirmed": True, "expected_company_count": 1,
                "reason": "Pattern evidence did not hold up on review.",
            })
            assert result.status_code == 200
            queue = await client.get("/api/v1/approval-queue?as_of=2026-11-23")
            assert [item["company_isin"] for item in queue.json()["items"]] == ["INE040A01034"]
            history = await client.get("/api/v1/approval-batches")
            assert history.json()[0]["decisions"][0]["reason"].startswith("Pattern evidence")
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous
        engine.dispose()


@pytest.mark.asyncio
async def test_later_failed_pattern_state_excludes_older_pending_candidate(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'failed_approval.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions() as db:
        db.add(Company(isin="INE009A01021", legal_name="Infosys Limited"))
        db.add_all([
            _detection(21, "INE009A01021", "VCP", "BREAKOUT_VOLUME_CONFIRMED", date(2026, 11, 22)),
            _detection(22, "INE009A01021", "VCP", "FAILED", date(2026, 11, 23)),
        ])
        db.commit()

    def override_get_db():
        with sessions() as db:
            yield db

    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    try:
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 1234))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            queue = await client.get("/api/v1/approval-queue?as_of=2026-11-22")
            assert queue.status_code == 200
            assert queue.json()["total_companies"] == 0
            assert queue.json()["excluded"][0]["reason"] == "superseded_by_failure"
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous
        engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
@pytest.mark.asyncio
async def test_postgresql_selected_rejection_persists_reason_and_preserves_unselected_candidate():
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"approval_reason_test_{uuid4().hex}"
    previous = app.dependency_overrides.get(get_db)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        alpha_isin, beta_isin = "INE009A01021", "INE040A01034"
        with sessions() as db:
            db.add_all([
                Company(isin=alpha_isin, legal_name="Fixture Alpha"),
                Company(isin=beta_isin, legal_name="Fixture Beta"),
                _detection(31, alpha_isin, "VCP", "FORMING"),
                _detection(32, beta_isin, "BULL_FLAG", "NEAR_PIVOT"),
            ])
            db.commit()

        def override_get_db():
            with sessions() as db:
                yield db

        app.dependency_overrides[get_db] = override_get_db
        reason = "Pattern evidence did not hold up on chart review."
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
            base_url="http://test",
        ) as client:
            snapshot_response = await client.post("/api/v1/approval-batches/snapshot", json={
                "idempotency_key": str(uuid4()), "as_of": "2026-11-23",
                "selected_company_isins": [alpha_isin],
            })
            assert snapshot_response.status_code == 200
            snapshot = snapshot_response.json()
            assert snapshot["snapshot"]["company_count"] == 1
            assert [row["company_isin"] for row in snapshot["snapshot"]["included"]] == [alpha_isin]
            assert any(row["company_isin"] == beta_isin and row["reason"] == "not_selected"
                       for row in snapshot["snapshot"]["excluded"])

            path = f"/api/v1/approval-batches/{snapshot['batch_id']}/commit"
            payload = {"decision": "rejected", "confirmed": True,
                       "expected_company_count": 1, "reason": reason}
            committed = await client.post(path, json=payload)
            repeated = await client.post(path, json=payload)
            queue = await client.get("/api/v1/approval-queue?as_of=2026-11-23")
            history = await client.get("/api/v1/approval-batches")

        assert committed.status_code == repeated.status_code == queue.status_code == history.status_code == 200
        assert repeated.json()["result"] == committed.json()["result"]
        assert [row["company_isin"] for row in queue.json()["items"]] == [beta_isin]
        assert history.json()[0]["decisions"][0]["reason"] == reason
        with sessions() as db:
            assert len(db.scalars(select(ApprovalBatch)).all()) == 1
            decisions = db.scalars(select(ApprovalDecision)).all()
            assert len(decisions) == 1
            assert decisions[0].company_isin == alpha_isin
            assert decisions[0].reason == reason
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()
