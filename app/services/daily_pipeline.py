"""Bounded, resumable end-of-day orchestration over the existing PostgreSQL job queue."""

import uuid
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.core.job_policy import MAX_JOB_ATTEMPTS
from app.core.errors import DataValidationError
from app.db import SessionLocal
from app.models import (
    CollectionJob, Company, DailyCollectionRun, DailyRunTechnicalDetection, Instrument,
    NSEReportImport, NSEReportRow,
)
from app.services.exchange_calendar import INDIA, expected_sessions, latest_completed_session
from app.services.fundamentals import (
    ANNUAL_INCOME_STATEMENT_OPERATION, BALANCE_SHEET_OPERATION, CASH_FLOW_OPERATION,
    COMPANY_PROFILE_OPERATION, QUARTERLY_INCOME_STATEMENT_OPERATION, SHARE_HOLDINGS_OPERATION,
    enqueue_annual_income_statement, enqueue_balance_sheet, enqueue_cash_flow,
    enqueue_company_profile, enqueue_quarterly_income_statement, enqueue_share_holdings,
)
from app.services.instruments import _insert_for_dialect, enqueue_instrument_refresh
from app.services.market_actions import enqueue_corporate_action_collection
from app.services.nse_reports import (
    MAXIMUM_MARKET_CAP_INR, MINIMUM_MARKET_CAP_INR, import_nse_report_folder, fetch_session_report,
)
from app.services.universe import activate_eligible_universe, enqueue_universe_candle_batch, universe_snapshot
from app.storage.object_store import LocalObjectStore


def queue_due_daily_run(db, *, settings: Settings | None = None, now: datetime | None = None):
    settings = settings or get_settings()
    now = _aware_now(now)
    local = now.astimezone(ZoneInfo(settings.daily_collection_timezone))
    if not settings.daily_collection_enabled or local.strftime("%H:%M") < settings.daily_collection_time:
        return {"status": "not_due", "run_id": None}
    active = db.scalar(select(DailyCollectionRun).where(
        DailyCollectionRun.status.in_(("queued", "running", "waiting_for_source", "waiting_for_jobs")),
    ).order_by(DailyCollectionRun.session_date).limit(1))
    if active:
        return {"status": "active_run_exists", "run_id": active.id}
    source_arrived = db.scalar(select(DailyCollectionRun).join(
        NSEReportImport, NSEReportImport.report_date == DailyCollectionRun.session_date,
    ).where(
        DailyCollectionRun.status == "completed_with_issues",
        DailyCollectionRun.error_code == "authorized_nse_report_missing",
    ).order_by(DailyCollectionRun.session_date).limit(1))
    if source_arrived:
        source_arrived.status = "queued"
        source_arrived.trigger = "catch_up"
        source_arrived.error_code = None
        source_arrived.error_message = None
        source_arrived.finished_at = None
        source_arrived.next_attempt_at = None
        source_arrived.updated_at = now
        db.commit()
        return daily_run_summary(source_arrived)
    latest = latest_completed_session(db, exchange="NSE", segment="NSE_EQ", now=now)
    if latest["status"] != "verified":
        return {"status": "calendar_unavailable", "run_id": None}
    latest_date = date.fromisoformat(latest["session_date"])
    existing_dates = set(db.scalars(select(DailyCollectionRun.session_date)).all())
    first_date = min(existing_dates) if existing_dates else None
    if first_date is None:
        target = latest_date
    elif first_date >= latest_date:
        return {"status": "up_to_date", "run_id": None}
    else:
        sessions = expected_sessions(
            db, exchange="NSE", segment="NSE_EQ", from_date=first_date + timedelta(days=1), to_date=latest_date,
        )
        if sessions["status"] != "verified":
            return {"status": "calendar_unavailable", "run_id": None}
        missed = [date.fromisoformat(day) for day in sessions["session_dates"] if date.fromisoformat(day) not in existing_dates]
        if not missed:
            return {"status": "up_to_date", "run_id": None}
        target = missed[0]
    return _insert_daily_run(db, session_date=target, trigger="scheduled", now=now)


def queue_manual_daily_run(db, *, settings: Settings | None = None, now: datetime | None = None):
    settings = settings or get_settings()
    now = _aware_now(now)
    latest = latest_completed_session(
        db, exchange="NSE", segment="NSE_EQ", now=now.astimezone(ZoneInfo(settings.daily_collection_timezone)),
    )
    if latest["status"] != "verified":
        raise DataValidationError("No verified latest completed NSE trading session is available")
    session_date = date.fromisoformat(latest["session_date"])
    active = db.scalar(select(DailyCollectionRun).where(
        DailyCollectionRun.status.in_(("queued", "running", "waiting_for_source", "waiting_for_jobs")),
    ).order_by(DailyCollectionRun.session_date).limit(1))
    if active:
        if active.session_date == session_date and active.status in {"waiting_for_source", "waiting_for_jobs", "failed"}:
            _requeue_manual(active, now)
            db.commit()
        return daily_run_summary(active)
    existing = db.scalar(select(DailyCollectionRun).where(DailyCollectionRun.session_date == session_date))
    if existing:
        _requeue_manual(existing, now)
        db.commit()
        return daily_run_summary(existing)
    result = _insert_daily_run(db, session_date=session_date, trigger="manual", now=now)
    run = db.scalar(select(DailyCollectionRun).where(DailyCollectionRun.id == result["run_id"]))
    if run.status in {"completed", "completed_with_issues"}:
        return daily_run_summary(run)
    return result


def _insert_daily_run(db, *, session_date: date, trigger: str, now: datetime):
    run_id = str(uuid.uuid4())
    statement = _insert_for_dialect(db, DailyCollectionRun.__table__).values(
        id=run_id, session_date=session_date, trigger=trigger, status="queued",
        step_checkpoints={}, summary_json={}, requested_at=now, updated_at=now,
    ).on_conflict_do_nothing(index_elements=[DailyCollectionRun.__table__.c.session_date])
    db.execute(statement)
    db.commit()
    run = db.scalar(select(DailyCollectionRun).where(DailyCollectionRun.session_date == session_date))
    return {"status": run.status, "run_id": run.id, "session_date": run.session_date.isoformat()}


def process_next_daily_run(db, *, settings: Settings | None = None, store=None,
                           now: datetime | None = None, session_factory=None):
    settings = settings or get_settings()
    store = store or LocalObjectStore(settings.data_objects_dir)
    now = _aware_now(now)
    db.execute(update(DailyCollectionRun).where(
        DailyCollectionRun.status == "running",
        DailyCollectionRun.lease_expires_at <= now,
    ).values(status="queued", lease_owner_id=None, lease_expires_at=None, next_attempt_at=None))
    run = db.scalar(select(DailyCollectionRun).where(
        DailyCollectionRun.status.in_(("queued", "waiting_for_source", "waiting_for_jobs")),
        (DailyCollectionRun.next_attempt_at.is_(None) | (DailyCollectionRun.next_attempt_at <= now)),
    ).order_by(DailyCollectionRun.session_date).with_for_update(skip_locked=True).limit(1))
    if run is None:
        db.commit()
        return None
    owner = str(uuid.uuid4())
    run.status = "running"
    run.lease_owner_id = owner
    run.lease_expires_at = now + timedelta(minutes=10)
    run.started_at = run.started_at or now
    run.next_attempt_at = None
    db.commit()
    factory = session_factory or (lambda: Session(bind=db.get_bind(), expire_on_commit=False))
    try:
        from app.services.leases import maintain_lease
        with maintain_lease(db, DailyCollectionRun, run.id, owner, 600):
            return _process_run(db, run.id, owner, settings=settings, store=store, now=now, session_factory=factory)
    except Exception as exc:
        db.rollback()
        run = db.get(DailyCollectionRun, run.id)
        if run is None or run.lease_owner_id != owner:
            return {"status": "lease_lost", "run_id": run.id if run else None}
        run.status = "failed"
        run.error_code = getattr(exc, "code", type(exc).__name__[:80])
        run.error_message = str(exc)[:500] if isinstance(exc, DataValidationError) else "Daily collection orchestration failed."
        run.lease_owner_id = None
        run.lease_expires_at = None
        run.finished_at = now
        run.updated_at = now
        db.commit()
        return daily_run_summary(run)


def _process_run(db, run_id, owner, *, settings, store, now, session_factory):
    run = db.get(DailyCollectionRun, run_id)
    session_date = run.session_date
    checkpoints = dict(run.step_checkpoints or {})
    summary = dict(run.summary_json or {})
    latest = latest_completed_session(db, exchange="NSE", segment="NSE_EQ", now=now)
    expected = expected_sessions(
        db, exchange="NSE", segment="NSE_EQ", from_date=session_date, to_date=session_date,
    )
    if latest["status"] != "verified" or session_date.isoformat() not in expected["session_dates"]:
        raise DataValidationError("Daily run session is not a verified completed NSE trading date")
    if "incremental_collection" in checkpoints:
        job_ids = checkpoints["incremental_collection"]["job_ids"]
        return _advance_or_wait(db, run, owner, checkpoints, summary, job_ids,
                                summary.get("eligible_pilot_isins", []), settings, now)
    checkpoints["calendar"] = {"status": "verified", "session_date": session_date.isoformat(),
                                "calendar_versions": expected["calendar_versions"]}
    _save_run(db, run, owner, checkpoints, summary, now)

    folder_result = import_nse_report_folder(
        settings.nse_report_imports_dir, session_factory=session_factory, store=store,
    )
    missing_report_attempts = (checkpoints.get("nse_manual_folder_ingestion") or {}).get(
        "missing_report_attempts", 0,
    )
    report = db.scalar(select(NSEReportImport).where(
        NSEReportImport.report_date == session_date,
    ).order_by(NSEReportImport.imported_at.desc(), NSEReportImport.archive_sha256.desc()).limit(1))
    from app.services.vcp_screening import _eligible_companies
    downloaded = {"status": "already_imported"}
    if report is None:
        downloaded = fetch_session_report(db, session_date, store)
        if downloaded.get("sha256"):
            report = db.get(NSEReportImport, downloaded["sha256"])
    checkpoints["nse_manual_folder_ingestion"] = {
        "status": "imported_or_checked", "folder_status": folder_result["status"],
        "report_count": len(folder_result["reports"]),
        "matching_report_sha256": report.archive_sha256 if report else None,
        "missing_report_attempts": missing_report_attempts,
        "automatic_download": downloaded,
    }
    if report is not None and "universe_activation" not in checkpoints:
        if "listing_register" not in checkpoints:
            from app.services.listing_dates import refresh_register
            checkpoints["listing_register"] = refresh_register(db, store)
        # One exchange master contains every listing. Reuse it across the report.
        seed = db.scalar(select(Instrument.company_isin).where(
            Instrument.exchange == "NSE", Instrument.active_in_latest_master.is_(True),
        ).order_by(Instrument.company_isin).limit(1))
        if seed:
            refresh = enqueue_instrument_refresh(db, company_isin=seed, exchanges=["NSE", "BSE"], now=now)
            checkpoints["master_refresh"] = refresh
            if refresh["status"] in {"queued", "running"}:
                return _finish_run(db, run, owner, "waiting_for_jobs", checkpoints, summary, None, None,
                                   now + timedelta(seconds=30), now)
        try:
            checkpoints["universe_activation"] = activate_eligible_universe(db, settings=settings, report=report)
        except DataValidationError as exc:
            checkpoints["universe_activation"] = {"status": "unavailable", "reason": str(exc)}
    if "bhavcopy" not in checkpoints or checkpoints["bhavcopy"].get("status") == "unavailable":
        from app.services.market_session import refresh_market_history
        _, members = _eligible_companies(db, through=session_date)
        checkpoints["bhavcopy"] = refresh_market_history(db, store, session_date, members,
                                                      settings.nse_report_imports_dir)
        _save_run(db, run, owner, checkpoints, summary, now)
    if report is None:
        report_checkpoint = checkpoints["nse_manual_folder_ingestion"]
        report_attempts = int(report_checkpoint.get("missing_report_attempts", 0)) + 1
        report_checkpoint["missing_report_attempts"] = report_attempts
        report_checkpoint["maximum_attempts"] = MAX_JOB_ATTEMPTS
        if report_attempts >= MAX_JOB_ATTEMPTS:
            try:
                from app.services.vcp_screening import run_autonomous_research_screen
                screening_result = run_autonomous_research_screen(db, batch_size=25)
                checkpoints["autonomous_research_screening"] = {
                    "status": "completed_with_issues",
                    "summary": screening_result,
                    "input_basis": "stored provider-supplied candles; no additional adjustment",
                }
                summary["autonomous_research_screening"] = screening_result
            except Exception as exc:
                checkpoints["autonomous_research_screening"] = {
                    "status": "failed", "error_class": type(exc).__name__,
                    "reason": "stored-data screening stage failed; pipeline remains completed with issues",
                }
            return _finish_run(
                db, run, owner, "completed_with_issues", checkpoints, summary,
                "authorized_nse_report_missing", "No local NSE PR archive exists after bounded checks.", None, now,
            )
        return _finish_run(db, run, owner, "waiting_for_source", checkpoints, summary,
                           "authorized_nse_report_missing", "No local NSE PR archive exists for this trading session.",
                           now + timedelta(minutes=15), now)
    if not (report.family_counts or {}).get("market_cap", {}).get("security_rows", 0):
        raise DataValidationError("NSE PR report does not contain a validated market-cap family")
    cap_counts = _market_cap_report_counts(db, report)
    checkpoints["market_cap"] = {
        "status": "available", "report_date": report.report_date.isoformat(),
        "archive_sha256": report.archive_sha256,
        **cap_counts,
    }
    summary["market_cap"] = deepcopy(checkpoints["market_cap"])
    _save_run(db, run, owner, checkpoints, summary, now)

    _, members = _eligible_companies(db, through=session_date)
    isins = [member["company_isin"] for member in members]
    snapshot = universe_snapshot(
        db, limit=len(isins), exchange="NSE", isins=isins, now=now, settings=settings,
        market_cap_report_date=session_date,
    )
    candidates = {item["company_isin"]: item for item in snapshot["items"]}
    accepted, rejected, identity_jobs = [], [], []
    for isin in isins:
        candidate = candidates.get(isin)
        if candidate is None:
            rejected.append({"company_isin": isin, "reasons": ["company_not_seeded"]})
            continue
        mappings = candidate["listings"]
        if candidate["market_cap_status"] == "available" and not mappings:
            if db.get(Company, isin) is not None:
                job = enqueue_instrument_refresh(db, company_isin=isin, exchanges=["NSE"], now=now)
                identity_jobs.append({"company_isin": isin, **job})
            rejected.append({"company_isin": isin, "reasons": candidate["rejection_reasons"]})
            continue
        if not candidate["collection_ready"]:
            rejected.append({"company_isin": isin, "reasons": candidate["collection_blockers"]})
            continue
        accepted.append(isin)
    checkpoints["identity_refresh"] = {"status": "queued_or_current", "jobs": identity_jobs}
    checkpoints["universe"] = {"eligible_pilot_isins": accepted, "rejected": rejected,
                               "configured_batch_limit": settings.universe_max_batch_size,
                               "selected_pilot_company_count": len(accepted)}
    checkpoints["market_cap"]["selected_pilot_company_count"] = len(accepted)
    summary["market_cap"] = deepcopy(checkpoints["market_cap"])
    _save_run(db, run, owner, checkpoints, summary, now)

    job_rows = []
    for offset in range(0, len(accepted), settings.universe_max_batch_size):
        batch = accepted[offset:offset + settings.universe_max_batch_size]
        candles = enqueue_universe_candle_batch(
            db, company_isins=batch, exchange="NSE", from_date=None, to_date=session_date,
            max_batch_size=min(settings.universe_max_batch_size, len(accepted)), settings=settings,
            now=now, market_cap_report_date=session_date,
        )
        job_rows.extend(job for item in candles["items"] for job in item.get("jobs", []))
        for item in candles["items"]:
            if item.get("job_id") and not item.get("jobs"):
                job_rows.append({"job_id": item["job_id"], "status": item["status"]})
            if item["status"] not in {"queued", "up_to_date", "previously_requested"}:
                rejected.append({"company_isin": item["company_isin"], "reasons": item.get("reasons", [])})
    jobs = []
    jobs.extend({"company_isin": item["company_isin"], **item} for item in identity_jobs)
    jobs.extend(job_rows)
    known_job_ids = {item.get("job_id") for item in jobs if item.get("job_id")}
    jobs.extend(item for item in _active_collection_job_refs(db, accepted)
                if item["job_id"] not in known_job_ids)
    job_ids = sorted({item["job_id"] for item in jobs if item.get("job_id")})
    checkpoints["incremental_collection"] = {
        "status": "waiting_for_jobs" if job_ids else "no_jobs_due", "jobs": jobs, "job_ids": job_ids,
        "newly_submitted_job_count": sum(not item.get("reused_existing") for item in jobs if item.get("job_id")),
        "reused_active_job_count": sum(bool(item.get("reused_existing")) for item in jobs),
        "nse_report_sha256": report.archive_sha256,
    }
    checkpoints["official_filing_discovery"] = {"status": "scheduled_by_candidate_screen"}
    checkpoints["research_screening"] = {
        "status": "waiting_for_readiness", "timeframe": "1D",
        "rulebooks": ["VCP_RULEBOOK.json", "POLE_AND_FLAG_RULEBOOK.json"],
        "production_qualification_enabled": False,
    }
    summary.update({
        "session_date": session_date.isoformat(), "nse_report_sha256": report.archive_sha256,
        "eligible_pilot_isins": accepted, "rejected": rejected, "job_ids": job_ids,
        "storage_capacity": _storage_capacity(settings),
    })
    _save_run(db, run, owner, checkpoints, summary, now)
    return _advance_or_wait(db, run, owner, checkpoints, summary, job_ids, accepted, settings, now)


def _schedule_due_company_updates(db, company_isin, *, settings, now, request_time, evidence_date=None):
    from app.services.market_actions import CORPORATE_ACTIONS_OPERATION

    work = []
    if _collection_due(db, company_isin, CORPORATE_ACTIONS_OPERATION, now,
                       settings.daily_corporate_action_refresh_days):
        work.append(("corporate_actions", settings.daily_corporate_action_refresh_days,
                     lambda: enqueue_corporate_action_collection(db, company_isin=company_isin, now=request_time)))
    statements = (
        (QUARTERLY_INCOME_STATEMENT_OPERATION, settings.daily_quarterly_refresh_days, "quarterly_income", "standalone"),
        (QUARTERLY_INCOME_STATEMENT_OPERATION, settings.daily_quarterly_refresh_days, "quarterly_income", "consolidated"),
        (ANNUAL_INCOME_STATEMENT_OPERATION, settings.daily_annual_refresh_days, "annual_income", "standalone"),
        (ANNUAL_INCOME_STATEMENT_OPERATION, settings.daily_annual_refresh_days, "annual_income", "consolidated"),
        (BALANCE_SHEET_OPERATION, settings.daily_quarterly_refresh_days, "balance_sheet", "standalone"),
        (BALANCE_SHEET_OPERATION, settings.daily_quarterly_refresh_days, "balance_sheet", "consolidated"),
        (CASH_FLOW_OPERATION, settings.daily_quarterly_refresh_days, "cash_flow", "standalone"),
        (CASH_FLOW_OPERATION, settings.daily_quarterly_refresh_days, "cash_flow", "consolidated"),
    )
    for operation, days, label, basis in statements:
        period = "quarterly" if operation == QUARTERLY_INCOME_STATEMENT_OPERATION else "yearly" if operation == ANNUAL_INCOME_STATEMENT_OPERATION else None
        scope = {"accounting_basis": basis}
        if period:
            scope["time_period"] = period
        if _collection_due(db, company_isin, operation, now, days, scope):
            enqueue = enqueue_quarterly_income_statement if period == "quarterly" else enqueue_annual_income_statement \
                if period == "yearly" else enqueue_balance_sheet if operation == BALANCE_SHEET_OPERATION else enqueue_cash_flow
            work.append((label, days, lambda enqueue=enqueue, basis=basis: enqueue(
                db, company_isin=company_isin, accounting_basis=basis, now=request_time,
            )))
    if _collection_due(db, company_isin, COMPANY_PROFILE_OPERATION, now, settings.daily_profile_refresh_days):
        work.append(("company_profile", settings.daily_profile_refresh_days,
                     lambda: enqueue_company_profile(db, company_isin=company_isin, now=request_time)))
    if _collection_due(db, company_isin, SHARE_HOLDINGS_OPERATION, now, settings.daily_shareholding_refresh_days):
        work.append(("shareholdings", settings.daily_shareholding_refresh_days,
                     lambda: enqueue_share_holdings(db, company_isin=company_isin, now=request_time)))
    from app.services.filing_discovery import enqueue_discovery
    scheduled = enqueue_discovery(db, company_isin, evidence_date or now.astimezone(INDIA).date())
    for label, cadence, enqueue in work:
        try:
            scheduled.append({"company_isin": company_isin, "dataset": label,
                              "refresh_after_days": cadence, **enqueue()})
        except DataValidationError as exc:
            scheduled.append({"company_isin": company_isin, "dataset": label,
                              "status": "unavailable", "reason": str(exc)})
    return scheduled


def _collection_due(db, company_isin, operation, now, days, scope_filter=None):
    jobs = db.scalars(select(CollectionJob).where(
        CollectionJob.company_isin == company_isin,
        CollectionJob.source == "upstox", CollectionJob.operation == operation,
    ).order_by(CollectionJob.updated_at.desc(), CollectionJob.id.desc())).all()
    if scope_filter:
        jobs = [job for job in jobs if all((job.scope or {}).get(key) == value for key, value in scope_filter.items())]
    if any(job.status in {"queued", "running"} for job in jobs):
        return False
    if not jobs:
        return True
    updated = jobs[0].updated_at
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    return (now - updated.astimezone(timezone.utc)).total_seconds() >= days * 86400


def _market_cap_report_counts(db, report):
    market_cap = (report.family_counts or {}).get("market_cap", {})
    mapped_rows = db.scalar(select(func.count()).select_from(NSEReportRow).where(
        NSEReportRow.archive_sha256 == report.archive_sha256,
        NSEReportRow.family == "market_cap",
        NSEReportRow.mapping_status == "mapped",
    )) or 0
    range_filters = (
        NSEReportRow.archive_sha256 == report.archive_sha256,
        NSEReportRow.family == "market_cap",
        NSEReportRow.series == "EQ",
        NSEReportRow.row_payload["Category"].as_string() == "Listed",
        NSEReportRow.market_cap_inr > MINIMUM_MARKET_CAP_INR,
        NSEReportRow.market_cap_inr < MAXIMUM_MARKET_CAP_INR,
    )
    eligible_rows = db.scalar(select(func.count()).select_from(NSEReportRow).where(*range_filters)) or 0
    eligible = db.scalar(select(func.count(func.distinct(NSEReportRow.company_isin))).where(
        *range_filters,
        NSEReportRow.mapping_status == "mapped",
        NSEReportRow.company_isin.is_not(None),
    )) or 0
    return {
        "all_market_cap_report_rows": market_cap.get("source_rows", 0),
        "market_cap_security_rows": market_cap.get("security_rows", 0),
        "listed_eq_security_rows": market_cap.get("listed_eq_rows", 0),
        "rows_at_or_above_5000_crore": market_cap.get("rows_at_or_above_5000_crore", 0),
        "threshold_qualified_listed_eq_security_rows": eligible_rows,
        "eligible_eq_row_count": eligible_rows,
        "mapped_security_rows": mapped_rows,
        "unique_mapped_eligible_companies": eligible,
    }


def _active_collection_job_refs(db, company_isins):
    if not company_isins:
        return []
    jobs = db.scalars(select(CollectionJob).where(
        CollectionJob.company_isin.in_(company_isins),
        CollectionJob.status.in_(("queued", "running")),
    ).order_by(CollectionJob.created_at, CollectionJob.id)).all()
    return [{
        "company_isin": job.company_isin, "job_id": job.id, "status": job.status,
        "operation": job.operation, "reused_existing": True,
    } for job in jobs]


def _advance_or_wait(db, run, owner, checkpoints, summary, job_ids, accepted, settings, now):
    jobs = db.scalars(select(CollectionJob).where(CollectionJob.id.in_(job_ids))).all() if job_ids else []
    active = [job for job in jobs if job.status in {"queued", "running"}]
    collection = checkpoints.get("incremental_collection")
    if collection is not None:
        collection["status"] = "waiting_for_jobs" if active else "completed" if jobs else "no_jobs_due"
        collection["job_statuses"] = [
            {"job_id": job.id, "status": job.status, "operation": job.operation} for job in jobs
        ]
    if active:
        return _finish_run(db, run, owner, "waiting_for_jobs", checkpoints, summary, None, None,
                           now + timedelta(seconds=30), now)
    def pending_financial_jobs(ids):
        if not ids:
            return []
        from app.services.filing_discovery import DISCOVER, EXTRACT
        from app.services.scheduler import assess_failed_job_retry
        frontier = ids.copy()
        while frontier:
            children = set()
            for result in db.scalars(select(CollectionJob.result_json).where(
                    CollectionJob.id.in_(frontier), CollectionJob.operation.in_((DISCOVER, EXTRACT)))):
                children.update((result or {}).get("document_jobs", []))
                children.update(item["job_id"] for item in (result or {}).get("authorized_source_fallback_jobs", [])
                                if isinstance(item, dict) and item.get("job_id"))
            frontier = children - ids
            ids.update(frontier)
        checkpoints["candidate_evidence"] = {"job_ids": sorted(ids)}
        jobs = db.scalars(select(CollectionJob).where(CollectionJob.id.in_(ids))).all()
        return [job.id for job in jobs if job.status in {"queued", "running"} or (
            job.status == "failed" and assess_failed_job_retry(db, job, now=now)["reason"] in {
                "eligible", "retry_delay", "source_busy", "source_circuit_open",
            }
        )]

    financial = checkpoints.get("candidate_evidence", {})
    ids = set(financial.get("job_ids", []))
    if pending_financial_jobs(ids):
        return _finish_run(db, run, owner, "waiting_for_jobs", checkpoints, summary, None, None,
                           now + timedelta(seconds=30), now)
    latest = latest_completed_session(db, exchange="NSE", segment="NSE_EQ", now=now)
    if latest.get("session_date") and latest["session_date"] != run.session_date.isoformat():
        return _finish_run(db, run, owner, "completed_with_issues", checkpoints, summary,
                           "historical_session", "Recovered historical data; live ranking uses the latest session.", None, now)
    try:
        from app.services.vcp_screening import run_autonomous_research_screen
        screening = run_autonomous_research_screen(db, batch_size=25)
        screening_status = ("completed" if screening.get("watchlist_status") in {
            "available", "empty_no_qualified_candidates",
        } and not screening.get("unique_candidates_review_blocked") else "completed_with_issues")
        checkpoints["autonomous_research_screening"] = {
            "status": screening_status,
            "summary": screening,
            "input_basis": "stored provider-supplied candles; no additional adjustment",
        }
        summary["autonomous_research_screening"] = screening
        ids.update(item["job_id"] for work in screening.get("candidate_collection_jobs", {}).values()
                   for item in work if item.get("job_id"))
        ids.update(item["job_id"] for item in _active_collection_job_refs(
            db, list(screening.get("candidate_collection_jobs", {}))))
        checkpoints["candidate_evidence"] = {"job_ids": sorted(ids)}
        if pending_financial_jobs(ids):
            return _finish_run(db, run, owner, "waiting_for_jobs", checkpoints, summary, None, None,
                               now + timedelta(seconds=30), now)
    except Exception as exc:
        db.rollback()
        screening_status = "completed_with_issues"
        checkpoints["autonomous_research_screening"] = {
            "status": "failed", "error_class": type(exc).__name__,
            "reason": "stored-data screening stage failed; pipeline remains completed with issues",
        }
    status = screening_status
    return _finish_run(db, run, owner, status, checkpoints, summary, None, None, None, now)


def link_daily_run_detections(db, run_id, results, linked_at):
    identities = sorted({item["identity_sha256"] for item in results})
    if not identities:
        return
    table = DailyRunTechnicalDetection.__table__
    db.execute(_insert_for_dialect(db, table).values([
        {"daily_run_id": run_id, "detection_identity_sha256": identity, "linked_at": linked_at}
        for identity in identities
    ]).on_conflict_do_nothing(index_elements=[table.c.daily_run_id, table.c.detection_identity_sha256]))


def _save_run(db, run, owner, checkpoints, summary, now):
    current = db.scalar(select(DailyCollectionRun).where(
        DailyCollectionRun.id == run.id, DailyCollectionRun.status == "running",
        DailyCollectionRun.lease_owner_id == owner,
    ).with_for_update())
    if current is None:
        raise DataValidationError("Daily-run lease was lost before checkpoint persistence")
    current.step_checkpoints = deepcopy(checkpoints)
    current.summary_json = deepcopy(summary)
    current.updated_at = now
    db.commit()


def _finish_run(db, run, owner, status, checkpoints, summary, code, message, retry_at, now):
    current = db.scalar(select(DailyCollectionRun).where(
        DailyCollectionRun.id == run.id, DailyCollectionRun.status == "running",
        DailyCollectionRun.lease_owner_id == owner,
    ).with_for_update())
    if current is None:
        return {"status": "lease_lost", "run_id": run.id}
    current.status = status
    current.step_checkpoints = deepcopy(checkpoints)
    current.summary_json = deepcopy(summary)
    current.error_code = code
    current.error_message = message
    current.next_attempt_at = retry_at
    current.finished_at = now if status in {"completed", "completed_with_issues", "failed"} else None
    current.lease_owner_id = None
    current.lease_expires_at = None
    current.updated_at = now
    db.commit()
    return daily_run_summary(current)


def daily_run_summary(run):
    return {
        "run_id": run.id, "session_date": run.session_date.isoformat(), "trigger": run.trigger,
        "status": run.status, "step_checkpoints": deepcopy(run.step_checkpoints or {}),
        "summary": deepcopy(run.summary_json or {}), "error_code": run.error_code,
        "error_message": run.error_message, "requested_at": run.requested_at.isoformat(),
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "next_attempt_at": run.next_attempt_at.isoformat() if run.next_attempt_at else None,
    }


def _requeue_manual(run, now):
    if run.status in {"completed", "completed_with_issues", "failed"}:
        previous = dict(run.step_checkpoints or {})
        history = list(previous.pop("previous_attempts", []))
        history.append({"status": run.status, "finished_at": run.finished_at.isoformat() if run.finished_at else None,
                        "checkpoints": previous, "summary": run.summary_json,
                        "error_code": run.error_code, "error_message": run.error_message})
        run.step_checkpoints = {"previous_attempts": history}
        run.summary_json = {}
    if run.error_code == "authorized_nse_report_missing":
        checkpoints = dict(run.step_checkpoints or {})
        report_checkpoint = dict(checkpoints.get("nse_manual_folder_ingestion") or {})
        report_checkpoint["missing_report_attempts"] = 0
        checkpoints["nse_manual_folder_ingestion"] = report_checkpoint
        run.step_checkpoints = checkpoints
    run.status = "queued"
    run.trigger = "manual"
    run.error_code = None
    run.error_message = None
    run.next_attempt_at = None
    run.finished_at = None
    run.updated_at = now


def list_daily_runs(db, *, limit=20):
    rows = db.scalars(select(DailyCollectionRun).order_by(
        DailyCollectionRun.session_date.desc(), DailyCollectionRun.requested_at.desc(),
    ).limit(limit)).all()
    return [daily_run_summary(row) for row in rows]


def _session_request_time(session_date, settings):
    hour, minute = (int(part) for part in settings.daily_collection_time.split(":"))
    return datetime.combine(session_date, time(hour, minute), tzinfo=ZoneInfo(settings.daily_collection_timezone)).astimezone(timezone.utc)


def _storage_capacity(settings):
    import shutil
    path = settings.data_objects_dir if settings.data_objects_dir.exists() else settings.data_objects_dir.parent
    usage = shutil.disk_usage(path if path.exists() else ".")
    return {"total_bytes": usage.total, "used_bytes": usage.used, "free_bytes": usage.free}


def _aware_now(value):
    now = value or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("daily scheduler timestamp must be timezone-aware")
    return now.astimezone(timezone.utc)
