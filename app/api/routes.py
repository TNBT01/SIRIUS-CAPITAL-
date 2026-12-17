from fastapi import APIRouter, Depends, HTTPException, Query
import ipaddress
import base64
import binascii
import shutil
from pathlib import Path

from starlette.requests import Request
from sqlalchemy import and_, case, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from typing import Literal
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256

from app.adapters.nse_filings import NSEListingEntry
from app.adapters.registry import capability_report, create_adapter
from app.config import get_settings
from app.core.errors import DataValidationError
from app.db import get_db
from app.models import (
    CollectionJob, Company, CompanyDatasetReadiness, CorporateAction, FetchEvent, FinancialFact,
    FundamentalEvaluation, Instrument, ManagementGuidanceClaim,
    MarketCandleAdjusted, MarketCandleRaw, NormalizedFinancialRecord, NSEReportRow, SourceDocument,
    TechnicalPatternResult, WorkerHeartbeat, NSEReportImport,
)
from app.services.canonical import canonical_json_bytes, stable_json_value
from app.services.filings import enqueue_nse_filing
from app.services.fundamentals import (
    enqueue_annual_income_statement,
    enqueue_balance_sheet,
    enqueue_cash_flow,
    enqueue_company_profile,
    enqueue_quarterly_income_statement,
    enqueue_share_holdings,
    _shareholding_values,
)
from app.services.instruments import enqueue_instrument_refresh
from app.services.market_history import enqueue_daily_candle_collection
from app.services.market_actions import enqueue_corporate_action_collection
from app.services.corporate_actions import effective_action_verification_state
from app.services.corporate_action_reviews import (
    MAX_EVIDENCE_BYTES, ActionReviewError, ActionReviewNotFound,
    create_action_review, list_action_reviews, list_recent_action_reviews,
)
from app.services.readiness import _company_projection, calculate_company_readiness
from app.services.stage0 import run_stage0
from app.services.approvals import (
    ACTIVE_STATES, ApprovalConflict, ApprovalInvalid, ApprovalNotFound, commit_approval_batch,
    create_approval_snapshot, list_approval_batches, list_pending_approvals,
)
from app.services.fundamental_evaluation import (
    AUTONOMOUS_RESEARCH_POLICY_VERSION, EvaluationNotEligible, EvaluationNotFound,
    current_research_detections,
    evaluate_company, evaluation_history, latest_evaluation,
    list_fundamental_queue, saved_watchlist,
)
from app.services.guidance import (
    GuidanceInvalid, GuidanceNotFound, create_guidance_claim, list_guidance_claims,
    resolve_guidance_claim,
)
from app.services.outcome_research import (
    OutcomeInvalid, OutcomeNotFound, create_outcome_observation, create_outcome_research_run,
    list_outcome_observations, list_outcome_research_runs, outcome_cohort_summary,
)
from app.services.technical_detections import detection_input_series_matches, load_rulebook
from app.schemas import (
    DailyCandleCollectionRequest, FinancialBasisRequest, InstrumentRefreshRequest,
    ApprovalCommitRequest, ApprovalSnapshotRequest, FundamentalEvaluationRequest,
    CorporateActionReviewRequest, GuidanceClaimCreateRequest,
    NSEFilingRequest, OutcomeObservationRequest, OutcomeResearchRunRequest, ReadinessCalculateRequest,
    UniverseCandleBatchRequest, UniverseSeedRequest,
)
from app.services.universe import (
    MARKET_CAP_CEILING_CRORE, MARKET_CAP_FLOOR_CRORE, eligible_company_directory,
    enqueue_universe_candle_batch, seed_universe_companies, universe_snapshot,
)
from app.services.daily_pipeline import list_daily_runs, queue_manual_daily_run
from app.services.nse_reports import MAX_ARCHIVE_BYTES, import_nse_pr_archive
from app.services.scheduler import assess_failed_job_retry, queue_failed_job_retry
from app.storage.object_store import LocalObjectStore
from app.services.vcp_screening import (
    _eligible_companies, _research_candle_admitted, _research_series_rows,
    run_autonomous_research_screen, vcp_preview_chart, vcp_screening_snapshot,
)
from app.services.exchange_calendar import latest_completed_session


router = APIRouter(prefix="/api/v1")


def _require_local_approval_request(request: Request):
    host = request.client.host if request.client else ""
    try:
        address = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        address = None
    is_loopback = bool(address and (
        address.is_loopback or getattr(address, "ipv4_mapped", None)
        and address.ipv4_mapped.is_loopback
    ))
    if not is_loopback:
        raise HTTPException(status_code=403, detail="This operation is available from localhost only")


@router.get("/approval-queue")
def get_approval_queue(
    request: Request, as_of: date | None = None, db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    return list_pending_approvals(db, as_of=as_of)


@router.post("/approval-batches/snapshot")
def snapshot_approval_batch(
    payload: ApprovalSnapshotRequest, request: Request, db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    try:
        result = create_approval_snapshot(
            db, idempotency_key=str(payload.idempotency_key), as_of=payload.as_of,
            selected_company_isins=payload.selected_company_isins,
        )
        db.commit()
        return result
    except ApprovalConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Snapshot key conflicted; refresh the pending queue") from exc


@router.post("/approval-batches/{batch_id}/commit")
def commit_approval_snapshot(
    batch_id: str, payload: ApprovalCommitRequest, request: Request,
    db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    try:
        result = commit_approval_batch(
            db, batch_id=batch_id, decision=payload.decision, confirmed=payload.confirmed,
            expected_company_count=payload.expected_company_count, reason=payload.reason,
        )
        db.commit()
        return result
    except ApprovalNotFound as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ApprovalInvalid as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ApprovalConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="A candidate was decided concurrently; refresh the queue") from exc


@router.get("/approval-batches")
def get_approval_batches(
    request: Request, limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    return list_approval_batches(db, limit=limit)


@router.get("/fundamental-evaluation/queue")
def get_fundamental_evaluation_queue(request: Request, db: Session = Depends(get_db)):
    _require_local_approval_request(request)
    return list_fundamental_queue(db)


@router.get("/fundamental-evaluation/potential-candidates")
def get_potential_trade_candidates(request: Request, db: Session = Depends(get_db)):
    _require_local_approval_request(request)
    return saved_watchlist(db)


@router.post("/companies/{isin}/fundamental-evaluations")
def run_fundamental_evaluation(
    isin: str, payload: FundamentalEvaluationRequest, request: Request,
    db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    try:
        result = evaluate_company(
            db, company_isin=isin, accounting_basis=payload.accounting_basis,
        )
        db.commit()
        return result
    except EvaluationNotFound as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except EvaluationNotEligible as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Evaluation input changed during persistence; retry") from exc


@router.get("/companies/{isin}/fundamental-evaluations")
def get_fundamental_evaluations(
    isin: str, request: Request,
    accounting_basis: Literal["standalone", "consolidated"] | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    items = evaluation_history(
        db, company_isin=company_isin, accounting_basis=accounting_basis, limit=limit,
    )
    return {"company_isin": company_isin, "total": len(items), "items": items,
            "latest": latest_evaluation(db, company_isin=company_isin, accounting_basis=accounting_basis)}


@router.post("/pipeline/daily/run-now")
def start_daily_pipeline_now(db: Session = Depends(get_db)):
    try:
        return queue_manual_daily_run(db, settings=get_settings())
    except (DataValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/pipeline/daily/runs")
def get_daily_pipeline_runs(
    limit: int = Query(default=20, ge=1, le=100), db: Session = Depends(get_db),
):
    return list_daily_runs(db, limit=limit)


@router.get("/providers/capabilities")
def get_provider_capabilities():
    return capability_report()


@router.post("/nse/reports/import")
async def import_nse_report(
    request: Request, filename: str = Query(..., min_length=11, max_length=16), db: Session = Depends(get_db),
):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in {"application/zip", "application/x-zip-compressed", "application/octet-stream"}:
        raise HTTPException(status_code=415, detail="Send the report as an application/zip request body")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_ARCHIVE_BYTES:
            raise HTTPException(status_code=413, detail="NSE report archive exceeds the 50 MB limit")
        body.extend(chunk)
    settings = get_settings()
    try:
        return import_nse_pr_archive(
            db, filename=filename, archive=bytes(body), store=LocalObjectStore(settings.data_objects_dir),
        )
    except DataValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/universe/seed")
def seed_universe(request: UniverseSeedRequest, db: Session = Depends(get_db)):
    settings = get_settings()
    try:
        return seed_universe_companies(
            db, companies=[item.model_dump() for item in request.companies],
            source=request.source, source_url=str(request.source_url), exchanges=request.exchanges,
            max_batch_size=settings.universe_max_batch_size,
            store=LocalObjectStore(settings.data_objects_dir),
        )
    except (DataValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/universe/candidates")
def get_universe_candidates(
    limit: int = Query(default=20, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    exchange: Literal["NSE", "BSE"] | None = None,
    db: Session = Depends(get_db),
):
    return universe_snapshot(db, limit=limit, offset=offset, exchange=exchange)


@router.get("/universe/eligible")
def get_eligible_universe(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    search: str = Query(default="", max_length=100),
    db: Session = Depends(get_db),
):
    return eligible_company_directory(db, limit=limit, offset=offset, search=search)


@router.get("/universe/technical-screening")
@router.get("/universe/vcp-screening")
def get_vcp_screening(
    mode: Literal["verified", "research_preview", "autonomous_research"] = "verified",
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    search: str = Query(default="", max_length=100),
    category: Literal[
        "vcp_good_fundamentals", "vcp_bad_fundamentals", "vcp_review_fundamentals",
        "pole_flag_good_fundamentals", "pole_flag_bad_fundamentals", "pole_flag_review_fundamentals",
        "fundamental_review", "provisional_patterns", "no_valid_patterns", "data_blocked",
        "technical_review",
    ] | None = None,
    db: Session = Depends(get_db),
):
    return vcp_screening_snapshot(db, mode=mode, limit=limit, offset=offset, search=search, category=category)


@router.post("/universe/autonomous-screening/run")
def run_autonomous_screening_now(
    request: Request, db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    lock_id = 0x53495249555352
    locked = False
    if db.bind.dialect.name == "postgresql":
        locked = bool(db.scalar(select(func.pg_try_advisory_lock(lock_id))))
        if not locked:
            raise HTTPException(status_code=409, detail="An autonomous screening run is already active")
    try:
        return run_autonomous_research_screen(db, batch_size=25)
    finally:
        if locked:
            db.scalar(select(func.pg_advisory_unlock(lock_id)))
            db.commit()


@router.get("/universe/vcp-screening/{isin}/preview-chart")
def get_vcp_preview_chart(
    isin: str,
    variant: str = Query(min_length=1, max_length=40),
    pattern: Literal["VCP", "BULL_FLAG"] = "VCP",
    input_series_sha256: str = Query(min_length=64, max_length=64, pattern=r"^[a-fA-F0-9]{64}$"),
    db: Session = Depends(get_db),
):
    company_isin = isin.strip().upper()
    _, eligible = _eligible_companies(db)
    if not any(item["company_isin"] == company_isin for item in eligible):
        raise HTTPException(status_code=404, detail="Eligible company not found")
    return vcp_preview_chart(
        db, company_isin=company_isin, expected_input_hash=input_series_sha256, variant=variant,
        pattern=pattern,
    )


def _candle_series_id(identity: dict) -> str:
    return sha256(canonical_json_bytes(identity)).hexdigest()


@router.get("/companies/{isin}")
def get_company_data(isin: str, db: Session = Depends(get_db)):
    company_isin = isin.strip().upper()
    company = db.get(Company, company_isin)
    if company is None:
        raise HTTPException(status_code=404, detail="Company not found")
    from app.services.exchange_calendar import latest_completed_session
    from app.services.vcp_screening import session_returns
    latest = latest_completed_session(db, exchange="NSE", segment="NSE_EQ").get("session_date")
    change = session_returns(db, [company_isin], date.fromisoformat(latest) if latest else None)
    candidate = universe_snapshot(db, limit=1, isins=[company_isin])["items"][0]
    profile_job = db.scalar(select(CollectionJob).where(
        CollectionJob.company_isin == company_isin,
        CollectionJob.operation == "collect_company_profile", CollectionJob.result_json.is_not(None),
    ).order_by(CollectionJob.updated_at.desc(), CollectionJob.id.desc()))
    profile = profile_job.result_json if profile_job else {}
    readiness = db.scalars(select(CompanyDatasetReadiness).where(
        CompanyDatasetReadiness.company_isin == company_isin,
    ).order_by(CompanyDatasetReadiness.dataset_family)).all()
    return {
        "company_isin": company_isin, "legal_name": company.legal_name,
        "daily_change_percent": change.get(company_isin), "change_session": latest,
        "created_at": company.created_at.isoformat(), "market_cap_inr": candidate["market_cap_inr"],
        "market_cap_status": candidate["market_cap_status"], "market_cap_source": candidate["market_cap_source"],
        "market_cap_report_date": candidate.get("market_cap_report_date"),
        "market_cap_last_trade_date": candidate.get("market_cap_last_trade_date"),
        "market_cap_evidence_sha256": candidate.get("market_cap_evidence_sha256"),
        "eligible": candidate["eligible"], "eligibility_reasons": candidate["rejection_reasons"],
        "listings": candidate["listings"], "readiness": [{
            "dataset_family": row.dataset_family, "state": row.state,
            "missing_periods": row.missing_periods,
            "failure_reasons": (row.observed_coverage or {}).get("failure_reasons", []),
            "calculated_at": row.calculated_at.isoformat(),
        } for row in readiness],
        "profile": {
            "source": profile.get("source"), "collected_at": profile.get("collected_at"),
            "description": profile.get("company_profile"), "sector": profile.get("sector"),
            "source_evidence_sha256": profile.get("raw_response_sha256"),
            "validation_status": profile.get("response_validation_status"),
            "sector_market_cap": profile.get("sector_market_cap_inr"),
        } if profile else None,
    }


@router.get("/companies/{isin}/market-data/candle-series")
def get_candle_series(
    isin: str, series_type: Literal["raw", "adjusted"] = "raw", db: Session = Depends(get_db),
):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    if series_type == "raw":
        groups = db.execute(select(
            MarketCandleRaw.instrument_key, MarketCandleRaw.timeframe, MarketCandleRaw.source,
            func.count(MarketCandleRaw.id), func.min(MarketCandleRaw.candle_date), func.max(MarketCandleRaw.candle_date),
        ).where(MarketCandleRaw.company_isin == company_isin).group_by(
            MarketCandleRaw.instrument_key, MarketCandleRaw.timeframe, MarketCandleRaw.source,
        ).order_by(MarketCandleRaw.source, MarketCandleRaw.instrument_key, MarketCandleRaw.timeframe)).all()
        items = [{
            "series_id": _candle_series_id({"kind": "raw", "instrument_key": key, "timeframe": timeframe, "source": source}),
            "series_type": "raw", "instrument_key": key, "timeframe": timeframe, "source": source,
            "price_basis": "provider_basis_unverified", "count": count,
            "from_date": first.isoformat(), "to_date": last.isoformat(),
        } for key, timeframe, source, count, first, last in groups]
    else:
        groups = db.execute(select(
            MarketCandleAdjusted.instrument_key, MarketCandleAdjusted.timeframe, MarketCandleAdjusted.source,
            MarketCandleAdjusted.policy_version, MarketCandleAdjusted.raw_series_input_hash,
            MarketCandleAdjusted.verification_state,
            func.count(MarketCandleAdjusted.id),
            func.min(MarketCandleAdjusted.candle_date), func.max(MarketCandleAdjusted.candle_date),
        ).where(MarketCandleAdjusted.company_isin == company_isin).group_by(
            MarketCandleAdjusted.instrument_key, MarketCandleAdjusted.timeframe,
            MarketCandleAdjusted.source, MarketCandleAdjusted.policy_version,
            MarketCandleAdjusted.raw_series_input_hash, MarketCandleAdjusted.verification_state,
        ).order_by(MarketCandleAdjusted.policy_version, MarketCandleAdjusted.source,
                   MarketCandleAdjusted.instrument_key, MarketCandleAdjusted.verification_state)).all()
        grouped = {}
        for key, timeframe, source, policy, raw_hash, verification, count, first, last in groups:
            identity = {
                "kind": "adjusted", "instrument_key": key, "timeframe": timeframe,
                "source": source, "policy_version": policy, "raw_series_input_hash": raw_hash,
            }
            series_id = _candle_series_id(identity)
            item = grouped.setdefault(series_id, {
                "series_id": series_id, "series_type": "adjusted", "instrument_key": key,
                "timeframe": timeframe, "source": source, "policy_version": policy,
                "raw_series_input_hash": raw_hash, "verification_states": [], "count": 0,
                "from_date": first.isoformat(), "to_date": last.isoformat(),
            })
            item["verification_states"].append(verification)
            item["count"] += count
            item["from_date"] = min(item["from_date"], first.isoformat())
            item["to_date"] = max(item["to_date"], last.isoformat())
        items = [{**item, "verification_states": sorted(set(item["verification_states"]))}
                 for item in grouped.values()]
    return {"company_isin": company_isin, "series_type": series_type, "items": items}


@router.get("/companies/{isin}/market-data/candles")
def get_company_candles(
    isin: str, series_id: str = Query(..., min_length=64, max_length=64),
    from_date: date | None = None, to_date: date | None = None,
    limit: int = Query(default=500, ge=1, le=1000), offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    if from_date and to_date and from_date > to_date:
        raise HTTPException(status_code=422, detail="from_date must not be after to_date")
    raw_groups = db.execute(select(
        MarketCandleRaw.instrument_key, MarketCandleRaw.timeframe, MarketCandleRaw.source,
    ).where(MarketCandleRaw.company_isin == company_isin).group_by(
        MarketCandleRaw.instrument_key, MarketCandleRaw.timeframe, MarketCandleRaw.source,
    )).all()
    raw_identity = next((
        {"instrument_key": key, "timeframe": timeframe, "source": source}
        for key, timeframe, source in raw_groups
        if _candle_series_id({"kind": "raw", "instrument_key": key, "timeframe": timeframe, "source": source}) == series_id
    ), None)
    if raw_identity is not None:
        query = select(MarketCandleRaw).where(
            MarketCandleRaw.company_isin == company_isin,
            MarketCandleRaw.instrument_key == raw_identity["instrument_key"],
            MarketCandleRaw.timeframe == raw_identity["timeframe"], MarketCandleRaw.source == raw_identity["source"],
        )
        if from_date:
            query = query.where(MarketCandleRaw.candle_date >= from_date)
        if to_date:
            query = query.where(MarketCandleRaw.candle_date <= to_date)
        total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = db.scalars(query.order_by(MarketCandleRaw.candle_date, MarketCandleRaw.id).offset(offset).limit(limit)).all()
        return {"company_isin": company_isin, "series_id": series_id, "series_type": "raw",
                "price_basis": "provider_basis_unverified", "limit": limit, "offset": offset, "total": total,
                "items": [{"date": row.candle_date.isoformat(), "open": str(row.open), "high": str(row.high),
                           "low": str(row.low), "close": str(row.close), "volume": str(row.volume),
                           "source": row.source, "payload_sha256": row.payload_hash,
                           "raw_response_sha256": row.raw_response_hash,
                           "instrument_master_sha256": row.instrument_master_snapshot_hash} for row in rows]}
    adjusted_groups = db.execute(select(
        MarketCandleAdjusted.instrument_key, MarketCandleAdjusted.timeframe, MarketCandleAdjusted.source,
        MarketCandleAdjusted.policy_version, MarketCandleAdjusted.raw_series_input_hash,
    ).where(MarketCandleAdjusted.company_isin == company_isin).group_by(
        MarketCandleAdjusted.instrument_key, MarketCandleAdjusted.timeframe,
        MarketCandleAdjusted.source, MarketCandleAdjusted.policy_version,
        MarketCandleAdjusted.raw_series_input_hash,
    )).all()
    adjusted_identity = next((
        {"instrument_key": key, "timeframe": timeframe, "source": source,
         "policy_version": policy, "raw_series_input_hash": raw_hash}
        for key, timeframe, source, policy, raw_hash in adjusted_groups
        if _candle_series_id({"kind": "adjusted", "instrument_key": key, "timeframe": timeframe,
                              "source": source, "policy_version": policy,
                              "raw_series_input_hash": raw_hash}) == series_id
    ), None)
    if adjusted_identity is None:
        raise HTTPException(status_code=404, detail="Candle series not found")
    query = select(MarketCandleAdjusted).where(
        MarketCandleAdjusted.company_isin == company_isin,
        MarketCandleAdjusted.instrument_key == adjusted_identity["instrument_key"],
        MarketCandleAdjusted.timeframe == adjusted_identity["timeframe"],
        MarketCandleAdjusted.source == adjusted_identity["source"],
        MarketCandleAdjusted.policy_version == adjusted_identity["policy_version"],
        MarketCandleAdjusted.raw_series_input_hash == adjusted_identity["raw_series_input_hash"],
    )
    if from_date:
        query = query.where(MarketCandleAdjusted.candle_date >= from_date)
    if to_date:
        query = query.where(MarketCandleAdjusted.candle_date <= to_date)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(query.order_by(MarketCandleAdjusted.candle_date, MarketCandleAdjusted.id).offset(offset).limit(limit)).all()
    return {"company_isin": company_isin, "series_id": series_id, "series_type": "adjusted",
            "source": adjusted_identity["source"], "policy_version": adjusted_identity["policy_version"],
            "price_basis": "policy_adjusted", "limit": limit, "offset": offset, "total": total,
            "verification_states": sorted({row.verification_state for row in rows}),
            "items": [{"date": row.candle_date.isoformat(), "open": str(row.open), "high": str(row.high),
                       "low": str(row.low), "close": str(row.close), "volume": str(row.volume),
                       "verification_state": row.verification_state, "series_sha256": row.series_hash,
                       "series_object_sha256": row.series_object_hash,
                       "corporate_actions_applied": row.corporate_actions_applied} for row in rows]}


@router.get("/companies/{isin}/financial-records")
def get_financial_records(
    isin: str, concept: str | None = Query(default=None, max_length=120),
    accounting_basis: Literal["standalone", "consolidated"] | None = None,
    period_type: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=100, ge=1, le=500), offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    query = select(NormalizedFinancialRecord).where(NormalizedFinancialRecord.company_isin == company_isin)
    if concept:
        query = query.where(NormalizedFinancialRecord.financial_concept == concept)
    if accounting_basis:
        query = query.where(NormalizedFinancialRecord.accounting_basis == accounting_basis)
    if period_type:
        query = query.where(NormalizedFinancialRecord.period_type == period_type)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(query.order_by(NormalizedFinancialRecord.period_end.desc(),
                                     NormalizedFinancialRecord.financial_concept,
                                     NormalizedFinancialRecord.id).offset(offset).limit(limit)).all()
    return {"company_isin": company_isin, "limit": limit, "offset": offset, "total": total,
            "items": [{"id": row.id, "financial_concept": row.financial_concept,
                       "original_concept": row.original_concept, "original_value": row.original_value_raw,
                       "original_unit": row.original_unit,
                       "canonical_value": str(row.canonical_value) if row.canonical_value is not None else None,
                       "canonical_unit": row.canonical_unit, "currency": row.currency,
                       "accounting_basis": row.accounting_basis,
                       "period_start": row.period_start.isoformat() if row.period_start else None,
                       "period_end": row.period_end.isoformat(), "period_type": row.period_type,
                       "validation_state": row.validation_state, "validation_issues": row.validation_issues,
                       "source": row.source, "source_document_id": row.source_document_id,
                       "source_evidence_sha256": row.source_evidence_hash,
                       "source_available_at": row.source_available_at.isoformat(),
                       "source_publication_date": row.source_publication_date.isoformat() if row.source_publication_date else None,
                       "revision_identity": row.revision_identity, "source_ref": row.source_ref,
                       "source_dimensions": row.source_dimensions} for row in rows]}


@router.get("/companies/{isin}/shareholdings")
def get_company_shareholdings(
    isin: str, limit: int = Query(default=100, ge=1, le=500), offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    jobs = db.scalars(select(CollectionJob).where(
        CollectionJob.company_isin == company_isin,
        CollectionJob.operation == "collect_share_holdings", CollectionJob.result_json.is_not(None),
        CollectionJob.status.in_(("completed", "completed_with_issues")),
    ).order_by(CollectionJob.updated_at.desc(), CollectionJob.id.desc())).all()
    job = jobs[0] if jobs else None
    filings = db.scalars(select(NormalizedFinancialRecord).where(
        NormalizedFinancialRecord.company_isin == company_isin,
        NormalizedFinancialRecord.accounting_basis == "ownership",
        NormalizedFinancialRecord.financial_concept == "ownership_percentage",
        NormalizedFinancialRecord.validation_state == "normalized",
        NormalizedFinancialRecord.canonical_unit == "percent",
    ).order_by(NormalizedFinancialRecord.period_end.desc(), NormalizedFinancialRecord.id)).all()
    if job is None and not filings:
        return {"company_isin": company_isin, "status": "unavailable", "items": [], "total": 0,
                "limit": limit, "offset": offset}
    result = (job.result_json or {}) if job else {}
    history = {}
    for collected in jobs:
        snapshot = collected.result_json
        digest = snapshot.get("raw_response_sha256")
        categories = snapshot.get("category_values")
        if categories is None and digest:
            categories = _shareholding_values(LocalObjectStore(get_settings().data_objects_dir).read_bytes(digest))
        for category in categories or []:
            for period in category.get("periods", []):
                key = category["category"], period["period"]
                history.setdefault(key, {"category": key[0], **period, "source": collected.source,
                                         "source_evidence_sha256": digest})
    entries = list(history.values())
    entries.extend({"category": row.original_concept, "period": row.period_end.isoformat(),
                    "value": float(row.canonical_value), "source": row.source,
                    "source_evidence_sha256": row.source_evidence_hash, "source_reference": row.source_ref}
                   for row in filings if row.canonical_value is not None)
    return {"company_isin": company_isin, "status": job.status if job else "parsed",
            "source": "multiple" if filings and job else job.source if job else "official_filings",
            "collected_at": job.updated_at.isoformat() if job else None,
            "source_evidence_sha256": result.get("raw_response_sha256"),
            "validation_status": result.get("response_validation_status"),
            "validation_issues": result.get("response_validation_issues", []),
            "value_unit": result.get("value_unit", "percent"),
            "limit": limit, "offset": offset, "total": len(entries), "items": entries[offset:offset + limit]}


@router.get("/companies/{isin}/corporate-actions")
def get_company_corporate_actions(
    isin: str, limit: int = Query(default=100, ge=1, le=500), offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    query = select(CorporateAction).where(CorporateAction.company_isin == company_isin)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(query.order_by(CorporateAction.ex_date.desc().nullslast(), CorporateAction.id.desc())
                      .offset(offset).limit(limit)).all()
    return {"company_isin": company_isin, "limit": limit, "offset": offset, "total": total,
            "items": [{"event_fingerprint": row.event_fingerprint, "source": row.source,
                       "raw_event_type": row.raw_event_type, "event_type": row.event_type,
                       "ex_date": row.ex_date.isoformat() if row.ex_date else None,
                       "announcement_date": row.announcement_date.isoformat() if row.announcement_date else None,
                       "record_date": row.record_date.isoformat() if row.record_date else None,
                       "ratio_raw": row.ratio_raw,
                       "normalized_share_multiplier": str(row.normalized_share_multiplier)
                       if row.normalized_share_multiplier is not None else None,
                       "verification_state": effective_action_verification_state(row),
                       "recorded_verification_state": row.verification_state,
                       "evidence_sha256": row.evidence_object_hash,
                       "independent_evidence_sha256": row.independent_evidence_object_hash,
                       "raw_event": row.raw_event, "fetched_at": row.fetched_at.isoformat()} for row in rows]}


@router.get("/corporate-actions/{corporate_action_id}/reviews")
def get_corporate_action_reviews(
    corporate_action_id: int, request: Request, db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    try:
        return {"items": list_action_reviews(db, corporate_action_id)}
    except ActionReviewNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/corporate-action-reviews")
def get_recent_corporate_action_reviews(
    request: Request, limit: int = Query(default=50, ge=1, le=200), db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    return {"items": list_recent_action_reviews(db, limit=limit)}


@router.post("/corporate-actions/{corporate_action_id}/reviews")
async def post_corporate_action_review(
    corporate_action_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    encoded_metadata = request.headers.get("x-review-metadata", "")
    if len(encoded_metadata) > 8192:
        raise HTTPException(status_code=422, detail="Review metadata is invalid")
    try:
        metadata = CorporateActionReviewRequest.model_validate_json(
            base64.b64decode(encoded_metadata, validate=True),
        )
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise HTTPException(status_code=422, detail="Review metadata is invalid") from None
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in {"application/pdf", "text/plain", "text/html", "application/xhtml+xml"}:
        raise HTTPException(status_code=415, detail="Attach PDF, plain text, or HTML source evidence")
    try:
        declared_size = int(request.headers.get("content-length", "0"))
    except ValueError:
        declared_size = 0
    if declared_size > MAX_EVIDENCE_BYTES:
        raise HTTPException(status_code=413, detail="Corporate-action evidence exceeds the 5 MiB limit")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_EVIDENCE_BYTES:
            raise HTTPException(status_code=413, detail="Corporate-action evidence exceeds the 5 MiB limit")
        body.extend(chunk)
    evidence = bytes(body)
    if content_type == "application/pdf" and not evidence.startswith(b"%PDF-"):
        raise HTTPException(status_code=415, detail="The uploaded evidence does not match PDF content")
    if content_type != "application/pdf":
        try:
            evidence.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise HTTPException(status_code=415, detail="Text and HTML evidence must be UTF-8") from exc
    try:
        result = create_action_review(
            db, LocalObjectStore(get_settings().data_objects_dir),
            corporate_action_id=corporate_action_id, decision=metadata.decision, confirmed=metadata.confirmed,
            reason=metadata.reason, source_kind=metadata.source_kind, source_title=metadata.source_title,
            source_reference=metadata.source_reference, published_date=metadata.published_date,
            content_type=content_type, evidence=evidence, share_multiplier=metadata.share_multiplier,
            ratio_convention=metadata.ratio_convention,
        )
        db.commit()
        return result
    except ActionReviewNotFound as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ActionReviewError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Review conflicted with another submission; refresh history") from exc


@router.get("/companies/{isin}/nse-report-rows")
def get_company_nse_report_rows(
    isin: str, family: Literal["market_cap", "daily_price", "corporate_action"],
    from_date: date | None = None, to_date: date | None = None,
    limit: int = Query(default=100, ge=1, le=500), offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    if from_date and to_date and from_date > to_date:
        raise HTTPException(status_code=422, detail="from_date must not be after to_date")
    query = select(NSEReportRow).where(
        NSEReportRow.company_isin == company_isin, NSEReportRow.family == family,
    )
    if from_date:
        query = query.where(NSEReportRow.report_date >= from_date)
    if to_date:
        query = query.where(NSEReportRow.report_date <= to_date)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(query.order_by(NSEReportRow.report_date.desc(), NSEReportRow.id.desc())
                      .offset(offset).limit(limit)).all()
    return {"company_isin": company_isin, "source": "nse_pr_report", "family": family,
            "limit": limit, "offset": offset, "total": total,
            "items": [{"report_date": row.report_date.isoformat(), "archive_sha256": row.archive_sha256,
                       "row_sha256": row.row_sha256, "symbol": row.symbol, "series": row.series,
                       "mapping_status": row.mapping_status, "row_payload": row.row_payload} for row in rows]}


@router.post("/universe/daily-candles/collect")
def start_universe_candle_batch(
    request: UniverseCandleBatchRequest, db: Session = Depends(get_db),
):
    try:
        return enqueue_universe_candle_batch(
            db, company_isins=request.company_isins, exchange=request.exchange,
            from_date=request.from_date, to_date=request.to_date,
            max_batch_size=get_settings().universe_max_batch_size,
        )
    except (DataValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/health")
def health(db: Session = Depends(get_db)):
    settings = get_settings()
    observed_at = datetime.now(timezone.utc)
    try:
        db.execute(text("SELECT 1")).scalar_one()
        database = {"status": "connected", "query": "SELECT 1 passed", "observed_at": observed_at.isoformat()}
    except Exception as exc:
        db.rollback()
        database = {"status": "failed", "error_class": type(exc).__name__,
                    "observed_at": observed_at.isoformat()}
    worker = {"status": "not_observed", "heartbeat_at": None, "active_process_count": 0, "workers": []}
    latest_report = None
    latest_candle = None
    if database["status"] == "connected":
        try:
            rows = db.scalars(select(WorkerHeartbeat).order_by(
                WorkerHeartbeat.heartbeat_at.desc(), WorkerHeartbeat.worker_id,
            ).limit(20)).all()
            if rows:
                stale_after = max(60, settings.daily_worker_poll_seconds * 4)
                workers = []
                for row in rows:
                    heartbeat = row.heartbeat_at.replace(tzinfo=timezone.utc) if row.heartbeat_at.tzinfo is None else row.heartbeat_at
                    age = max(0, int((observed_at - heartbeat).total_seconds()))
                    workers.append({
                        "status": "stale" if age > stale_after else row.state,
                        "state": row.state, "worker_id": row.worker_id,
                        "current_operation": row.current_operation,
                        "last_completed_operation": row.last_completed_operation,
                        "last_completed_at": row.last_completed_at.isoformat() if row.last_completed_at else None,
                        "last_error_class": row.last_error_class,
                        "heartbeat_at": row.heartbeat_at.isoformat(), "age_seconds": age,
                    })
                active_count = sum(item["status"] in {"idle", "running"} for item in workers)
                worker = {
                    **workers[0], "status": "multiple_active_workers" if active_count > 1 else workers[0]["status"],
                    "active_process_count": active_count, "workers": workers,
                }
        except Exception:
            db.rollback()
            worker = {"status": "not_observed", "heartbeat_at": None, "active_process_count": 0, "workers": []}
        try:
            row = db.scalar(select(NSEReportImport).order_by(
                NSEReportImport.report_date.desc(), NSEReportImport.imported_at.desc(),
            ).limit(1))
            if row:
                latest_report = {"status": row.status, "report_date": row.report_date.isoformat(),
                                 "imported_at": row.imported_at.isoformat()}
        except Exception:
            db.rollback()
        try:
            latest = db.scalar(select(func.max(MarketCandleRaw.candle_date)))
            latest_candle = latest.isoformat() if latest else None
        except Exception:
            db.rollback()
    disk = shutil.disk_usage(settings.data_objects_dir if settings.data_objects_dir.exists() else Path.cwd())
    token_configured = bool(settings.upstox_access_token and settings.upstox_access_token.get_secret_value())
    return {
        "status": "ok" if database["status"] == "connected" else "degraded",
        "observed_at": observed_at.isoformat(),
        "services": {
            "fastapi": {"status": "connected", "observed_at": observed_at.isoformat()},
            "postgresql": database,
            "upstox_configuration": {"status": "configured" if token_configured else "missing",
                                     "observed_at": observed_at.isoformat()},
            "upstox_authenticated_request": {"status": "not_checked",
                                             "reason": "No provider request was issued by this health check."},
            "collection_worker": worker,
            "nse_market_cap_report": latest_report or {"status": "not_imported"},
            "latest_raw_candle_date": latest_candle,
            "storage_capacity": {"total_bytes": disk.total, "used_bytes": disk.used, "free_bytes": disk.free},
        },
    }


@router.get("/operations/summary")
def get_operations_summary(db: Session = Depends(get_db)):
    job_status = db.execute(select(CollectionJob.status, func.count()).group_by(CollectionJob.status)).all()
    readiness = db.execute(select(
        CompanyDatasetReadiness.dataset_family, CompanyDatasetReadiness.state, func.count(),
    ).group_by(CompanyDatasetReadiness.dataset_family, CompanyDatasetReadiness.state)
     .order_by(CompanyDatasetReadiness.dataset_family, CompanyDatasetReadiness.state)).all()
    effective_action_state = case(
        (CorporateAction.event_type == "cash_dividend", "not_applicable"),
        (and_(CorporateAction.source == "upstox",
              CorporateAction.verification_state.in_(("verified", "recognized")),
              CorporateAction.independent_evidence_object_hash.is_(None)), "needs_review"),
        else_=CorporateAction.verification_state,
    )
    action_states = db.execute(select(effective_action_state, func.count()).group_by(
        effective_action_state,
    )).all()
    action_review = db.execute(select(CorporateAction, Company.legal_name).join(
        Company, Company.isin == CorporateAction.company_isin,
    ).where(effective_action_state == "needs_review").order_by(
        CorporateAction.ex_date.desc().nullslast(), CorporateAction.id.desc(),
    ).limit(100)).all()
    jobs = db.execute(select(CollectionJob, Company.legal_name).join(
        Company, Company.isin == CollectionJob.company_isin,
    ).order_by(CollectionJob.updated_at.desc(), CollectionJob.id.desc()).limit(25)).all()
    imports = db.scalars(select(NSEReportImport).order_by(
        NSEReportImport.report_date.desc(), NSEReportImport.imported_at.desc(),
    ).limit(10)).all()
    report_families = db.execute(select(NSEReportRow.family, func.count()).group_by(
        NSEReportRow.family,
    ).order_by(NSEReportRow.family)).all()
    return {
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "job_counts_by_status": {status: count for status, count in job_status},
        "recent_jobs": [{
            "id": row.id, "company_isin": row.company_isin, "company_name": name,
            "source": row.source, "operation": row.operation, "status": row.status,
            "attempts": row.attempts, "error_code": row.error_code,
            "retry": assess_failed_job_retry(db, row),
            "updated_at": row.updated_at.isoformat(),
        } for row, name in jobs],
        "readiness_counts": [{"dataset_family": family, "state": state, "count": count}
                             for family, state, count in readiness],
        "corporate_action_counts_by_state": {state: count for state, count in action_states},
        "corporate_actions_for_review": [{
            "id": row.id, "event_fingerprint": row.event_fingerprint,
            "company_isin": row.company_isin, "company_name": name,
            "event_type": row.event_type, "ex_date": row.ex_date.isoformat() if row.ex_date else None,
            "source": row.source, "verification_state": effective_action_verification_state(row),
            "recorded_verification_state": row.verification_state,
            "evidence_sha256": row.evidence_object_hash,
            "ratio_raw": row.ratio_raw,
            "normalized_share_multiplier": str(row.normalized_share_multiplier)
            if row.normalized_share_multiplier is not None else None,
            "independently_reviewed": bool(row.independent_evidence_object_hash),
        } for row, name in action_review],
        "report_row_counts_by_family": {family: count for family, count in report_families},
        "report_imports": [{
            "report_date": row.report_date.isoformat(), "filename": row.filename,
            "archive_sha256": row.archive_sha256, "status": row.status,
            "family_counts": row.family_counts, "issue_count": len(row.import_issues or []),
            "imported_at": row.imported_at.isoformat(),
        } for row in imports],
    }


@router.get("/settings/status")
def get_settings_status():
    settings = get_settings()
    vcp_spec, vcp_hash = load_rulebook("VCP")
    flag_spec, flag_hash = load_rulebook("BULL_FLAG")
    disk = shutil.disk_usage(settings.data_objects_dir if settings.data_objects_dir.exists() else Path.cwd())
    token_configured = bool(settings.upstox_access_token and settings.upstox_access_token.get_secret_value())
    return {
        "editable": False,
        "research_mode": "autonomous_research_v1",
        "research_qualification_enabled": True,
        "production_qualification_enabled": False,
        "fundamental_policy_version": "fundamental_autonomous_v1_2026_11",
        "historical_price_basis": "provider_supplied_methodology_unspecified",
        "market_cap_threshold_crore": str(MARKET_CAP_FLOOR_CRORE),
        "market_cap_floor_crore": str(MARKET_CAP_FLOOR_CRORE),
        "market_cap_ceiling_crore": str(MARKET_CAP_CEILING_CRORE),
        "market_cap_rule": "strictly_greater_than_floor_and_less_than_ceiling",
        "technical_rulebooks": {
            "VCP": {"version": vcp_spec["version"], "sha256": vcp_hash},
            "BULL_FLAG": {"version": flag_spec["version"], "sha256": flag_hash},
        },
        "financial_reporting_period_policy": "fundamental_autonomous_v1_2026_11. A decisive mandatory failure yields weak fundamentals. Remaining mandatory gaps require review.",
        "collection_schedule": {"enabled": settings.daily_collection_enabled,
                                 "time": settings.daily_collection_time,
                                 "timezone": settings.daily_collection_timezone,
                                 "worker_poll_seconds": settings.daily_worker_poll_seconds},
        "upstox_configuration": "configured" if token_configured else "missing",
        "storage": {"free_bytes": disk.free, "total_bytes": disk.total,
                    "configured_limit_bytes": None},
        "locked_settings": ["market_cap_floor_crore", "market_cap_ceiling_crore", "technical_rulebooks",
                            "financial_reporting_period_policy", "research_mode"],
    }


@router.get("/dashboard/summary")
def get_dashboard_summary(db: Session = Depends(get_db)):
    company_count = db.scalar(select(func.count()).select_from(Company)) or 0
    _, eligible_companies = _eligible_companies(db)
    eligible_isins = [item["company_isin"] for item in eligible_companies]
    price_history_count = db.scalar(select(func.count()).select_from(Company).where(
        Company.isin.in_(eligible_isins),
        select(1).where(MarketCandleRaw.company_isin == Company.isin,
                        MarketCandleRaw.timeframe == "1D").exists(),
    )) if eligible_isins else 0
    ready_company_count = db.scalar(select(func.count(func.distinct(CompanyDatasetReadiness.company_isin))).where(
        CompanyDatasetReadiness.company_isin.in_(eligible_isins),
        CompanyDatasetReadiness.dataset_family == "market_candles_adjusted",
        CompanyDatasetReadiness.state == "ready",
    )) if eligible_isins else 0
    readiness_warning_count = db.scalar(select(func.count()).select_from(CompanyDatasetReadiness).where(
        CompanyDatasetReadiness.state != "ready",
    )) or 0
    scanned_company_count = db.scalar(select(func.count(func.distinct(TechnicalPatternResult.company_isin))).where(
        TechnicalPatternResult.timeframe == "1D",
        TechnicalPatternResult.evidence["autonomous_research"]["policy_version"].as_string() == AUTONOMOUS_RESEARCH_POLICY_VERSION,
    ))
    discoveries = current_research_detections(db)
    pending = list_pending_approvals(db)
    potential = saved_watchlist(db)
    company_names = {row.isin: row.legal_name for row in db.scalars(select(Company)).all()}
    recent = sorted(discoveries, key=lambda row: (row["as_of"], row["identity_sha256"]), reverse=True)[:10]
    calendar = latest_completed_session(db, exchange="NSE", segment="NSE_EQ")
    latest_session = calendar.get("session_date")
    fundamentals = db.execute(select(FundamentalEvaluation.company_isin, FundamentalEvaluation.status).where(
        FundamentalEvaluation.company_isin.in_(eligible_isins),
    ).order_by(FundamentalEvaluation.created_at.desc())).all() if eligible_isins else []
    latest_fundamentals = {}
    for row in fundamentals:
        latest_fundamentals.setdefault(row.company_isin, row)
    detection_ids_by_company = {}
    for row in discoveries:
        detection_ids_by_company.setdefault(row["company_isin"], set()).add(row["identity_sha256"])
    return {
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "market_context": {"status": "unavailable", "reason": "No approved stored index series is available."},
        "counts": {
            "registered_companies": company_count, "eligible_nse_companies": len(eligible_isins),
            "data_ready_companies": ready_company_count or 0, "price_history_companies": price_history_count or 0,
            "companies_with_stored_detector_results": scanned_company_count,
            "vcp_discoveries": sum(row["pattern"] == "VCP" for row in discoveries),
            "bull_flag_discoveries": sum(row["pattern"] == "BULL_FLAG" for row in discoveries),
            "technical_candidate_companies": len(detection_ids_by_company),
            "fundamentally_evaluated_companies": len(latest_fundamentals),
            "strong_fundamentals": sum(row.status == "strong_fundamentals" for row in latest_fundamentals.values()),
            "weak_fundamentals": sum(row.status == "weak_fundamentals" for row in latest_fundamentals.values()),
            "fundamental_review": sum(row.status == "needs_review" for row in latest_fundamentals.values()),
            "next_session_watchlist": len(potential.get("items", [])),
            "latest_completed_session": latest_session,
            "latest_detected_candle_date": max((row["as_of"] for row in discoveries), default=None),
            "optional_detection_review_companies": pending["total_companies"],
            "fundamental_qualified": sum(row.status == "strong_fundamentals" for row in latest_fundamentals.values()),
            "readiness_warning_rows": readiness_warning_count,
        },
        "workflow": {"production_qualification_enabled": False, "research_qualification_enabled": True,
                     "potential_candidate_qualification_enabled": potential.get("qualification_enabled", False),
                     "potential_candidate_blockers": potential.get("blocked_by", [])},
        "watchlist": potential,
        "recent_discoveries": [{
            "company_isin": row["company_isin"], "company_name": company_names.get(row["company_isin"]),
            "pattern": row["pattern"], "variant": row["variant"], "timeframe": row["timeframe"],
            "as_of": row["as_of"], "state": row["state"],
            "identity_sha256": row["identity_sha256"],
        } for row in recent],
        "latest_daily_runs": list_daily_runs(db, limit=5),
        "latest_outcome_runs": list_outcome_research_runs(db, limit=5)["items"],
    }


@router.post("/stage0/run")
async def start_phase0(db: Session = Depends(get_db)):
    return stable_json_value(await run_stage0(db))


@router.post("/filings/nse/collect")
def start_nse_filing(request: NSEFilingRequest, db: Session = Depends(get_db)):
    adapter = create_adapter("filing", "nse")
    try:
        candidate = adapter.discover(NSEListingEntry(**request.model_dump()))
    except DataValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    result = enqueue_nse_filing(db, candidate)
    return result.__dict__


@router.post("/companies/{isin}/instruments/refresh")
def start_instrument_refresh(isin: str, request: InstrumentRefreshRequest, db: Session = Depends(get_db)):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    try:
        return enqueue_instrument_refresh(
            db, company_isin=company_isin, exchanges=request.exchanges,
        )
    except DataValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/companies/{isin}/market-data/daily-candles/collect")
def start_daily_candle_collection(
    isin: str, request: DailyCandleCollectionRequest, db: Session = Depends(get_db),
):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    try:
        return enqueue_daily_candle_collection(
            db, company_isin=company_isin, exchange=request.exchange,
            from_date=request.from_date, to_date=request.to_date,
        )
    except DataValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/companies/{isin}/market-data/corporate-actions/collect")
def start_corporate_action_collection(isin: str, db: Session = Depends(get_db)):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    try:
        return enqueue_corporate_action_collection(db, company_isin=company_isin)
    except DataValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/companies/{isin}/financials/income-statement/collect")
def start_income_statement_collection(
    isin: str, request: FinancialBasisRequest, db: Session = Depends(get_db),
):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    try:
        return enqueue_quarterly_income_statement(
            db, company_isin=company_isin, accounting_basis=request.accounting_basis,
        )
    except DataValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/companies/{isin}/financials/income-statement/annual/collect")
def start_annual_income_statement_collection(
    isin: str, request: FinancialBasisRequest, db: Session = Depends(get_db),
):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    try:
        return enqueue_annual_income_statement(
            db, company_isin=company_isin, accounting_basis=request.accounting_basis,
        )
    except DataValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/companies/{isin}/company-profile/collect")
def start_company_profile_collection(isin: str, db: Session = Depends(get_db)):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    try:
        return enqueue_company_profile(db, company_isin=company_isin)
    except DataValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/companies/{isin}/financials/cash-flow/collect")
def start_cash_flow_collection(isin: str, request: FinancialBasisRequest, db: Session = Depends(get_db)):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    try:
        return enqueue_cash_flow(db, company_isin=company_isin, accounting_basis=request.accounting_basis)
    except DataValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/companies/{isin}/financials/balance-sheet/collect")
def start_balance_sheet_collection(isin: str, request: FinancialBasisRequest, db: Session = Depends(get_db)):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    try:
        return enqueue_balance_sheet(db, company_isin=company_isin, accounting_basis=request.accounting_basis)
    except DataValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/companies/{isin}/financials/share-holdings/collect")
def start_share_holdings_collection(isin: str, db: Session = Depends(get_db)):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    try:
        return enqueue_share_holdings(db, company_isin=company_isin)
    except DataValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/jobs/{job_id}")
def get_job(job_id: str, db: Session = Depends(get_db)):
    job = db.get(CollectionJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    fetch_events = db.scalars(select(FetchEvent).where(
        FetchEvent.job_id == job_id,
    ).order_by(FetchEvent.attempted_at, FetchEvent.id)).all()
    return {
        "id": job.id,
        "status": job.status,
        "source": job.source,
        "adapter_family": job.adapter_family,
        "company_isin": job.company_isin,
        "operation": job.operation,
        "requested_from_date": job.requested_from_date.isoformat(),
        "requested_to_date": job.requested_to_date.isoformat(),
        "latest_returned_candle_date": job.latest_returned_candle_date.isoformat() if job.latest_returned_candle_date else None,
        "attempts": job.attempts,
        "created_at": job.created_at.isoformat(),
        "updated_at": job.updated_at.isoformat(),
        "output_refs": job.output_refs,
        "result": job.result_json,
        "fetch_events": [{
            "operation": event.operation,
            "attempt_no": event.attempt_no,
            "outcome": event.outcome,
            "http_status": event.http_status,
            "duration_ms": event.duration_ms,
            "response_sha256": event.response_sha256,
            "body_snippet_sha256": event.body_snippet_sha256,
            "response_object_hash": event.response_object_hash,
            "error_class": event.error_class,
            "egress_profile_id": event.egress_profile_id,
            "attempted_at": event.attempted_at.isoformat(),
        } for event in fetch_events],
        "error_code": job.error_code,
        "error_message": job.error_message,
    }


@router.post("/jobs/{job_id}/retry")
def retry_collection_job(job_id: str, request: Request, db: Session = Depends(get_db)):
    _require_local_approval_request(request)
    result = queue_failed_job_retry(db, job_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return result


@router.get("/companies/{isin}/collection-jobs")
def get_company_collection_jobs(
    isin: str, limit: int = Query(default=100, ge=1, le=500), offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    query = select(CollectionJob).where(CollectionJob.company_isin == company_isin)
    total = db.scalar(select(func.count()).select_from(CollectionJob).where(
        CollectionJob.company_isin == company_isin,
    )) or 0
    rows = db.scalars(query.order_by(
        CollectionJob.updated_at.desc(), CollectionJob.id.desc(),
    ).offset(offset).limit(limit)).all()
    return {
        "company_isin": company_isin, "limit": limit, "offset": offset, "total": total,
        "items": [{
            "id": job.id, "source": job.source, "adapter_family": job.adapter_family,
            "operation": job.operation, "scope": job.scope,
            "requested_from_date": job.requested_from_date.isoformat(),
            "requested_to_date": job.requested_to_date.isoformat(),
            "latest_returned_candle_date": job.latest_returned_candle_date.isoformat()
            if job.latest_returned_candle_date else None,
            "attempts": job.attempts, "status": job.status, "output_refs": job.output_refs,
            "error_code": job.error_code, "created_at": job.created_at.isoformat(),
            "updated_at": job.updated_at.isoformat(),
        } for job in rows],
    }


@router.get("/companies/{isin}/readiness")
def get_readiness(isin: str, db: Session = Depends(get_db)):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    rows = db.scalars(select(CompanyDatasetReadiness).where(
        CompanyDatasetReadiness.company_isin == company_isin
    ).order_by(CompanyDatasetReadiness.dataset_family)).all()
    return [{
        "dataset_family": row.dataset_family,
        "state": row.state,
        "missing_periods": row.missing_periods,
        "requirement_policy_version": row.requirement_policy_version,
        "observed_coverage": row.observed_coverage,
        "failure_reasons": (row.observed_coverage or {}).get("failure_reasons", []),
        "calculated_at": row.calculated_at.isoformat(),
    } for row in rows]


@router.post("/companies/{isin}/readiness/recalculate")
def recalculate_readiness(
    isin: str, request: ReadinessCalculateRequest, db: Session = Depends(get_db),
):
    try:
        result = calculate_company_readiness(
            db, company_isin=isin, **request.model_dump(exclude={"policy_version"}),
            policy_version=request.policy_version,
        )
    except ValueError as exc:
        if str(exc) == "company not found":
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return result


@router.get("/companies/{isin}/readiness/summary")
def get_readiness_summary(isin: str, db: Session = Depends(get_db)):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    rows = db.scalars(select(CompanyDatasetReadiness).where(
        CompanyDatasetReadiness.company_isin == company_isin,
    ).order_by(CompanyDatasetReadiness.dataset_family)).all()
    result_rows = [{
        "dataset_family": row.dataset_family, "state": row.state,
        "requirement_policy_version": row.requirement_policy_version,
        "observed_coverage": row.observed_coverage,
    } for row in rows]
    return {"company_isin": company_isin, **_company_projection(result_rows)}


@router.get("/companies/{isin}/readiness/{dataset_family}")
def get_dataset_readiness(isin: str, dataset_family: str, db: Session = Depends(get_db)):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    row = db.scalar(select(CompanyDatasetReadiness).where(
        CompanyDatasetReadiness.company_isin == company_isin,
        CompanyDatasetReadiness.dataset_family == dataset_family,
    ))
    if row is None:
        raise HTTPException(status_code=404, detail="Dataset readiness not found")
    return {
        "dataset_family": row.dataset_family, "state": row.state,
        "missing_periods": row.missing_periods,
        "requirement_policy_version": row.requirement_policy_version,
        "observed_coverage": row.observed_coverage,
        "failure_reasons": (row.observed_coverage or {}).get("failure_reasons", []),
        "calculated_at": row.calculated_at.isoformat(),
    }


@router.get("/technical-detections")
def get_technical_detection_results(
    pattern: Literal["VCP", "BULL_FLAG"] | None = None,
    state: str | None = Query(default=None, min_length=1, max_length=40),
    timeframe: Literal["1D", "1W"] | None = None,
    exchange: Literal["NSE", "BSE"] | None = None,
    readiness: Literal["ready", "blocked"] | None = None,
    search: str | None = Query(default=None, min_length=1, max_length=100),
    limit: int = Query(default=100, ge=1, le=500), offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    statement = select(TechnicalPatternResult, Company.legal_name).join(
        Company, Company.isin == TechnicalPatternResult.company_isin,
    )
    if pattern:
        statement = statement.where(TechnicalPatternResult.pattern == pattern)
    if state:
        statement = statement.where(TechnicalPatternResult.state == state.upper())
    if timeframe:
        statement = statement.where(TechnicalPatternResult.timeframe == timeframe)
    if exchange:
        statement = statement.where(TechnicalPatternResult.company_isin.in_(select(Instrument.company_isin).where(
            Instrument.exchange == exchange, Instrument.active_in_latest_master.is_(True),
        )))
    if readiness:
        ready_company = select(CompanyDatasetReadiness.company_isin).where(
            CompanyDatasetReadiness.dataset_family == "market_candles_adjusted",
            CompanyDatasetReadiness.state == "ready",
        )
        statement = statement.where(
            TechnicalPatternResult.company_isin.in_(ready_company)
            if readiness == "ready"
            else TechnicalPatternResult.company_isin.not_in(ready_company)
        )
    if search:
        needle = f"%{search.strip()}%"
        statement = statement.where(or_(
            Company.legal_name.ilike(needle), TechnicalPatternResult.company_isin.ilike(needle),
        ))
    total = db.scalar(select(func.count()).select_from(statement.subquery())) or 0
    rows = db.execute(statement.order_by(
        TechnicalPatternResult.as_of.desc(), TechnicalPatternResult.detected_at.desc(),
        TechnicalPatternResult.company_isin, TechnicalPatternResult.pattern,
        TechnicalPatternResult.variant,
    ).offset(offset).limit(limit)).all()
    return {"total": total, "limit": limit, "offset": offset, "items": [{
        "identity_sha256": row.identity_sha256, "company_isin": row.company_isin,
        "company_name": name, "pattern": row.pattern, "variant": row.variant,
        "timeframe": row.timeframe, "as_of": row.as_of.isoformat(), "state": row.state,
        "rulebook_version": row.rulebook_version, "rulebook_sha256": row.rulebook_sha256,
        "input_series_sha256": row.input_series_sha256,
        "pivot_known_at": row.pivot_known_at.isoformat() if row.pivot_known_at else None,
        "detected_at": row.detected_at.isoformat(), "evidence": row.evidence,
        "production_qualification_enabled": row.production_qualification_enabled,
    } for row, name in rows]}


@router.get("/technical-detections/{identity_sha256}/chart-evidence")
def get_technical_detection_chart_evidence(identity_sha256: str, db: Session = Depends(get_db)):
    detection = db.scalar(select(TechnicalPatternResult).where(
        TechnicalPatternResult.identity_sha256 == identity_sha256,
    ))
    if detection is None:
        raise HTTPException(status_code=404, detail="Technical detection not found")
    evidence = detection.evidence or {}
    expected_count = evidence.get("input_bars")
    base = {
        "identity_sha256": detection.identity_sha256,
        "company_isin": detection.company_isin,
        "as_of": detection.as_of.isoformat(),
        "input_series_sha256": detection.input_series_sha256,
        "evidence": evidence,
        "price_basis": "policy_adjusted",
    }
    if not isinstance(expected_count, int) or isinstance(expected_count, bool) or expected_count < 1:
        return {**base, "matched": False, "reason": "detection_has_no_eligible_adjusted_input", "candles": []}
    research = evidence.get("autonomous_research", {})
    if research.get("policy_version") == AUTONOMOUS_RESEARCH_POLICY_VERSION:
        supplemental = research.get("supplemental_candles", [])
        query = select(MarketCandleRaw).where(
            MarketCandleRaw.company_isin == detection.company_isin,
            MarketCandleRaw.timeframe == detection.timeframe,
            MarketCandleRaw.candle_date <= detection.as_of,
            MarketCandleRaw.source == "nse_udiff" if research.get("price_basis") == "nse_udiff_as_published" else
            _research_candle_admitted() if supplemental else MarketCandleRaw.source == "upstox",
        )
        if research.get("instrument_key"):
            query = query.where(MarketCandleRaw.instrument_key == research["instrument_key"])
        query = query.order_by(MarketCandleRaw.candle_date, MarketCandleRaw.candle_timestamp)
        rows = _research_series_rows(db.scalars(query).all(), supplemental)[-expected_count:]
        matched, reasons = detection_input_series_matches(
            rows, expected_count=expected_count, expected_sha256=detection.input_series_sha256,
        )
        basis = research.get("price_basis", "provider_supplied_methodology_unspecified")
        return {
            **base, "price_basis": basis,
            "matched": matched, "reason": None if matched else "; ".join(reasons),
            "verification_states": [basis],
            "candles": ([{
                "date": row.candle_date.isoformat(), "open": str(row.open), "high": str(row.high),
                "low": str(row.low), "close": str(row.close), "volume": str(row.volume), "source": row.source,
            } for row in rows] if matched else []),
        }
    rows = db.scalars(select(MarketCandleAdjusted).where(
        MarketCandleAdjusted.company_isin == detection.company_isin,
        MarketCandleAdjusted.timeframe == detection.timeframe,
        MarketCandleAdjusted.candle_date <= detection.as_of,
    ).order_by(MarketCandleAdjusted.candle_date.desc(),
               MarketCandleAdjusted.candle_timestamp.desc()).limit(expected_count)).all()
    rows.reverse()
    matched, mismatch_reasons = detection_input_series_matches(
        rows, expected_count=expected_count, expected_sha256=detection.input_series_sha256,
    )
    verification_states = sorted({row.verification_state for row in rows})
    if matched and verification_states != ["verified"]:
        matched = False
        mismatch_reasons = ["adjusted_series_verification_not_ready"]
    return {
        **base,
        "matched": matched,
        "reason": None if matched else "; ".join(mismatch_reasons),
        "verification_states": verification_states,
        "candles": ([{
            "date": row.candle_date.isoformat(), "open": str(row.open), "high": str(row.high),
            "low": str(row.low), "close": str(row.close), "volume": str(row.volume),
        } for row in rows] if matched else []),
    }


@router.get("/companies/{isin}/technical-detections")
def get_technical_detections(
    isin: str, pattern: Literal["VCP", "BULL_FLAG"] | None = None,
    limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    statement = select(TechnicalPatternResult).where(
        TechnicalPatternResult.company_isin == company_isin,
    )
    if pattern:
        statement = statement.where(TechnicalPatternResult.pattern == pattern)
    total = db.scalar(select(func.count()).select_from(statement.subquery())) or 0
    rows = db.scalars(statement.order_by(
        TechnicalPatternResult.as_of.desc(), TechnicalPatternResult.detected_at.desc(),
        TechnicalPatternResult.pattern, TechnicalPatternResult.variant,
    ).offset(offset).limit(limit)).all()
    return {
        "company_isin": company_isin, "limit": limit, "offset": offset, "total": total,
        "items": [{
            "identity_sha256": row.identity_sha256, "pattern": row.pattern, "variant": row.variant,
            "timeframe": row.timeframe, "as_of": row.as_of.isoformat(), "state": row.state,
            "rulebook_version": row.rulebook_version, "rulebook_sha256": row.rulebook_sha256,
            "input_series_sha256": row.input_series_sha256,
            "pivot_known_at": row.pivot_known_at.isoformat() if row.pivot_known_at else None,
            "detected_at": row.detected_at.isoformat(), "evidence": row.evidence,
            "production_qualification_enabled": row.production_qualification_enabled,
        } for row in rows],
    }


@router.get("/companies/{isin}/documents")
def get_company_documents(isin: str, db: Session = Depends(get_db)):
    rows = db.scalars(select(SourceDocument).where(
        SourceDocument.company_isin == isin
    ).order_by(SourceDocument.period_end.desc(), SourceDocument.filing_date.desc(), SourceDocument.id)).all()
    return [{
        "id": row.id,
        "source": row.source,
        "source_document_id": row.source_document_id,
        "source_url": row.source_url,
        "document_type": row.document_type,
        "reporting_period_label": row.reporting_period_label,
        "period_start": row.period_start.isoformat() if row.period_start else None,
        "period_end": row.period_end.isoformat(),
        "filing_date": row.filing_date.isoformat(),
        "audited_status": row.audited_status,
        "accounting_basis": row.accounting_basis,
        "revision_identity": row.revision_identity,
        "content_sha256": row.content_sha256,
        "content_type": row.content_type,
        "parse_status": row.parse_status,
        "parsed_object_hash": row.parsed_object_hash,
        "ingested_at": row.ingested_at.isoformat(),
    } for row in rows]


@router.get("/companies/{isin}/guidance-claims")
def get_company_guidance_claims(isin: str, request: Request, db: Session = Depends(get_db)):
    _require_local_approval_request(request)
    company_isin = isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise HTTPException(status_code=404, detail="Company not found")
    return list_guidance_claims(db, company_isin=company_isin)


@router.post("/companies/{isin}/guidance-claims")
def add_company_guidance_claim(
    isin: str, payload: GuidanceClaimCreateRequest, request: Request, db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    settings = get_settings()
    try:
        result = create_guidance_claim(
            db, company_isin=isin, payload=payload,
            object_store=LocalObjectStore(settings.data_objects_dir),
        )
        db.commit()
        return result
    except GuidanceNotFound as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except GuidanceInvalid as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Guidance claim changed concurrently; retry") from exc


@router.post("/companies/{isin}/guidance-claims/{claim_id}/resolve")
def resolve_company_guidance_claim(
    isin: str, claim_id: str, request: Request, db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    settings = get_settings()
    try:
        claim = db.get(ManagementGuidanceClaim, claim_id)
        if claim is None or claim.company_isin != isin.strip().upper():
            raise GuidanceNotFound("Guidance claim not found for this company")
        result = resolve_guidance_claim(
            db, claim_id=claim_id, object_store=LocalObjectStore(settings.data_objects_dir),
        )
        db.commit()
        return result
    except GuidanceNotFound as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Guidance resolution changed concurrently; retry") from exc


@router.post("/technical-detections/{identity_sha256}/outcome-observation")
def create_detection_outcome_observation(
    identity_sha256: str, payload: OutcomeObservationRequest, request: Request,
    db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    try:
        result = create_outcome_observation(
            db, detection_identity=identity_sha256,
            round_trip_cost_bps=payload.round_trip_cost_bps,
            round_trip_slippage_bps=payload.round_trip_slippage_bps,
        )
        db.commit()
        return result
    except OutcomeNotFound as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OutcomeInvalid as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Outcome evidence changed concurrently; retry") from exc


@router.get("/outcome-research/observations")
def get_outcome_observations(
    request: Request, limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    return list_outcome_observations(db, limit=limit)


@router.get("/outcome-research/cohort")
def get_outcome_cohort_summary(
    request: Request,
    round_trip_cost_bps: Decimal = Query(..., ge=0),
    round_trip_slippage_bps: Decimal = Query(..., ge=0),
    db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    try:
        return outcome_cohort_summary(
            db, round_trip_cost_bps=round_trip_cost_bps,
            round_trip_slippage_bps=round_trip_slippage_bps,
        )
    except OutcomeInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/outcome-research/runs")
def create_outcome_research_run_route(
    payload: OutcomeResearchRunRequest, request: Request, db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    try:
        result = create_outcome_research_run(
            db, round_trip_cost_bps=payload.round_trip_cost_bps,
            round_trip_slippage_bps=payload.round_trip_slippage_bps,
            development_end=payload.development_end, calibration_end=payload.calibration_end,
            test_end=payload.test_end,
        )
        db.commit()
        return result
    except OutcomeInvalid as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Outcome run inputs changed concurrently; retry") from exc


@router.get("/outcome-research/runs")
def get_outcome_research_runs(
    request: Request, limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    _require_local_approval_request(request)
    return list_outcome_research_runs(db, limit=limit)


@router.get("/documents/{document_id}/facts")
def get_document_facts(document_id: str, db: Session = Depends(get_db)):
    document = db.get(SourceDocument, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found")
    rows = db.scalars(select(FinancialFact).where(
        FinancialFact.source_document_id == document_id
    ).order_by(FinancialFact.id)).all()
    return [{
        "id": row.id,
        "source_document_id": row.source_document_id,
        "source_document_sha256": document.content_sha256,
        "source_document_ingested_at": document.ingested_at.isoformat(),
        "source_document_parse_status": document.parse_status,
        "company_isin": row.company_isin,
        "raw_label": row.raw_label,
        "normalized_metric_name": row.normalized_metric_name,
        "xbrl_qname": row.xbrl_qname,
        "context_ref": row.context_ref,
        "unit_ref": row.unit_ref,
        "dimensions": row.dimensions,
        "value_raw": row.value_raw,
        "numeric_value": str(row.numeric_value) if row.numeric_value is not None else None,
        "text_value": row.text_value,
        "unit": row.unit,
        "period_start": row.period_start.isoformat() if row.period_start else None,
        "period_end": row.period_end.isoformat(),
        "accounting_basis": row.accounting_basis,
        "revision_identity": row.revision_identity,
        "source_ref": row.source_ref,
    } for row in rows]


@router.get("/reports/{job_id}")
def get_report(job_id: str, db: Session = Depends(get_db)):
    job = db.get(CollectionJob, job_id)
    if job is None or not job.result_json:
        raise HTTPException(status_code=404, detail="Report not found")
    return stable_json_value(job.result_json)


