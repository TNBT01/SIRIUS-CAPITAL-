import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import re

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.adapters.registry import create_adapter
from app.adapters.upstox import retry_after_seconds
from app.config import get_settings
from app.core.errors import DataValidationError, Phase0Error
from app.core.dates import IST
from app.core.job_policy import MAX_JOB_ATTEMPTS
from app.models import CollectionJob, Company, FetchEvent, Instrument
from app.services.canonical import canonical_json_bytes, digest_bytes


SEGMENTS = {"NSE": "NSE_EQ", "BSE": "BSE_EQ"}
INSTRUMENT_REFRESH_OPERATION = "refresh_instrument_mappings"
RETRYABLE_UPSTOX_ERRORS = {"429", "transient_5xx", "transient_timeout", "transient_transport_error", "circuit_open"}


@dataclass(frozen=True)
class InstrumentRefreshRunResult:
    status: str
    job_id: str
    error_code: str | None = None


def enqueue_instrument_refresh(db, *, company_isin: str, exchanges, now: datetime | None = None) -> dict:
    company_isin = company_isin.strip().upper()
    requested = _normalize_exchanges(exchanges)
    if db.get(Company, company_isin) is None:
        raise DataValidationError("Company must exist before instrument refresh")
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("enqueue timestamp must be timezone-aware")
    requested_on = now.astimezone(IST).date()
    scope = {
        "company_isin": company_isin,
        "exchanges": requested,
        "requested_on": requested_on.isoformat(),
    }
    idempotency_key = digest_bytes(canonical_json_bytes({
        "source": "upstox", "adapter_family": "market_data",
        "operation": INSTRUMENT_REFRESH_OPERATION, **scope,
    }))
    job_id = str(uuid.uuid4())
    insert = _insert_for_dialect(db, CollectionJob.__table__).values(
        id=job_id,
        idempotency_key=idempotency_key,
        company_isin=company_isin,
        source="upstox",
        adapter_family="market_data",
        operation=INSTRUMENT_REFRESH_OPERATION,
        scope=scope,
        requested_from_date=requested_on,
        requested_to_date=requested_on,
        status="queued",
        output_refs={},
        attempts=0,
    ).on_conflict_do_nothing(index_elements=[CollectionJob.__table__.c.idempotency_key]).returning(
        CollectionJob.__table__.c.id
    )
    db.execute(insert)
    db.commit()
    job = db.scalar(select(CollectionJob).where(CollectionJob.idempotency_key == idempotency_key))
    if job is None:
        raise DataValidationError("Instrument refresh job could not be read after insertion")
    return {"job_id": job.id, "status": job.status, "error_code": job.error_code}


async def process_claimed_instrument_refresh(db, store, job, adapter=None) -> InstrumentRefreshRunResult:
    owner_id = job.lease_owner_id
    try:
        if (job.adapter_family, job.source, job.operation) != (
            "market_data", "upstox", INSTRUMENT_REFRESH_OPERATION,
        ) or job.scope.get("company_isin") != job.company_isin:
            raise DataValidationError("Instrument refresh job identity is invalid")
        exchanges = job.scope.get("exchanges")
        _normalize_exchanges(exchanges)
        adapter = adapter or create_adapter(
            "market_data", "upstox", store=store, settings=get_settings(),
        )
        result = await refresh_instrument_mappings(
            db, company_isin=job.company_isin, job_id=job.id, exchanges=exchanges,
            adapter=adapter, store=store, lease_owner_id=owner_id,
        )
        return InstrumentRefreshRunResult(job.status, job.id, job.error_code)
    except Exception as exc:
        db.rollback()
        try:
            job = _lock_active_job_lease(db, job.id, owner_id)
        except _InstrumentJobLeaseLost:
            db.rollback()
            return InstrumentRefreshRunResult("lease_lost", job.id)
        job.status = "failed"
        job.error_code = getattr(exc, "code", type(exc).__name__[:80])
        job.error_message = str(exc)[:500] if isinstance(exc, Phase0Error) else "Instrument refresh failed during collection or validation."
        job.lease_owner_id = None
        job.lease_expires_at = None
        job.updated_at = datetime.now(timezone.utc)
        db.commit()
        return InstrumentRefreshRunResult("failed", job.id, job.error_code)


def verified_payload_bytes(payload, store) -> bytes:
    body = store.read_bytes(payload.object_ref.sha256)
    body_hash = digest_bytes(body)
    if body != payload.body or body_hash != payload.response_sha256 or body_hash != payload.object_ref.sha256:
        raise DataValidationError("Provider response hashes do not match the immutable stored bytes")
    return body


def persist_instrument_mapping(db, company: Company, listing, master_hash: str, now: datetime) -> Instrument:
    instrument = db.get(Instrument, listing.instrument_key)
    if instrument is not None and (
        instrument.company_isin != company.isin
        or instrument.exchange != listing.exchange
        or instrument.segment != listing.segment
    ):
        raise DataValidationError("Instrument key is already assigned to a different company or listing")
    if instrument is None:
        instrument = Instrument(
            instrument_key=listing.instrument_key,
            company_isin=company.isin,
            exchange=listing.exchange,
            segment=listing.segment,
            instrument_type=listing.instrument_type,
            trading_symbol=listing.trading_symbol,
            name=listing.name,
            security_type=listing.security_type,
            active_in_latest_master=True,
            symbol_history=[{"symbol": listing.trading_symbol, "observed_at": now.isoformat()}],
            instrument_master_object_hash=master_hash,
            source="upstox",
            last_seen_at=now,
        )
        db.add(instrument)
    else:
        if instrument.trading_symbol != listing.trading_symbol:
            instrument.symbol_history = [*instrument.symbol_history, {
                "symbol": instrument.trading_symbol, "observed_until": now.isoformat(),
            }, {"symbol": listing.trading_symbol, "observed_at": now.isoformat()}]
        instrument.exchange = listing.exchange
        instrument.segment = listing.segment
        instrument.instrument_type = listing.instrument_type
        instrument.trading_symbol = listing.trading_symbol
        instrument.name = listing.name
        instrument.security_type = listing.security_type
        instrument.active_in_latest_master = True
        instrument.instrument_master_object_hash = master_hash
        instrument.last_seen_at = now
    db.flush()
    return instrument


async def refresh_instrument_mappings(
    db, *, company_isin: str, job_id: str, exchanges, adapter, store, lease_owner_id: str,
    now: datetime | None = None,
) -> dict:
    company_isin = company_isin.strip().upper()
    requested = _normalize_exchanges(exchanges)

    company = db.get(Company, company_isin)
    job = db.get(CollectionJob, job_id)
    if company is None:
        raise DataValidationError("Company must exist before instrument refresh")
    if job is None or (job.company_isin, job.source, job.adapter_family, job.status, job.lease_owner_id) != (
        company_isin, "upstox", "market_data", "running", lease_owner_id,
    ):
        raise DataValidationError("Instrument refresh requires its claimed Upstox market-data job")
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("refresh timestamp must be timezone-aware")
    now = now.astimezone(timezone.utc)

    resolved = {}
    for exchange in requested:
        cached = _same_day_instrument_master(db, exchange=exchange, now=now, store=store)
        if cached:
            body, master_hash, endpoint, master_collected_at, source_job_id = cached
            reused = True
        else:
            payload = await adapter.fetch_instrument_master(db, job_id, exchange=exchange)
            body = verified_payload_bytes(payload, store)
            master_hash, endpoint = payload.object_ref.sha256, payload.endpoint
            master_collected_at, source_job_id, reused = now, job_id, False
        rows = adapter.parse_instrument_master(body, company_isin)
        if rows:
            resolved[exchange] = (
                adapter.resolve_equity_listing(
                    rows, target_isin=company_isin, exchange=exchange, segment=SEGMENTS[exchange],
                ),
                master_hash, endpoint, master_collected_at, source_job_id, reused,
            )
        else:
            resolved[exchange] = (None, master_hash, endpoint, master_collected_at, source_job_id, reused)

    try:
        job = _lock_active_job_lease(db, job_id, lease_owner_id)
        for exchange, mapping in resolved.items():
            for instrument in db.scalars(select(Instrument).where(
                Instrument.company_isin == company_isin,
                Instrument.exchange == exchange,
                Instrument.active_in_latest_master.is_(True),
            )):
                instrument.active_in_latest_master = False
            if mapping[0] is not None:
                listing, master_hash = mapping[:2]
                persist_instrument_mapping(db, company, listing, master_hash, now)
        missing = [exchange for exchange, mapping in resolved.items() if mapping[0] is None]
        result = {
            "company_isin": company_isin,
            "status": "partial" if missing else "complete",
            "mappings": {
                exchange: None if mapping[0] is None else {
                    "instrument_key": mapping[0].instrument_key,
                    "trading_symbol": mapping[0].trading_symbol,
                    "instrument_master_object_hash": mapping[1],
                    "source": "upstox",
                    "source_url": mapping[2],
                    "collected_at": now.isoformat(),
                    "instrument_master_source_job_id": mapping[4],
                }
                for exchange, mapping in resolved.items()
            },
            "instrument_masters": {
                exchange: {
                    "object_hash": mapping[1], "source": "upstox", "source_url": mapping[2],
                    "collected_at": mapping[3].isoformat(), "source_job_id": mapping[4],
                    "reused_immutable_object": mapping[5],
                }
                for exchange, mapping in resolved.items()
            },
            "unmapped_exchanges": missing,
        }
        job.output_refs = {
            **(job.output_refs or {}),
            "instrument_master_hashes": {
                exchange: mapping[1] for exchange, mapping in resolved.items()
            },
        }
        job.result_json = result
        job.status = "completed_with_issues" if missing else "completed"
        job.error_code = "instrument_mapping_missing" if missing else None
        job.error_message = f"No equity mapping found for {', '.join(missing)}." if missing else None
        job.lease_owner_id = None
        job.lease_expires_at = None
        job.updated_at = now
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


def _same_day_instrument_master(db, *, exchange, now, store):
    candidates = db.scalars(select(CollectionJob).where(
        CollectionJob.source == "upstox",
        CollectionJob.operation == INSTRUMENT_REFRESH_OPERATION,
        CollectionJob.status.in_(("completed", "completed_with_issues")),
    ).order_by(CollectionJob.updated_at.desc(), CollectionJob.id.desc()).limit(50)).all()
    for candidate in candidates:
        master = ((candidate.result_json or {}).get("instrument_masters") or {}).get(exchange)
        if not isinstance(master, dict):
            continue
        collected_at = master.get("collected_at")
        object_hash = master.get("object_hash")
        endpoint = master.get("source_url")
        if not isinstance(collected_at, str) or re.fullmatch(r"[0-9a-f]{64}", str(object_hash)) is None:
            continue
        try:
            collected_at = datetime.fromisoformat(collected_at)
            if collected_at.tzinfo is None or collected_at.astimezone(IST).date() != now.astimezone(IST).date():
                continue
            body = store.read_bytes(object_hash)
        except (ValueError, OSError):
            continue
        if digest_bytes(body) != object_hash:
            raise DataValidationError("Cached instrument-master bytes do not match their immutable object hash")
        if not isinstance(endpoint, str) or not endpoint.startswith("https://"):
            continue
        return body, object_hash, endpoint, collected_at, candidate.id
    return None


def _normalize_exchanges(exchanges) -> tuple[str, ...]:
    try:
        requested = tuple(sorted(exchange.strip().upper() for exchange in exchanges))
    except (TypeError, AttributeError) as exc:
        raise DataValidationError("Instrument refresh requires a list of NSE/BSE exchanges") from exc
    if not requested or len(set(requested)) != len(requested) or any(exchange not in SEGMENTS for exchange in requested):
        raise DataValidationError("Instrument refresh requires unique NSE/BSE exchanges")
    return requested


def upstox_market_data_retry_wait_seconds(db, job, *, fetch_operation: str, now: datetime | None = None) -> float | None:
    if (job.status != "failed" or job.attempts >= MAX_JOB_ATTEMPTS
            or job.error_code not in RETRYABLE_UPSTOX_ERRORS):
        return None
    event = db.scalar(select(FetchEvent).where(
        FetchEvent.job_id == job.id,
        FetchEvent.source == "upstox",
        FetchEvent.adapter_family == "market_data",
        FetchEvent.operation == fetch_operation,
    ).order_by(FetchEvent.attempted_at.desc(), FetchEvent.id.desc()).limit(1))
    if event is None or event.outcome not in {"failed", "blocked"} or event.error_class != job.error_code:
        return None
    retry_after = event.classification_evidence.get("retry_after_seconds")
    if retry_after is not None:
        now = now or datetime.now(timezone.utc)
        attempted_at = event.attempted_at
        if attempted_at.tzinfo is None:
            attempted_at = attempted_at.replace(tzinfo=timezone.utc)
        return max(0.0, float(retry_after) - max(0.0, (now - attempted_at.astimezone(timezone.utc)).total_seconds()))
    retry_after = (event.classification_evidence.get("response_headers") or {}).get("retry-after")
    if not retry_after:
        return 0.0
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("retry timestamp must be timezone-aware")
    try:
        delay = max(0.0, float(retry_after))
    except (TypeError, ValueError):
        return retry_after_seconds(str(retry_after)) or 0.0
    attempted_at = event.attempted_at
    if attempted_at.tzinfo is None:
        attempted_at = attempted_at.replace(tzinfo=timezone.utc)
    received_at = attempted_at + timedelta(milliseconds=event.duration_ms or 0)
    return max(0.0, delay - (now.astimezone(timezone.utc) - received_at).total_seconds())


class _InstrumentJobLeaseLost(Exception):
    pass


def _lock_active_job_lease(db, job_id: str, owner_id: str):
    if not owner_id:
        raise _InstrumentJobLeaseLost
    job = db.scalar(select(CollectionJob).where(
        CollectionJob.id == job_id,
        CollectionJob.status == "running",
        CollectionJob.lease_owner_id == owner_id,
        CollectionJob.lease_expires_at > datetime.now(timezone.utc),
    ).with_for_update().execution_options(populate_existing=True))
    if job is None:
        raise _InstrumentJobLeaseLost
    return job


def _insert_for_dialect(db, table):
    insert = {"postgresql": postgresql_insert, "sqlite": sqlite_insert}.get(db.get_bind().dialect.name)
    if insert is None:
        raise RuntimeError("Collection jobs require PostgreSQL or SQLite")
    return insert(table)
