import re
import uuid
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timezone

from sqlalchemy import select

from app.adapters.registry import create_adapter
from app.config import get_settings
from app.core.dates import IST
from app.core.errors import DataValidationError, Phase0Error
from app.models import CollectionJob, Company, Instrument
from app.schemas import CandleRequest
from app.services.canonical import canonical_json_bytes, digest_bytes
from app.services.instruments import (
    SEGMENTS,
    _InstrumentJobLeaseLost,
    _insert_for_dialect,
    _lock_active_job_lease,
    verified_payload_bytes,
)
from app.services.market_candles import persist_raw_candles


DAILY_CANDLE_OPERATION = "collect_daily_candles"
DAILY_CANDLE_FETCH_OPERATION = "historical_candles"


@dataclass(frozen=True)
class DailyCandleRunResult:
    status: str
    job_id: str
    error_code: str | None = None


def enqueue_daily_candle_collection(
    db, *, company_isin: str, exchange: str, from_date: date, to_date: date, now=None,
) -> dict:
    company_isin = company_isin.strip().upper()
    exchange = exchange.strip().upper()
    if db.get(Company, company_isin) is None:
        raise DataValidationError("Company must exist before daily-candle collection")
    if exchange not in SEGMENTS:
        raise DataValidationError("Daily-candle collection supports NSE or BSE mappings")
    _validate_candle_window(from_date, to_date)
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("enqueue timestamp must be timezone-aware")
    requested_on = now.astimezone(IST).date()
    mappings = db.scalars(select(Instrument).where(
        Instrument.company_isin == company_isin,
        Instrument.exchange == exchange,
        Instrument.active_in_latest_master.is_(True),
    ).order_by(Instrument.instrument_key).with_for_update()).all()
    if len(mappings) != 1:
        raise DataValidationError(f"Company has {len(mappings)} active {exchange} mappings; expected exactly one")
    instrument = mappings[0]
    master_hash = instrument.instrument_master_object_hash
    if (instrument.source != "upstox" or instrument.segment != SEGMENTS[exchange]
            or not isinstance(master_hash, str) or re.fullmatch(r"[0-9a-f]{64}", master_hash) is None):
        raise DataValidationError("Active instrument mapping has invalid source or master provenance")

    scope = {
        "company_isin": company_isin,
        "exchange": exchange,
        "segment": instrument.segment,
        "instrument_key": instrument.instrument_key,
        "trading_symbol": instrument.trading_symbol,
        "instrument_master_snapshot_hash": master_hash,
        "timeframe": "1D",
        "from_date": from_date.isoformat(),
        "to_date": to_date.isoformat(),
        "requested_on": requested_on.isoformat(),
    }
    idempotency_scope = {key: value for key, value in scope.items() if key != "requested_on"}
    idempotency_key = digest_bytes(canonical_json_bytes({
        "source": "upstox", "adapter_family": "market_data",
        "operation": DAILY_CANDLE_OPERATION, **idempotency_scope,
    }))
    previous = db.scalars(select(CollectionJob).where(
        CollectionJob.company_isin == company_isin,
        CollectionJob.source == "upstox",
        CollectionJob.operation == DAILY_CANDLE_OPERATION,
        CollectionJob.requested_from_date == from_date,
        CollectionJob.requested_to_date == to_date,
    )).all()
    existing = next((job for job in previous
                     if (job.scope or {}).get("instrument_key") == instrument.instrument_key
                     and (job.scope or {}).get("instrument_master_snapshot_hash") == master_hash), None)
    if existing is not None:
        return {"job_id": existing.id, "status": existing.status, "error_code": existing.error_code, "reused_existing": True}
    inserted = db.execute(_insert_for_dialect(db, CollectionJob.__table__).values(
        id=str(uuid.uuid4()),
        idempotency_key=idempotency_key,
        company_isin=company_isin,
        source="upstox",
        adapter_family="market_data",
        operation=DAILY_CANDLE_OPERATION,
        scope=scope,
        requested_from_date=from_date,
        requested_to_date=to_date,
        status="queued",
        output_refs={},
        attempts=0,
    ).on_conflict_do_nothing(index_elements=[CollectionJob.__table__.c.idempotency_key]).returning(CollectionJob.id)).scalar_one_or_none()
    db.commit()
    job = db.scalar(select(CollectionJob).where(CollectionJob.idempotency_key == idempotency_key))
    if job is None:
        raise DataValidationError("Daily-candle job could not be read after insertion")
    return {"job_id": job.id, "status": job.status, "error_code": job.error_code, "reused_existing": inserted is None}


async def process_claimed_daily_candle_collection(db, store, job, adapter=None) -> DailyCandleRunResult:
    owner_id = job.lease_owner_id
    try:
        scope = job.scope if isinstance(job.scope, dict) else {}
        company_isin = scope.get("company_isin")
        exchange = scope.get("exchange")
        segment = scope.get("segment")
        instrument_key = scope.get("instrument_key")
        master_hash = scope.get("instrument_master_snapshot_hash")
        try:
            from_date = date.fromisoformat(scope["from_date"])
            to_date = date.fromisoformat(scope["to_date"])
        except (KeyError, TypeError, ValueError) as exc:
            raise DataValidationError("Daily-candle job has an invalid date window") from exc
        if ((job.adapter_family, job.source, job.operation) != ("market_data", "upstox", DAILY_CANDLE_OPERATION)
                or company_isin != job.company_isin
                or exchange not in SEGMENTS or segment != SEGMENTS.get(exchange)
                or scope.get("timeframe") != "1D"
                or not isinstance(instrument_key, str) or not instrument_key
                or not isinstance(scope.get("trading_symbol"), str)
                or not isinstance(master_hash, str) or re.fullmatch(r"[0-9a-f]{64}", master_hash) is None
                or job.requested_from_date != from_date or job.requested_to_date != to_date):
            raise DataValidationError("Daily-candle job identity or scope is invalid")
        _validate_candle_window(from_date, to_date)
        company = db.get(Company, job.company_isin)
        instrument = db.get(Instrument, instrument_key)
        if (company is None or instrument is None or instrument.company_isin != job.company_isin
                or instrument.exchange != exchange or instrument.segment != segment or instrument.source != "upstox"):
            raise DataValidationError("Daily-candle job no longer has its mapped company instrument")

        if exchange == "NSE":
            from app.services.listing_dates import latest_register, listed_since
            register = latest_register(db)
            listed = listed_since(register, company_isin, scope["trading_symbol"])
            if listed and to_date.isoformat() < listed:
                job = _lock_active_job_lease(db, job.id, owner_id)
                job.status = "completed_with_issues"
                job.error_code = "requested_window_before_listing"
                job.error_message = "The requested period precedes the verified NSE listing date."
                job.result_json = {"listed_on": listed, "source": "nse_equity_register",
                                   "register_sha256": register.content_sha256, "provider_request_sent": False}
                job.lease_owner_id = job.lease_expires_at = None
                job.updated_at = datetime.now(timezone.utc)
                db.commit()
                return DailyCandleRunResult(job.status, job.id, job.error_code)

        master_bytes = store.read_bytes(master_hash)
        if digest_bytes(master_bytes) != master_hash:
            raise DataValidationError("Instrument master snapshot hash does not match its stored bytes")
        adapter = adapter or create_adapter("market_data", "upstox", store=store, settings=get_settings())
        rows = adapter.parse_instrument_master(master_bytes, job.company_isin)
        listing = adapter.resolve_equity_listing(
            rows, target_isin=job.company_isin, exchange=exchange, segment=segment,
        )
        if (listing.instrument_key, listing.trading_symbol) != (instrument_key, scope["trading_symbol"]):
            raise DataValidationError("Queued instrument identity does not match its immutable master snapshot")

        _lock_active_job_lease(db, job.id, owner_id)
        db.commit()
        payload = await adapter.fetch_daily_candles(
            db, job.id, CandleRequest(instrument_key=instrument_key, from_date=from_date, to_date=to_date),
        )
        body = verified_payload_bytes(payload, store)
        job = _lock_active_job_lease(db, job.id, owner_id)
        job.output_refs = {
            **(job.output_refs or {}),
            "raw_candle_response": payload.object_ref.sha256,
            "instrument_master_snapshot": master_hash,
        }
        db.commit()

        candles = adapter.parse_candles(body)
        if any(candle.candle_date < from_date or candle.candle_date > to_date for candle in candles):
            raise DataValidationError("Upstox returned candles outside the requested inclusive date window")
        collected_at = datetime.now(timezone.utc)
        job = _lock_active_job_lease(db, job.id, owner_id)
        inserted = persist_raw_candles(
            db, candles, company=company, instrument=instrument,
            raw_hash=payload.object_ref.sha256, master_hash=master_hash, now=collected_at,
        ) if candles else 0
        issues = [] if candles else ["empty_candle_response"]
        latest_date = max((c.candle_date for c in candles), default=None)
        result = {
            "company_isin": job.company_isin,
            "source": "upstox",
            "source_url": payload.endpoint,
            "collected_at": collected_at.isoformat(),
            "exchange": exchange,
            "segment": segment,
            "instrument_key": instrument_key,
            "trading_symbol": scope["trading_symbol"],
            "instrument_master_snapshot_sha256": master_hash,
            "timeframe": "1D",
            "price_basis_status": "needs_review",
            "requested_window": {"from_date": from_date.isoformat(), "to_date": to_date.isoformat()},
            "latest_returned_candle_date": latest_date.isoformat() if latest_date else None,
            "returned_candles": len(candles),
            "raw_rows_inserted": inserted,
            "raw_response_sha256": payload.object_ref.sha256,
            "response_validation_status": "needs_review" if issues else "passed",
            "response_validation_scope": "response structure and inclusive requested date window only",
            "response_validation_issues": issues,
            "calendar_status": "calendar_unverified",
            "adjusted_series_status": "not_generated",
            "data_readiness": "needs_review",
        }
        job.result_json = result
        job.status = "completed_with_issues" if issues else "completed"
        job.error_code = "empty_candle_response" if issues else None
        job.error_message = "No candles were returned; calendar coverage remains unverified." if issues else None
        job.latest_returned_candle_date = latest_date
        job.lease_owner_id = None
        job.lease_expires_at = None
        job.updated_at = collected_at
        db.commit()
        return DailyCandleRunResult(job.status, job.id, job.error_code)
    except Exception as exc:
        db.rollback()
        try:
            job = _lock_active_job_lease(db, job.id, owner_id)
        except _InstrumentJobLeaseLost:
            db.rollback()
            return DailyCandleRunResult("lease_lost", job.id)
        job.status = "failed"
        job.error_code = getattr(exc, "code", type(exc).__name__[:80])
        job.error_message = str(exc)[:500] if isinstance(exc, Phase0Error) else "Daily-candle collection failed during validation or persistence."
        job.lease_owner_id = None
        job.lease_expires_at = None
        job.updated_at = datetime.now(timezone.utc)
        db.commit()
        return DailyCandleRunResult("failed", job.id, job.error_code)


def _validate_candle_window(from_date: date, to_date: date) -> None:
    if from_date > to_date:
        raise DataValidationError("Daily-candle from_date must be on or before to_date")
    if to_date < date(2000, 1, 1):
        raise DataValidationError("Upstox daily candle history begins in January 2000")
    earliest_year = max(2000, to_date.year - 10)
    earliest_day = min(to_date.day, monthrange(earliest_year, to_date.month)[1])
    earliest_allowed = date(earliest_year, to_date.month, earliest_day)
    if from_date < earliest_allowed:
        raise DataValidationError("Upstox daily-candle requests are limited to one decade")
