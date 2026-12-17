from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api.routes import router
from app.core.job_policy import MAX_JOB_ATTEMPTS
from app.db import Base, get_db
from app.models import CollectionJob, Company, FetchEvent, SourceRateLock
from app.services.market_history import DAILY_CANDLE_FETCH_OPERATION, DAILY_CANDLE_OPERATION


def _add_failed_job(db, job_id, *, error_code, attempts=1, attempted_at=None, retry_after=0):
    isin = "INE009A01021"
    db.add(CollectionJob(
        id=job_id, idempotency_key=job_id.encode().hex().ljust(64, "0")[:64],
        company_isin=isin, source="upstox", adapter_family="market_data",
        operation=DAILY_CANDLE_OPERATION, scope={},
        requested_from_date=date(2026, 11, 20), requested_to_date=date(2026, 11, 23),
        attempts=attempts, status="failed", output_refs={}, error_code=error_code,
    ))
    db.add(FetchEvent(
        job_id=job_id, source="upstox", adapter_family="market_data",
        operation=DAILY_CANDLE_FETCH_OPERATION, endpoint="history-candle",
        attempt_no=attempts, outcome="failed", error_class=error_code,
        egress_profile_id="direct-default",
        classification_evidence={"retry_after_seconds": retry_after},
        attempted_at=attempted_at or datetime.now(timezone.utc) - timedelta(minutes=1),
    ))


@pytest.mark.asyncio
async def test_retry_api_queues_only_due_retryable_jobs_and_respects_local_access(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'job-retry.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    now = datetime.now(timezone.utc)
    with sessions() as db:
        db.add(Company(isin="INE009A01021", legal_name="Infosys Limited"))
        _add_failed_job(db, "eligible", error_code="transient_timeout", attempted_at=now - timedelta(minutes=2))
        _add_failed_job(db, "auth", error_code="unauthorized")
        _add_failed_job(db, "capped", error_code="transient_timeout", attempts=MAX_JOB_ATTEMPTS)
        _add_failed_job(db, "delayed", error_code="429", attempted_at=now, retry_after=3600)
        _add_failed_job(db, "breaker", error_code="transient_timeout", attempted_at=now - timedelta(minutes=2))
        db.commit()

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
        queued = await client.post("/api/v1/jobs/eligible/retry")
        assert queued.status_code == 200
        assert queued.json()["status"] == "queued"
        assert queued.json()["retry"]["eligible"] is True

        with sessions() as db:
            db.add(SourceRateLock(source="upstox", breaker_open_until=now + timedelta(minutes=2)))
            db.commit()

        for job_id, reason in (
            ("auth", "failure_not_retryable"),
            ("capped", "attempt_limit_reached"),
            ("delayed", "retry_delay"),
            ("breaker", "source_circuit_open"),
        ):
            response = await client.post(f"/api/v1/jobs/{job_id}/retry")
            assert response.status_code == 200
            assert response.json()["status"] == "not_queued"
            assert response.json()["retry"]["reason"] == reason

        summary = (await client.get("/api/v1/operations/summary")).json()
        assert summary["recent_jobs"]
        assert all("retry" in item for item in summary["recent_jobs"])

    with sessions() as db:
        queued_job = db.get(CollectionJob, "eligible")
        assert (queued_job.status, queued_job.attempts, queued_job.error_code) == ("queued", 1, None)
        assert db.scalar(select(FetchEvent).where(FetchEvent.job_id == "eligible")) is not None
        assert db.get(CollectionJob, "auth").status == "failed"
        assert db.get(CollectionJob, "capped").status == "failed"
        assert db.get(CollectionJob, "delayed").status == "failed"
        assert db.get(CollectionJob, "breaker").status == "failed"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("192.0.2.10", 1234)),
        base_url="http://test",
    ) as client:
        forbidden = await client.post("/api/v1/jobs/auth/retry")
        assert forbidden.status_code == 403
    engine.dispose()
