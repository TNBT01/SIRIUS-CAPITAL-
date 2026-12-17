import json
import os
import signal
import socket
import sys
from datetime import datetime, timezone
from threading import Event, Thread
from sqlalchemy import select, update, text

from app.config import get_settings
from app.db import SessionLocal, init_db
from app.services.daily_pipeline import process_next_daily_run, queue_due_daily_run
from app.models import CollectionJob, CompanyDatasetReadiness, WorkerHeartbeat
from app.services.readiness import calculate_company_readiness
from app.services.scheduler import run_next_collection_job
from app.storage.object_store import LocalObjectStore


def run_once(*, initialize=True):
    settings = get_settings()
    if initialize:
        init_db()
    with SessionLocal() as db:
        _write_heartbeat(db, state="running", current_operation="daily_pipeline_and_collection_poll")
        try:
            queue_due_daily_run(db, settings=settings)
            daily_result = process_next_daily_run(
                db, settings=settings, store=LocalObjectStore(settings.data_objects_dir),
            )
            result = run_next_collection_job(db, LocalObjectStore(settings.data_objects_dir))
            if not result:
                _write_heartbeat(
                    db, state="idle", completed_operation="daily_pipeline" if daily_result else None,
                )
                return daily_result or {"status": "idle"}
            output = result.__dict__
            job = db.get(CollectionJob, getattr(result, "job_id", None))
            if job and job.status in {"completed", "completed_with_issues", "failed"}:
                output = {**output, "readiness_refresh": _refresh_readiness(db, job, settings)}
                workflow = _reevaluate_candidate_after_collection(
                    db, LocalObjectStore(settings.data_objects_dir), job,
                )
                if workflow is not None:
                    output = {**output, "fundamental_workflow": workflow}
            _write_heartbeat(
                db, state="idle", completed_operation=job.operation if job else "collection_job",
            )
            return output
        except Exception as exc:
            db.rollback()
            _write_heartbeat(db, state="error", error_class=type(exc).__name__)
            raise


def _write_heartbeat(db, *, state, current_operation=None, completed_operation=None, error_class=None):
    worker_id = f"{socket.gethostname()}:{os.getpid()}"
    now = datetime.now(timezone.utc)
    row = db.get(WorkerHeartbeat, worker_id)
    if row is None:
        row = WorkerHeartbeat(
            worker_id=worker_id, state=state, current_operation=current_operation,
            heartbeat_at=now,
        )
        db.add(row)
    row.state = state
    row.current_operation = current_operation
    row.heartbeat_at = now
    row.last_error_class = error_class if state == "error" else None
    if completed_operation:
        row.last_completed_operation = completed_operation
        row.last_completed_at = now
    db.commit()


def _refresh_readiness(db, job, settings):
    try:
        existing = db.scalar(select(CompanyDatasetReadiness).where(
            CompanyDatasetReadiness.company_isin == job.company_isin,
            CompanyDatasetReadiness.dataset_family == "market_candles_adjusted",
        ))
        policy = ((existing.observed_coverage or {}).get("policy") or {}) if existing else {}
        lookback = policy.get("lookback_bars")
        max_age = policy.get("max_age_days")
        profile_max_age = policy.get("profile_max_age_days")
        calculate_company_readiness(
            db, company_isin=job.company_isin,
            exchange=policy.get("exchange") or (job.scope or {}).get("exchange"),
            timeframe=policy.get("timeframe") or "1D",
            lookback_bars=lookback if isinstance(lookback, int) and lookback > 0
            else settings.daily_initial_candle_sessions,
            max_age_days=max_age if isinstance(max_age, int) else 5,
            profile_max_age_days=profile_max_age if isinstance(profile_max_age, int) else None,
            expected_periods=policy.get("expected_periods") or {},
            now=datetime.now(timezone.utc),
        )
        db.commit()
        return {"status": "updated"}
    except Exception as exc:
        db.rollback()
        return {"status": "failed", "error_type": type(exc).__name__}


def _reevaluate_candidate_after_collection(db, store, job):
    if job.status not in {"completed", "completed_with_issues"}:
        return None
    from app.services.fundamentals import FUNDAMENTAL_FETCH_OPERATIONS

    is_upstox_financial = job.source == "upstox" and job.operation in FUNDAMENTAL_FETCH_OPERATIONS
    is_nse_filing = job.adapter_family == "filing" and job.operation in {
        "discover_download_parse_ixbrl", "extract_discovered_filing",
    }
    if not (is_upstox_financial or is_nse_filing):
        return None

    from app.services.fundamental_evaluation import (
        EvaluationNotEligible, current_research_detections, evaluate_company, research_accounting_basis,
    )
    if not current_research_detections(db, job.company_isin):
        return {"status": "skipped", "reason": "no_current_research_detection"}

    try:
        from app.services.financial_normalization import normalize_company_financial_sources

        normalization = normalize_company_financial_sources(db, store, job.company_isin)
        db.commit()
        evaluation = evaluate_company(
            db, company_isin=job.company_isin, accounting_basis=research_accounting_basis(db, job.company_isin), object_store=store,
        )
        db.commit()
        return {
            "status": "evaluated", "verdict": evaluation["verdict"],
            "evaluation_id": evaluation["evaluation_id"],
            "normalized_records_created": normalization["nse_records_created"]
            + normalization["upstox_records_created"],
            "normalization_issue_count": len(normalization["issues"]),
        }
    except EvaluationNotEligible:
        db.rollback()
        return {"status": "skipped", "reason": "detection_no_longer_current"}
    except Exception as exc:
        db.rollback()
        return {"status": "failed", "error_type": type(exc).__name__}


def _heartbeat_loop(stop):
    # Liveness uses its own transaction; it never extends collection or daily-run leases.
    worker_id = f"{socket.gethostname()}:{os.getpid()}"
    while not stop.wait(30):
        try:
            with SessionLocal() as db:
                db.execute(update(WorkerHeartbeat).where(
                    WorkerHeartbeat.worker_id == worker_id,
                    WorkerHeartbeat.state != "stopped",
                ).values(heartbeat_at=datetime.now(timezone.utc)))
                db.commit()
        except Exception as exc:
            print(json.dumps({"status": "heartbeat_error", "error_type": type(exc).__name__}), flush=True)


def run_forever():
    with SessionLocal() as db:
        engine = db.get_bind()
    if engine.dialect.name != "postgresql":
        return _run_forever()
    # The session lock survives commits and is released if the owning process dies.
    key = 0x534952574F524B
    with engine.connect() as connection:
        acquired = connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key})
        connection.commit()
        if not acquired:
            print(json.dumps({"status": "worker_already_running"}), flush=True)
            return
        try:
            return _run_forever()
        finally:
            connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
            connection.commit()


def _run_forever():
    settings = get_settings()
    initialized = False
    stop = Event()
    previous_handlers = {}

    def request_stop(signum, frame):
        stop.set()

    for signum in (signal.SIGINT, signal.SIGTERM):
        previous_handlers[signum] = signal.signal(signum, request_stop)
    heartbeat = Thread(target=_heartbeat_loop, args=(stop,), daemon=True, name="worker-heartbeat")
    heartbeat.start()
    try:
        while not stop.is_set():
            wait_seconds = settings.daily_worker_poll_seconds
            try:
                result = run_once(initialize=not initialized)
                initialized = True
                if result.get("status") != "idle":
                    print(json.dumps(result, sort_keys=True), flush=True)
                if result.get("job_id"):
                    # Provider clients enforce their rate limits. Drain local work without an idle polling delay.
                    wait_seconds = min(1, wait_seconds)
            except Exception as exc:
                print(json.dumps({"status": "worker_error", "error_type": type(exc).__name__}), flush=True)
            stop.wait(wait_seconds)
    finally:
        stop.set()
        heartbeat.join(timeout=5)
        try:
            with SessionLocal() as db:
                _write_heartbeat(db, state="stopped")
        finally:
            for signum, handler in previous_handlers.items():
                signal.signal(signum, handler)


if __name__ == "__main__":
    if sys.argv[1:] == ["--loop"]:
        run_forever()
    elif not sys.argv[1:]:
        print(json.dumps(run_once(), sort_keys=True))
    else:
        raise SystemExit("usage: python -m app.worker [--loop]")
