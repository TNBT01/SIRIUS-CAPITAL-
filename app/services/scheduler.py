import asyncio
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update, case

from app.adapters.nse_filings import NSEListingEntry
from app.adapters.registry import create_adapter
from app.core.errors import DataValidationError
from app.core.job_policy import JOB_LEASE_SECONDS, MAX_JOB_ATTEMPTS
from app.models import CollectionJob, SourceRateLock
from app.schemas import NSEFilingRequest
from app.services.filings import (
    FilingRunResult,
    _retry_wait_seconds,
    process_claimed_nse_filing,
    retryable_filing_job,
)
from app.services.fundamentals import (
    FUNDAMENTAL_FETCH_OPERATIONS,
    process_claimed_fundamental_collection,
)
from app.services.filing_discovery import DISCOVER, EXTRACT, process_discovery_job
from app.services.instruments import (
    INSTRUMENT_REFRESH_OPERATION,
    process_claimed_instrument_refresh,
    upstox_market_data_retry_wait_seconds,
)
from app.services.market_history import (
    DAILY_CANDLE_FETCH_OPERATION,
    DAILY_CANDLE_OPERATION,
    process_claimed_daily_candle_collection,
)
from app.services.market_actions import (
    CORPORATE_ACTIONS_FETCH_OPERATION,
    CORPORATE_ACTIONS_OPERATION,
    process_claimed_corporate_action_collection,
)
from app.storage.object_store import LocalObjectStore


MARKET_DATA_FETCH_OPERATIONS = {
    INSTRUMENT_REFRESH_OPERATION: "instrument_master",
    **FUNDAMENTAL_FETCH_OPERATIONS,
    DAILY_CANDLE_OPERATION: DAILY_CANDLE_FETCH_OPERATION,
    CORPORATE_ACTIONS_OPERATION: CORPORATE_ACTIONS_FETCH_OPERATION,
}


def claim_next_job(db):
    job = db.scalar(_queued_jobs_statement())
    if job is None:
        db.commit()
        return None
    now = datetime.now(timezone.utc)
    claimed = db.execute(update(CollectionJob).where(
        CollectionJob.id == job.id,
        CollectionJob.status == "queued",
    ).values(
        status="running",
        attempts=CollectionJob.attempts + 1,
        lease_owner_id=str(uuid.uuid4()),
        lease_expires_at=now + timedelta(seconds=JOB_LEASE_SECONDS),
        updated_at=now,
    ))
    db.commit()
    return db.get(CollectionJob, job.id) if claimed.rowcount == 1 else None


def _queued_jobs_statement():
    # Discover structured alternatives before spending worker time on PDF/OCR extraction.
    return select(CollectionJob).where(
        CollectionJob.status == "queued",
        ~select(SourceRateLock.source).where(
            CollectionJob.operation.in_((DISCOVER, EXTRACT)), SourceRateLock.source == CollectionJob.source,
            SourceRateLock.breaker_open_until > datetime.now(timezone.utc),
        ).exists(),
    ).order_by(case(
        (CollectionJob.operation == "discover_official_filing_index", 0),
        ((CollectionJob.operation == "extract_discovered_filing") &
         CollectionJob.scope["url"].as_string().endswith(".xml"), 1),
        (CollectionJob.operation == "extract_discovered_filing", 3),
        else_=2,
    ), CollectionJob.created_at, CollectionJob.id).with_for_update(skip_locked=True).limit(1)


def run_next_collection_job(db, store: LocalObjectStore):
    _recover_expired_running_jobs(db)
    _requeue_due_retries(db)
    job = claim_next_job(db)
    if job is None:
        return None
    if (job.adapter_family == "filing" and job.source in {"nse","bse","issuer"}
            and job.operation in {DISCOVER, EXTRACT}):
        return process_discovery_job(db, store, job)
    if (job.adapter_family, job.source, job.operation) == (
        "market_data", "upstox", INSTRUMENT_REFRESH_OPERATION,
    ):
        return asyncio.run(process_claimed_instrument_refresh(db, store, job))
    if (job.adapter_family, job.source, job.operation) == (
        "market_data", "upstox", DAILY_CANDLE_OPERATION,
    ):
        return asyncio.run(process_claimed_daily_candle_collection(db, store, job))
    if (job.adapter_family, job.source, job.operation) == (
        "market_data", "upstox", CORPORATE_ACTIONS_OPERATION,
    ):
        return asyncio.run(process_claimed_corporate_action_collection(db, store, job))
    if (job.adapter_family, job.source) == ("market_data", "upstox") and job.operation in FUNDAMENTAL_FETCH_OPERATIONS:
        return asyncio.run(process_claimed_fundamental_collection(db, store, job))
    if (job.adapter_family, job.source, job.operation) != (
        "filing", "nse", "discover_download_parse_ixbrl",
    ):
        return _fail_dispatch(db, job, "unsupported_job", "Queued job has no registered worker operation.")
    try:
        metadata = job.scope.get("listing_metadata")
        if not isinstance(metadata, dict):
            raise DataValidationError("Queued filing job has no listing metadata")
        request = NSEFilingRequest.model_validate(metadata)
        adapter = create_adapter(job.adapter_family, job.source)
        candidate = adapter.discover(NSEListingEntry(**request.model_dump()))
        if (candidate.company_isin != job.company_isin
                or candidate.source_document_id != job.scope.get("source_document_id")
                or candidate.revision_identity != job.scope.get("revision_identity")):
            raise DataValidationError("Queued filing metadata does not match its job identity")
    except Exception as exc:
        code = exc.code if isinstance(exc, DataValidationError) else type(exc).__name__[:80]
        return _fail_dispatch(db, job, code, "Queued filing job could not be validated for execution.")
    return process_claimed_nse_filing(db, store, candidate, job, adapter)


def _recover_expired_running_jobs(db):
    now = datetime.now(timezone.utc)
    jobs = db.scalars(select(CollectionJob).where(
        CollectionJob.status == "running",
        CollectionJob.lease_owner_id.is_not(None),
        CollectionJob.lease_expires_at <= now,
    ).order_by(CollectionJob.lease_expires_at, CollectionJob.id).with_for_update(skip_locked=True)).all()
    recovered = 0
    for job in jobs:
        exhausted = job.attempts >= MAX_JOB_ATTEMPTS
        result = db.execute(update(CollectionJob).where(
            CollectionJob.id == job.id,
            CollectionJob.status == "running",
            CollectionJob.lease_owner_id == job.lease_owner_id,
            CollectionJob.lease_expires_at <= now,
        ).values(
            status="failed" if exhausted else "queued",
            error_code="worker_lease_expired" if exhausted else None,
            error_message="Worker lease expired before the job completed." if exhausted else None,
            lease_owner_id=None,
            lease_expires_at=None,
            updated_at=now,
        ).execution_options(synchronize_session=False))
        recovered += result.rowcount == 1
    db.commit()
    db.expire_all()
    return recovered


def _requeue_due_retries(db):
    now = datetime.now(timezone.utc)
    jobs = db.scalars(select(CollectionJob).where(
        CollectionJob.status == "failed",
        CollectionJob.attempts < MAX_JOB_ATTEMPTS,
        CollectionJob.adapter_family == "filing",
        CollectionJob.operation.in_(("discover_download_parse_ixbrl", DISCOVER, EXTRACT)),
    ).order_by(CollectionJob.created_at, CollectionJob.id).with_for_update(skip_locked=True)).all()
    requeued = 0
    for job in jobs:
        if not assess_failed_job_retry(db, job, now=now)["eligible"]:
            continue
        result = db.execute(update(CollectionJob).where(
            CollectionJob.id == job.id,
            CollectionJob.status == "failed",
            CollectionJob.attempts < MAX_JOB_ATTEMPTS,
        ).values(
            status="queued", error_code=None, error_message=None, result_json=None,
            lease_owner_id=None, lease_expires_at=None,
            updated_at=now,
        ))
        if result.rowcount == 1:
            requeued += 1
    market_data_jobs = db.scalars(select(CollectionJob).where(
        CollectionJob.status == "failed",
        CollectionJob.attempts < MAX_JOB_ATTEMPTS,
        CollectionJob.adapter_family == "market_data",
        CollectionJob.source == "upstox",
        CollectionJob.operation.in_(MARKET_DATA_FETCH_OPERATIONS),
    ).order_by(CollectionJob.created_at, CollectionJob.id).with_for_update(skip_locked=True)).all()
    for job in market_data_jobs:
        if not assess_failed_job_retry(db, job, now=now)["eligible"]:
            continue
        result = db.execute(update(CollectionJob).where(
            CollectionJob.id == job.id,
            CollectionJob.status == "failed",
            CollectionJob.attempts < MAX_JOB_ATTEMPTS,
        ).values(
            status="queued", error_code=None, error_message=None, result_json=None,
            lease_owner_id=None, lease_expires_at=None, updated_at=now,
        ).execution_options(synchronize_session=False))
        if result.rowcount == 1:
            requeued += 1
    db.commit()
    db.expire_all()
    return requeued


def assess_failed_job_retry(db, job, *, now=None):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("retry timestamp must be timezone-aware")
    if job.status != "failed":
        return {"eligible": False, "reason": "job_not_failed", "retry_after_seconds": 0}
    if job.attempts >= MAX_JOB_ATTEMPTS:
        return {"eligible": False, "reason": "attempt_limit_reached", "retry_after_seconds": 0}

    if (job.adapter_family, job.source, job.operation) == (
        "filing", "nse", "discover_download_parse_ixbrl",
    ):
        if not retryable_filing_job(db, job):
            return {"eligible": False, "reason": "failure_not_retryable", "retry_after_seconds": 0}
        wait = _retry_wait_seconds(db, job)
    elif job.adapter_family == "filing" and job.operation in {DISCOVER, EXTRACT}:
        result = job.result_json or {}
        if not result.get("retryable"):
            return {"eligible": False, "reason": "failure_not_retryable", "retry_after_seconds": 0}
        updated = job.updated_at if job.updated_at.tzinfo else job.updated_at.replace(tzinfo=timezone.utc)
        wait = max(0, result.get("retry_delay_seconds", 30) - (now - updated).total_seconds())
    elif (job.adapter_family, job.source) == ("market_data", "upstox") and job.operation in MARKET_DATA_FETCH_OPERATIONS:
        wait = upstox_market_data_retry_wait_seconds(
            db, job, fetch_operation=MARKET_DATA_FETCH_OPERATIONS[job.operation], now=now,
        )
        if wait is None:
            return {"eligible": False, "reason": "failure_not_retryable", "retry_after_seconds": 0}
    else:
        return {"eligible": False, "reason": "operation_not_supported", "retry_after_seconds": 0}

    if wait > 0:
        return {"eligible": False, "reason": "retry_delay", "retry_after_seconds": wait}

    source_lock = db.get(SourceRateLock, job.source)
    if source_lock:
        for field in ("breaker_open_until", "breaker_probe_until"):
            blocked_until = getattr(source_lock, field)
            if blocked_until:
                if blocked_until.tzinfo is None:
                    blocked_until = blocked_until.replace(tzinfo=timezone.utc)
                remaining = (blocked_until.astimezone(timezone.utc) - now.astimezone(timezone.utc)).total_seconds()
                if remaining > 0:
                    return {"eligible": False, "reason": "source_circuit_open", "retry_after_seconds": remaining}
        if job.source == "nse" and source_lock.request_lease_until:
            lease_until = source_lock.request_lease_until
            if lease_until.tzinfo is None:
                lease_until = lease_until.replace(tzinfo=timezone.utc)
            remaining = (lease_until.astimezone(timezone.utc) - now.astimezone(timezone.utc)).total_seconds()
            if remaining > 0:
                return {"eligible": False, "reason": "source_busy", "retry_after_seconds": remaining}
    return {"eligible": True, "reason": "eligible", "retry_after_seconds": 0}


def queue_failed_job_retry(db, job_id, *, now=None):
    job = db.scalar(select(CollectionJob).where(CollectionJob.id == job_id).with_for_update())
    if job is None:
        return None
    now = now or datetime.now(timezone.utc)
    assessment = assess_failed_job_retry(db, job, now=now)
    if not assessment["eligible"]:
        return {"job_id": job.id, "status": "not_queued", "retry": assessment}
    result = db.execute(update(CollectionJob).where(
        CollectionJob.id == job.id,
        CollectionJob.status == "failed",
        CollectionJob.attempts == job.attempts,
        CollectionJob.attempts < MAX_JOB_ATTEMPTS,
    ).values(
        status="queued", error_code=None, error_message=None, result_json=None,
        lease_owner_id=None, lease_expires_at=None, updated_at=now,
    ).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        db.rollback()
        return {"job_id": job.id, "status": "not_queued", "retry": {
            "eligible": False, "reason": "job_state_changed", "retry_after_seconds": 0,
        }}
    db.commit()
    return {"job_id": job.id, "status": "queued", "retry": assessment}


def _fail_dispatch(db, job, code, message):
    job_id = job.id
    lease_owner_id = job.lease_owner_id
    now = datetime.now(timezone.utc)
    db.rollback()
    result = db.execute(update(CollectionJob).where(
        CollectionJob.id == job_id,
        CollectionJob.status == "running",
        CollectionJob.lease_owner_id == lease_owner_id,
        CollectionJob.lease_expires_at > now,
    ).values(
        status="failed",
        error_code=code,
        error_message=message,
        lease_owner_id=None,
        lease_expires_at=None,
        updated_at=now,
    ).execution_options(synchronize_session=False))
    db.commit()
    return FilingRunResult("failed" if result.rowcount == 1 else "lease_lost", job_id,
                           error_code=code if result.rowcount == 1 else None)
