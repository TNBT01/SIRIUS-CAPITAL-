import json
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone

from sqlalchemy import select

from app.adapters.registry import create_adapter
from app.config import get_settings
from app.core.dates import IST
from app.core.errors import DataValidationError, Phase0Error
from app.models import CollectionJob, Company, CorporateAction, Instrument
from app.services.canonical import canonical_json_bytes, digest_bytes
from app.services.corporate_actions import (
    corporate_action_identity_fingerprint, effective_action_verification_state, normalize_action_response,
)
from app.services.instruments import (
    _InstrumentJobLeaseLost,
    _insert_for_dialect,
    _lock_active_job_lease,
    verified_payload_bytes,
)


CORPORATE_ACTIONS_OPERATION = "collect_corporate_actions"
CORPORATE_ACTIONS_FETCH_OPERATION = "corporate_actions"


@dataclass(frozen=True)
class CorporateActionsRunResult:
    status: str
    job_id: str
    error_code: str | None = None


def enqueue_corporate_action_collection(db, *, company_isin: str, now=None) -> dict:
    company_isin = company_isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise DataValidationError("Company must exist before corporate-action collection")
    instrument_keys = db.scalars(select(Instrument.instrument_key).where(
        Instrument.company_isin == company_isin,
        Instrument.exchange.in_(("NSE", "BSE")),
        Instrument.active_in_latest_master.is_(True),
        Instrument.source == "upstox",
    ).order_by(Instrument.instrument_key)).all()
    if not instrument_keys:
        raise DataValidationError("Company must have an active Upstox NSE or BSE mapping")
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("enqueue timestamp must be timezone-aware")
    requested_on = now.astimezone(IST).date()
    scope = {"company_isin": company_isin, "mapped_instrument_keys": instrument_keys,
             "requested_on": requested_on.isoformat()}
    idempotency_key = digest_bytes(canonical_json_bytes({
        "source": "upstox", "adapter_family": "market_data",
        "operation": CORPORATE_ACTIONS_OPERATION, **scope,
    }))
    db.execute(_insert_for_dialect(db, CollectionJob.__table__).values(
        id=str(uuid.uuid4()), idempotency_key=idempotency_key, company_isin=company_isin,
        source="upstox", adapter_family="market_data", operation=CORPORATE_ACTIONS_OPERATION,
        scope=scope, requested_from_date=requested_on, requested_to_date=requested_on,
        status="queued", output_refs={}, attempts=0,
    ).on_conflict_do_nothing(index_elements=[CollectionJob.__table__.c.idempotency_key]))
    db.commit()
    job = db.scalar(select(CollectionJob).where(CollectionJob.idempotency_key == idempotency_key))
    if job is None:
        raise DataValidationError("Corporate-action job could not be read after insertion")
    return {"job_id": job.id, "status": job.status, "error_code": job.error_code}


async def process_claimed_corporate_action_collection(db, store, job, adapter=None) -> CorporateActionsRunResult:
    owner_id = job.lease_owner_id
    try:
        scope = job.scope if isinstance(job.scope, dict) else {}
        company_isin = scope.get("company_isin")
        mapped_keys = scope.get("mapped_instrument_keys")
        try:
            requested_on = date.fromisoformat(scope["requested_on"])
        except (KeyError, TypeError, ValueError) as exc:
            raise DataValidationError("Corporate-action job has an invalid request date") from exc
        if ((job.adapter_family, job.source, job.operation) != (
                "market_data", "upstox", CORPORATE_ACTIONS_OPERATION,
        ) or company_isin != job.company_isin
                or not isinstance(mapped_keys, list) or not mapped_keys
                or any(not isinstance(key, str) or not key for key in mapped_keys)
                or len(set(mapped_keys)) != len(mapped_keys)
                or job.requested_from_date != requested_on or job.requested_to_date != requested_on):
            raise DataValidationError("Corporate-action job identity or mapping scope is invalid")
        company = db.get(Company, job.company_isin)
        if company is None:
            raise DataValidationError("Corporate-action company no longer exists")
        adapter = adapter or create_adapter("market_data", "upstox", store=store, settings=get_settings())
        _lock_active_job_lease(db, job.id, owner_id)
        db.commit()
        payload = await adapter.fetch_corporate_actions(db, job.id, job.company_isin)
        body = verified_payload_bytes(payload, store)
        job = _lock_active_job_lease(db, job.id, owner_id)
        job.output_refs = {**(job.output_refs or {}), "corporate_actions_raw": payload.object_ref.sha256}
        db.commit()

        try:
            document = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DataValidationError("Upstox corporate-actions response is not valid JSON") from exc
        events = normalize_action_response(document)
        collected_at = datetime.now(timezone.utc)
        job = _lock_active_job_lease(db, job.id, owner_id)
        rows = _persist_company_actions(
            db, events, company_isin=job.company_isin,
            evidence_hash=payload.object_ref.sha256, store=store, now=collected_at,
        )
        summaries = []
        issues = []
        seen = set()
        for event, row in zip(events, rows):
            if row.event_fingerprint in seen:
                issues.append("duplicate_event_in_response")
                continue
            seen.add(row.event_fingerprint)
            summaries.append({
                "event_fingerprint": row.event_fingerprint,
                "raw_event_sha256": digest_bytes(canonical_json_bytes(event.raw_event)),
                "event_type": event.event_type,
                "raw_event_type": event.raw_event_type,
                "ratio_raw": event.ratio_raw,
                "normalized_share_multiplier": str(event.share_multiplier) if event.share_multiplier is not None else None,
                "ratio_convention": event.ratio_convention,
                "announcement_date": event.announcement_date.isoformat() if event.announcement_date else None,
                "ex_date": event.ex_date.isoformat() if event.ex_date else None,
                "record_date": event.record_date.isoformat() if event.record_date else None,
                "verification_state": effective_action_verification_state(row),
                "evidence_object_hash": row.evidence_object_hash,
            })
        result = {
            "company_isin": job.company_isin,
            "source": "upstox",
            "source_url": payload.endpoint,
            "collected_at": collected_at.isoformat(),
            "mapped_instrument_keys": mapped_keys,
            "raw_response_sha256": payload.object_ref.sha256,
            "response_validation_status": "needs_review" if issues else "passed",
            "response_validation_scope": "response shape and immutable event identity only",
            "response_validation_issues": issues,
            "raw_event_count": len(events),
            "stored_event_count": len(summaries),
            "events": summaries,
            "adjusted_series_status": "not_generated",
            "data_readiness": "needs_review",
        }
        job.result_json = result
        job.status = "completed_with_issues" if issues else "completed"
        job.error_code = "duplicate_corporate_action_event" if issues else None
        job.error_message = "Duplicate corporate-action events were returned; review the immutable source response." if issues else None
        job.lease_owner_id = None
        job.lease_expires_at = None
        job.updated_at = collected_at
        db.commit()
        return CorporateActionsRunResult(job.status, job.id, job.error_code)
    except Exception as exc:
        db.rollback()
        try:
            job = _lock_active_job_lease(db, job.id, owner_id)
        except _InstrumentJobLeaseLost:
            db.rollback()
            return CorporateActionsRunResult("lease_lost", job.id)
        job.status = "failed"
        job.error_code = getattr(exc, "code", type(exc).__name__[:80])
        job.error_message = str(exc)[:500] if isinstance(exc, Phase0Error) else "Corporate-action collection failed during validation or persistence."
        job.lease_owner_id = None
        job.lease_expires_at = None
        job.updated_at = datetime.now(timezone.utc)
        db.commit()
        return CorporateActionsRunResult("failed", job.id, job.error_code)


def _persist_company_actions(db, events, *, company_isin: str, evidence_hash: str, store, now):
    rows = []
    evidence_cache = {}
    for event in events:
        if digest_bytes(canonical_json_bytes(event.raw_event)) != event.event_fingerprint:
            raise DataValidationError("Corporate-action fingerprint does not match source event bytes")
        if (len(event.raw_event_type) > 80 or (event.ratio_raw is not None and len(event.ratio_raw) > 60)
                or (event.ratio_convention is not None and len(event.ratio_convention) > 120)):
            raise DataValidationError("Corporate-action fields exceed the persistent source schema")
        identity = corporate_action_identity_fingerprint(company_isin, "upstox", event.raw_event)
        row = db.scalar(select(CorporateAction).where(CorporateAction.event_fingerprint == identity))
        if row is None:
            legacy = db.scalar(select(CorporateAction).where(
                CorporateAction.event_fingerprint == event.event_fingerprint,
                CorporateAction.company_isin == company_isin,
                CorporateAction.source == "upstox",
            ))
            row = legacy
        if row is None:
            row = CorporateAction(
                company_isin=company_isin,
                source="upstox",
                event_fingerprint=identity,
                raw_event_type=event.raw_event_type,
                event_type=event.event_type,
                ratio_raw=event.ratio_raw,
                normalized_share_multiplier=event.share_multiplier,
                ratio_convention=event.ratio_convention,
                announcement_date=event.announcement_date,
                ex_date=event.ex_date,
                record_date=event.record_date,
                verification_state=(
                    "not_applicable" if event.event_type == "cash_dividend" else "needs_review"
                ),
                raw_event=event.raw_event,
                evidence_object_hash=evidence_hash,
                fetched_at=now,
            )
            db.add(row)
            db.flush()
        elif (row.company_isin != company_isin or row.source != "upstox"
              or canonical_json_bytes(row.raw_event) != canonical_json_bytes(event.raw_event)):
            raise DataValidationError("Corporate-action identity matched conflicting company or source event bytes")
        if not isinstance(row.evidence_object_hash, str) or re.fullmatch(r"[0-9a-f]{64}", row.evidence_object_hash) is None:
            raise DataValidationError("Corporate-action record has no valid evidence hash")
        if row.evidence_object_hash not in evidence_cache:
            try:
                evidence = json.loads(store.read_bytes(row.evidence_object_hash))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise DataValidationError("Corporate-action evidence object is unavailable or malformed") from exc
            if evidence.get("status") != "success" or not isinstance(evidence.get("data"), list):
                raise DataValidationError("Corporate-action evidence object has an invalid response shape")
            evidence_cache[row.evidence_object_hash] = evidence["data"]
        if event.raw_event not in evidence_cache[row.evidence_object_hash]:
            raise DataValidationError("Corporate-action evidence does not contain its linked raw event")
        rows.append(row)
    return rows
