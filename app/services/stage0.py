import hashlib
import json
import re
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.adapters.registry import create_adapter
from app.adapters.upstox import ProviderPayload
from app.config import Settings, get_settings
from app.core.dates import PHASE0_FROM_DATE, last_weekday_before
from app.core.errors import AdjustmentBlocked, CredentialMissing, DataValidationError, Phase0Error
from app.models import (
    CollectionJob,
    Company,
    CompanyDatasetReadiness,
    CorporateAction,
    FetchEvent,
    Instrument,
    MarketCandleAdjusted,
    MarketCandleRaw,
)
from app.schemas import Candle, CandleRequest, Stage0Report, ValidationCheck, ValidationOutput
from app.services.adjustment import POLICY_HASH, POLICY_VERSION, build_adjusted_series
from app.services.canonical import canonical_json_bytes, digest_bytes
from app.services.corporate_actions import (
    action_blocks_adjustment,
    action_scope,
    corporate_action_identity_fingerprint,
    effective_action_verification_state,
    normalize_action_response,
)
from app.services.instruments import persist_instrument_mapping, verified_payload_bytes
from app.services.market_candles import (
    persist_raw_candles as _persist_raw_candles,
    stored_utc_timestamp as _stored_utc_timestamp,
    utc_timestamp as _utc_timestamp,
)
from app.services.readiness import (
    REQUIREMENT_POLICY_VERSION,
    derive_missing_periods,
    derive_readiness_rows,
)
from app.services.validation import validate_adjusted_series
from app.storage.object_store import LocalObjectStore


COMPANY_ISIN = "INE002A01018"
COMPANY_NAME = "Reliance Industries Limited"
EXPECTED_BONUS_DATE = date(2024, 10, 28)
OPERATION = "phase0_reliance_upstox_v1"


def _safe_json(value: dict) -> dict:
    return json.loads(json.dumps(value, default=str))


def _verify_action_evidence(rows, store: LocalObjectStore) -> None:
    evidence_cache = {}
    for row in rows:
        digest = row.evidence_object_hash
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise DataValidationError("Corporate-action evidence reference is not a SHA-256 digest")
        if digest not in evidence_cache:
            try:
                payload = json.loads(store.read_bytes(digest))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise DataValidationError("Corporate-action evidence object is not valid JSON") from exc
            if payload.get("status") != "success" or not isinstance(payload.get("data"), list):
                raise DataValidationError("Corporate-action evidence object has an invalid response shape")
            evidence_cache[digest] = payload["data"]
        if row.raw_event not in evidence_cache[digest]:
            raise DataValidationError("Corporate-action evidence object does not contain its linked raw event")


def _ensure_company(db) -> Company:
    statement = _insert_ignore(db, Company.__table__, {
        "isin": COMPANY_ISIN,
        "legal_name": COMPANY_NAME,
    }, Company.__table__.c.isin)
    db.execute(statement)
    return db.get(Company, COMPANY_ISIN)


def _insert_ignore(db, table, values: dict, conflict_column):
    insert = {
        "postgresql": postgresql_insert,
        "sqlite": sqlite_insert,
    }.get(db.get_bind().dialect.name)
    if insert is None:
        raise RuntimeError("Phase 0 job claims require PostgreSQL or SQLite")
    return insert(table).values(**values).on_conflict_do_nothing(index_elements=[conflict_column])


def _get_or_create_job(db, from_date: date, to_date: date) -> tuple[CollectionJob, bool]:
    request_scope = {
        "company_isin": COMPANY_ISIN,
        "exchange": "NSE",
        "symbol": "RELIANCE",
        "source": "upstox",
        "adapter_family": "market_data",
        "operation": OPERATION,
        "from_date": from_date.isoformat(),
        "requested_to_date": to_date.isoformat(),
    }
    idem = hashlib.sha256(canonical_json_bytes(request_scope)).hexdigest()
    job = db.scalar(select(CollectionJob).where(CollectionJob.idempotency_key == idem).with_for_update())
    if job is None:
        job_id = str(uuid.uuid4())
        inserted_id = db.execute(_insert_ignore(db, CollectionJob.__table__, {
            "id": job_id,
            "idempotency_key": idem,
            "company_isin": COMPANY_ISIN,
            "source": "upstox",
            "adapter_family": "market_data",
            "operation": OPERATION,
            "scope": request_scope,
            "requested_from_date": from_date,
            "requested_to_date": to_date,
            "status": "running",
            "output_refs": {},
            "attempts": 1,
        }, CollectionJob.__table__.c.idempotency_key).returning(CollectionJob.__table__.c.id)).scalar_one_or_none()
        db.commit()
        job = db.scalar(select(CollectionJob).where(CollectionJob.idempotency_key == idem))
        db.commit()
        return job, inserted_id == job_id
    if job.status in {"running", "completed", "completed_with_issues"}:
        db.commit()
        return job, False
    claimed = db.execute(update(CollectionJob).where(
        CollectionJob.id == job.id,
        CollectionJob.status == job.status,
    ).values(
        status="running",
        attempts=CollectionJob.attempts + 1,
        latest_returned_candle_date=None,
        output_refs={},
        result_json=None,
        error_code=None,
        error_message=None,
        updated_at=datetime.now(timezone.utc),
    ))
    db.commit()
    job = db.get(CollectionJob, job.id)
    db.commit()
    return job, claimed.rowcount == 1


def _persist_actions(db, events, *, company_isin: str, evidence_hash: str, now: datetime):
    result = []
    for event in events:
        if digest_bytes(canonical_json_bytes(event.raw_event)) != event.event_fingerprint:
            raise DataValidationError("Corporate-action fingerprint does not match its raw source event")
        row = db.scalar(select(CorporateAction).where(
            CorporateAction.event_fingerprint == event.event_fingerprint,
            CorporateAction.company_isin == company_isin,
        ))
        if row is None:
            identity_fingerprint = corporate_action_identity_fingerprint(
                company_isin, "upstox", event.raw_event,
            )
            row = db.scalar(select(CorporateAction).where(
                CorporateAction.event_fingerprint == identity_fingerprint,
            ))
        if row is None:
            row = CorporateAction(
                company_isin=company_isin,
                source="upstox",
                event_fingerprint=event.event_fingerprint,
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
        valid_fingerprints = {
            event.event_fingerprint,
            corporate_action_identity_fingerprint(company_isin, "upstox", event.raw_event),
        }
        if row.event_fingerprint not in valid_fingerprints:
            raise DataValidationError("Stored corporate-action fingerprint does not match its raw source event")
        if not isinstance(row.evidence_object_hash, str) or re.fullmatch(r"[0-9a-f]{64}", row.evidence_object_hash) is None:
            raise DataValidationError("Stored corporate-action provenance has no SHA-256 evidence reference")
        result.append(row)
    return result


def _persist_adjusted(db, adjusted: dict, candles: list[Candle], *, company, instrument, raw_input_hash, verification_state):
    rows_by_timestamp = {c.timestamp.isoformat(): c for c in candles}
    inserted = 0
    for item in adjusted["payload"]["candles"]:
        source_candle = rows_by_timestamp[item["timestamp"]]
        existing = db.scalar(select(MarketCandleAdjusted).where(
            MarketCandleAdjusted.instrument_key == instrument.instrument_key,
            MarketCandleAdjusted.timeframe == "1D",
            MarketCandleAdjusted.candle_timestamp == _utc_timestamp(source_candle.timestamp),
            MarketCandleAdjusted.source == "upstox",
            MarketCandleAdjusted.policy_version == POLICY_VERSION,
            MarketCandleAdjusted.raw_series_input_hash == raw_input_hash,
        ))
        values = {
            "open": item["open"], "high": item["high"], "low": item["low"],
            "close": item["close"], "volume": item["volume"],
            "corporate_actions_applied": item["corporate_actions_applied"],
            "series_hash": adjusted["sha256"],
            "series_object_hash": adjusted["sha256"],
            "verification_state": verification_state,
        }
        if existing is not None:
            if existing.series_hash != adjusted["sha256"]:
                raise DataValidationError("Adjusted candle identity conflicts with an immutable prior series")
            continue
        db.add(MarketCandleAdjusted(
            company_isin=company.isin,
            instrument_key=instrument.instrument_key,
            timeframe="1D",
            candle_timestamp=_utc_timestamp(source_candle.timestamp),
            candle_date=source_candle.candle_date,
            open=values["open"], high=values["high"], low=values["low"], close=values["close"],
            volume=values["volume"], open_interest=item["open_interest"], source="upstox",
            policy_version=POLICY_VERSION, policy_hash=POLICY_HASH,
            raw_series_input_hash=raw_input_hash, series_hash=values["series_hash"],
            series_object_hash=values["series_object_hash"], verification_state=verification_state,
            corporate_actions_applied=values["corporate_actions_applied"],
        ))
        inserted += 1
    db.flush()
    return inserted


def _failed_validation(reason: str) -> ValidationOutput:
    return ValidationOutput(status="failed", checks=[
        ValidationCheck(name="raw_market_data_collection", status="failed", blocking=True,
                        details={"reason": reason}),
        ValidationCheck(name="non_event_daily_return_within_35_percent", status="not_verifiable", blocking=True,
                        details={"reason": "No validated adjusted series was produced."}),
        ValidationCheck(name="adjusted_volume_matches_share_multiplier", status="not_verifiable", blocking=True,
                        details={"reason": "No validated adjusted series was produced."}),
        ValidationCheck(name="raw_series_and_policy_event_linkage", status="not_verifiable", blocking=True,
                        details={"reason": "No validated adjusted series was produced."}),
        ValidationCheck(name="byte_identical_recomputation", status="not_verifiable", blocking=True,
                        details={"reason": "No validated adjusted series was produced."}),
        ValidationCheck(name="known_reliance_1_to_1_bonus_from_source_response", status="not_verifiable", blocking=True,
                        details={"reason": "No live corporate-actions response confirmed the event."}),
        ValidationCheck(name="market_cap_continuity", status="not_verifiable", blocking=False,
                        details={"reason": "Dated shares-outstanding inputs are outside Phase 0 scope."}),
    ])

def _unresolved_validation(actions, reason: str, known_bonus_ok: bool) -> ValidationOutput:
    bonus_check = ValidationCheck(
        name="known_reliance_1_to_1_bonus_from_source_response",
        status="passed" if known_bonus_ok else "not_verifiable",
        blocking=True,
        details={"expected_ex_date": EXPECTED_BONUS_DATE.isoformat(), "expected_ratio": "1:1",
                 "expected_share_multiplier": "2", "source_event_confirmed": known_bonus_ok},
    )
    return ValidationOutput(status="needs_review", checks=[
        ValidationCheck(name="adjustment_publishability", status="needs_review", blocking=True,
                        details={"reason": reason}),
        ValidationCheck(name="non_event_daily_return_within_35_percent", status="not_verifiable", blocking=True,
                        details={"reason": "No adjusted series can be produced until corporate-action review is complete."}),
        ValidationCheck(name="raw_series_and_policy_event_linkage", status="not_verifiable", blocking=True,
                        details={"reason": "No adjusted series is available to validate its event and raw-input linkage."}),
        ValidationCheck(name="adjusted_volume_matches_share_multiplier", status="not_verifiable", blocking=True,
                        details={"reason": "No adjusted series can be produced until corporate-action review is complete."}),
        ValidationCheck(name="byte_identical_recomputation", status="not_verifiable", blocking=True,
                        details={"reason": "No adjusted series can be produced until corporate-action review is complete."}),
        ValidationCheck(name="market_cap_continuity", status="not_verifiable", blocking=False,
                        details={"reason": "Dated shares-outstanding inputs are out of Phase 0 scope."}),
        bonus_check,
    ])


def _refresh_cached_bonus_gate(db, job: CollectionJob, settings: Settings) -> dict:
    result = _safe_json(job.result_json)
    validation = result.get("validation") or {}
    checks = validation.setdefault("checks", [])
    bonus_check = next((check for check in checks
                        if check.get("name") == "known_reliance_1_to_1_bonus_from_source_response"), None)
    bonus_candidates = db.scalars(select(CorporateAction).where(
        CorporateAction.company_isin == job.company_isin,
        CorporateAction.source == "upstox",
        CorporateAction.event_type == "bonus",
        CorporateAction.ex_date == EXPECTED_BONUS_DATE,
        CorporateAction.ratio_raw == "1:1",
        CorporateAction.normalized_share_multiplier == Decimal("2"),
    )).all()
    bonus_matches = [row for row in bonus_candidates
                     if effective_action_verification_state(row) == "verified"]
    known_bonus_ok = len(bonus_matches) == 1
    changed = bonus_check is None
    if bonus_check is None:
        bonus_check = {
            "name": "known_reliance_1_to_1_bonus_from_source_response",
            "status": "not_verifiable",
            "blocking": True,
            "details": {"expected_ex_date": EXPECTED_BONUS_DATE.isoformat(), "expected_ratio": "1:1",
                        "expected_share_multiplier": "2", "source_event_confirmed": False},
        }
        checks.append(bonus_check)

    expected_check_status = bonus_check.get("status", "not_verifiable") if known_bonus_ok else "not_verifiable"
    if bonus_check.get("status") != expected_check_status:
        bonus_check["status"] = expected_check_status
        changed = True
    if bonus_check.get("blocking") is not True:
        bonus_check["blocking"] = True
        changed = True
    if not known_bonus_ok:
        bonus_check.setdefault("details", {})["source_event_confirmed"] = False
    if not known_bonus_ok and validation.get("status") == "passed":
        validation["status"] = "needs_review"
        changed = True
    if validation.get("status") != "passed" and result.get("status") == "completed":
        result["status"] = "completed_with_issues"
        changed = True
    message = "The expected Reliance 1:1 bonus is not independently verified against the stored Upstox event."
    blocker = {"code": "corporate_action_independent_verification_required", "message": message}
    if not known_bonus_ok and result.get("blocker") != blocker:
        result["blocker"] = blocker
        changed = True

    adjusted_hash = (result.get("objects") or {}).get("adjusted_series")
    if adjusted_hash:
        rows = db.scalars(select(MarketCandleAdjusted).where(
            MarketCandleAdjusted.series_object_hash == adjusted_hash,
        )).all()
        for row in rows:
            if not known_bonus_ok and row.verification_state != "needs_review":
                row.verification_state = "needs_review"
                changed = True
    readiness_rows = db.scalars(select(CompanyDatasetReadiness).where(
        CompanyDatasetReadiness.company_isin == job.company_isin,
        CompanyDatasetReadiness.dataset_family.in_(("corporate_actions", "market_candles_adjusted")),
    )).all()
    for row in readiness_rows:
        if not known_bonus_ok and row.state != "needs_review":
            row.state = "needs_review"
            changed = True
    for item in result.get("readiness", []):
        if (not known_bonus_ok
                and item.get("dataset_family") in {"corporate_actions", "market_candles_adjusted"}
                and item.get("state") != "needs_review"):
            item["state"] = "needs_review"
            changed = True

    if not changed:
        return job.result_json

    now = datetime.now(timezone.utc)
    if not known_bonus_ok:
        for row in readiness_rows:
            row.calculated_at = now
        for item in result.get("readiness", []):
            if item.get("dataset_family") in {"corporate_actions", "market_candles_adjusted"}:
                item["calculated_at"] = now.isoformat()
    result["revalidated_at"] = now.isoformat()
    report_bytes = canonical_json_bytes(result)
    report_path = Path(settings.data_reports_dir) / (
        f"phase0_validation_rechecked_{job.id}_{digest_bytes(report_bytes)[:12]}.json"
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    if report_path.exists():
        if report_path.read_bytes() != report_bytes:
            raise DataValidationError("Cached validation report path contains different bytes")
    else:
        report_path.write_bytes(report_bytes)

    job.result_json = result
    job.output_refs = {**(job.output_refs or {}), "validation_report_path": str(report_path)}
    job.status = result["status"]
    job.error_code = "validation_needs_review" if result["status"] != "completed" else None
    cached_blocker = result.get("blocker")
    job.error_message = (
        cached_blocker.get("message") if isinstance(cached_blocker, dict) else cached_blocker
    ) if job.error_code else None
    job.updated_at = now
    db.commit()
    return result


def _report_file(settings: Settings, report: Stage0Report) -> str:
    directory = Path(settings.data_reports_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"phase0_validation_{report.run_id}.json"
    path.write_bytes(canonical_json_bytes(report.model_dump(mode="json")))
    return str(path)


async def run_stage0(db, *, settings: Settings | None = None, now: datetime | None = None, adapter=None, store=None) -> dict:
    settings = settings or get_settings()
    run_time = now or datetime.now(timezone.utc)
    if run_time.tzinfo is None:
        raise ValueError("run time must be timezone-aware")
    run_time = run_time.astimezone(timezone.utc)
    from_date = PHASE0_FROM_DATE
    to_date = last_weekday_before(run_time)
    company = _ensure_company(db)
    job, claimed = _get_or_create_job(db, from_date, to_date)
    if job.result_json:
        return _refresh_cached_bonus_gate(db, job, settings)
    if not claimed:
        return {"run_id": job.id, "job_id": job.id, "status": job.status}
    job_id = job.id

    store = store or LocalObjectStore(settings.data_objects_dir)
    adapter = adapter or create_adapter("market_data", "upstox", store=store, settings=settings)
    refs: dict[str, Any] = {}
    raw_candles: list[Candle] = []
    action_rows = []
    action_events = []
    latest_date = None
    raw_state = actions_state = adjusted_state = "failed"
    adjusted_count = raw_inserted = 0
    raw_committed = False
    validation = _failed_validation("Live data collection has not completed.")
    blocker = None
    instrument = None
    instrument_key = None
    raw_input_hash = None
    try:
        if getattr(adapter, "requires_token", False) and not settings.upstox_access_token:
            raise CredentialMissing("UPSTOX_ACCESS_TOKEN is not configured")

        master_payload: ProviderPayload = await adapter.fetch_instrument_master(db, job.id)
        refs["instrument_master"] = master_payload.object_ref.sha256
        listing_rows = adapter.parse_instrument_master(verified_payload_bytes(master_payload, store), COMPANY_ISIN)
        listing = adapter.resolve_equity_listing(
            listing_rows, target_isin=COMPANY_ISIN, exchange="NSE", segment="NSE_EQ", instrument_type="EQ",
        )
        if listing.isin.upper() != COMPANY_ISIN or listing.exchange.upper() != "NSE" or listing.trading_symbol.upper() != "RELIANCE":
            raise DataValidationError("Resolved listing did not match the requested Reliance NSE identity")
        instrument = persist_instrument_mapping(db, company, listing, master_payload.object_ref.sha256, run_time)
        instrument_key = instrument.instrument_key
        db.commit()

        candle_payload = await adapter.fetch_daily_candles(
            db, job.id, CandleRequest(instrument_key=instrument.instrument_key, from_date=from_date, to_date=to_date)
        )
        refs["raw_candle_response"] = candle_payload.object_ref.sha256
        # Adjustment replay always reparses the exact immutable provider bytes.
        immutable_candle_bytes = verified_payload_bytes(candle_payload, store)
        raw_input_hash = digest_bytes(immutable_candle_bytes)
        raw_candles = adapter.parse_candles(immutable_candle_bytes)
        if not raw_candles:
            raise DataValidationError("Upstox returned zero daily candles for the requested range")
        if any(c.candle_date < from_date or c.candle_date > to_date for c in raw_candles):
            raise DataValidationError("Upstox returned candles outside the requested date range")
        raw_candles.sort(key=lambda row: row.timestamp)
        latest_date = max(row.candle_date for row in raw_candles)
        raw_inserted = _persist_raw_candles(
            db, raw_candles, company=company, instrument=instrument,
            raw_hash=raw_input_hash, master_hash=master_payload.object_ref.sha256, now=run_time,
        )
        raw_state = "partial" if derive_missing_periods(from_date, to_date, {c.candle_date for c in raw_candles}) else "ready"
        job.latest_returned_candle_date = latest_date
        db.commit()
        raw_committed = True

        actions_payload = await adapter.fetch_corporate_actions(db, job.id, COMPANY_ISIN)
        refs["corporate_actions_response"] = actions_payload.object_ref.sha256
        try:
            actions_doc = json.loads(verified_payload_bytes(actions_payload, store))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise DataValidationError("Upstox corporate-actions response is not valid JSON") from exc
        action_events = normalize_action_response(actions_doc)
        action_rows = _persist_actions(
            db, action_events, company_isin=COMPANY_ISIN,
            evidence_hash=actions_payload.object_ref.sha256, now=run_time,
        )
        _verify_action_evidence(action_rows, store)
        db.commit()
        actions_state = "ready"

        stored_actions = [{
            "id": row.id,
            "event_fingerprint": row.event_fingerprint,
            "source": row.source,
            "event_type": row.event_type,
            "raw_event_type": row.raw_event_type,
            "ratio_raw": row.ratio_raw,
            "normalized_share_multiplier": row.normalized_share_multiplier,
            "ratio_convention": row.ratio_convention,
            "raw_event": row.raw_event,
            "evidence_object_hash": row.evidence_object_hash,
            "independent_evidence_object_hash": row.independent_evidence_object_hash,
            "ex_date": row.ex_date,
            "verification_state": effective_action_verification_state(row),
        } for row in action_rows]
        scopes = {
            row.event_fingerprint: action_scope(event, from_date, to_date, raw_candles[0].candle_date)
            for row, event in zip(action_rows, action_events)
        }
        unresolved = [
            row for row in stored_actions
            if action_blocks_adjustment(row, scopes[row["event_fingerprint"]])
        ]
        bonus_matches = [
            row for row in stored_actions
            if row["event_type"] == "bonus" and row["ex_date"] == EXPECTED_BONUS_DATE
            and row["ratio_raw"] == "1:1"
            and row["normalized_share_multiplier"] is not None
            and Decimal(row["normalized_share_multiplier"]) == Decimal("2")
            and effective_action_verification_state(row) == "verified"
        ]
        known_bonus_ok = len(bonus_matches) == 1
        if not known_bonus_ok:
            actions_state = "needs_review"
            blocker = {
                "code": "corporate_action_independent_verification_required",
                "message": "The expected Reliance 1:1 bonus is not independently verified against the stored Upstox event.",
            }
        action_summaries = [
            {
                "event_id": row.id,
                "raw_event_type": row.raw_event_type,
                "event_type": row.event_type,
                "ratio_raw": row.ratio_raw,
                "normalized_share_multiplier": str(row.normalized_share_multiplier) if row.normalized_share_multiplier is not None else None,
                "ratio_convention": row.ratio_convention,
                "announcement_date": row.announcement_date.isoformat() if row.announcement_date else None,
                "ex_date": row.ex_date.isoformat() if row.ex_date else None,
                "record_date": row.record_date.isoformat() if row.record_date else None,
                "verification_state": effective_action_verification_state(row),
                "scope": scopes[row.event_fingerprint],
                "event_fingerprint": row.event_fingerprint,
                "evidence_object_hash": row.evidence_object_hash,
            } for row in action_rows
        ]

        if unresolved:
            reasons = [f"{row['event_type']} {row['event_fingerprint']}" for row in unresolved]
            validation = _unresolved_validation(stored_actions, "; ".join(reasons), known_bonus_ok)
            adjusted_state = "needs_review"
        else:
            adjusted = build_adjusted_series(
                raw_candles, stored_actions, from_date=from_date, to_date=to_date,
                source="upstox", instrument_key=instrument.instrument_key,
                raw_series_input_hash=raw_input_hash,
            )
            replay_candles = adapter.parse_candles(store.read_bytes(refs["raw_candle_response"]))
            replay = build_adjusted_series(
                replay_candles, stored_actions, from_date=from_date, to_date=to_date,
                source="upstox", instrument_key=instrument.instrument_key,
                raw_series_input_hash=raw_input_hash,
            )
            replay_identical = replay["bytes"] == adjusted["bytes"] and replay["sha256"] == adjusted["sha256"]
            validation = validate_adjusted_series(
                raw_candles, adjusted["payload"], stored_actions,
                replay_identical=replay_identical, known_bonus_ok=known_bonus_ok,
            )
            object_ref = store.put_bytes(adjusted["bytes"])
            refs["adjusted_series"] = object_ref.sha256
            verification_state = "verified" if validation.status == "passed" else "needs_review"
            adjusted_count = _persist_adjusted(
                db, adjusted, raw_candles, company=company, instrument=instrument,
                raw_input_hash=adjusted["payload"]["raw_series_input_hash"], verification_state=verification_state,
            )
            adjusted_state = "ready" if verification_state == "verified" and raw_state == "ready" else (
                "partial" if verification_state == "verified" else "needs_review"
            )

        readiness = derive_readiness_rows(
            db, company_isin=COMPANY_ISIN, from_date=from_date, to_date=to_date,
            candle_dates={c.candle_date for c in raw_candles},
            adjusted_candle_dates={c.candle_date for c in raw_candles} if adjusted_state in {"ready", "partial"} else set(),
            raw_state=raw_state, actions_state=actions_state,
            adjusted_state=adjusted_state, action_count=len(action_rows),
        )
        status = "completed" if validation.status == "passed" else "completed_with_issues"
        report = Stage0Report(
            run_id=job.id,
            job_id=job.id,
            status=status,
            live_upstox_run=bool(getattr(adapter, "is_live", False) and any(k in refs for k in ("raw_candle_response", "corporate_actions_response"))),
            company={
                "name": company.legal_name, "symbol": instrument.trading_symbol,
                "exchange": instrument.exchange, "isin": company.isin,
                "instrument_key": instrument.instrument_key,
            },
            requested_window={"from_date": from_date.isoformat(), "requested_to_date": to_date.isoformat()},
            latest_returned_candle_date=latest_date.isoformat() if latest_date else None,
            counts={"raw_candles": len(raw_candles), "raw_rows_inserted": raw_inserted,
                    "adjusted_candles": adjusted_count, "corporate_actions": len(action_rows)},
            objects=refs,
            corporate_actions=action_summaries,
            validation=validation,
            readiness=readiness,
            blocker=blocker,
            created_at=run_time,
        )
        path = _report_file(settings, report)
        refs["validation_report_path"] = path
        job.output_refs = refs
        job.result_json = _safe_json(report.model_dump(mode="json"))
        job.status = status
        job.error_code = None if status == "completed" else "validation_needs_review"
        job.error_message = None if status == "completed" else "One or more validation checks did not pass."
        job.latest_returned_candle_date = latest_date
        job.updated_at = datetime.now(timezone.utc)
        db.commit()
        return job.result_json

    except Exception as exc:
        db.rollback()
        if isinstance(exc, Phase0Error):
            error_code, error_message = exc.code, str(exc)
        else:
            error_code, error_message = "local_failure", "Unexpected local failure while running Phase 0."
        if error_code in {"403-IP-reputation", "403-ASN"}:
            error_message += "; no alternate fixed egress is configured, so manual review is required."
        try:
            job = db.get(CollectionJob, job_id)
            company = db.get(Company, COMPANY_ISIN)
            instrument = db.get(Instrument, instrument_key) if instrument_key else None
            persisted_raw = db.scalars(select(MarketCandleRaw).where(
                MarketCandleRaw.company_isin == COMPANY_ISIN,
                MarketCandleRaw.timeframe == "1D",
                MarketCandleRaw.source == "upstox",
                MarketCandleRaw.candle_date >= from_date,
                MarketCandleRaw.candle_date <= to_date,
            )).all()
            persisted_dates = {row.candle_date for row in persisted_raw}
            raw_missing = derive_missing_periods(from_date, to_date, persisted_dates)
            raw_state = ("partial" if raw_missing else "ready") if persisted_dates else "failed"

            persisted_actions = db.scalars(select(CorporateAction).where(
                CorporateAction.company_isin == COMPANY_ISIN,
                CorporateAction.source == "upstox",
            )).all()
            fetch_event = db.scalar(select(FetchEvent).where(
                FetchEvent.job_id == job_id,
                FetchEvent.operation == "corporate_actions",
                FetchEvent.outcome == "success",
                FetchEvent.response_object_hash.is_not(None),
            ).order_by(FetchEvent.attempted_at.desc()).limit(1))
            response_fingerprints = set()
            if fetch_event:
                try:
                    actions_body = store.read_bytes(fetch_event.response_object_hash)
                    if digest_bytes(actions_body) != fetch_event.response_sha256:
                        raise DataValidationError("Corporate-action response hash does not match its stored bytes")
                    response_fingerprints = {
                        event.event_fingerprint
                        for event in normalize_action_response(json.loads(actions_body))
                    }
                except (json.JSONDecodeError, UnicodeDecodeError, Phase0Error, OSError, TypeError, AttributeError, ValueError):
                    response_fingerprints = set()
            persisted_fingerprints = {digest_bytes(canonical_json_bytes(row.raw_event)) for row in persisted_actions}
            actions_state = "ready" if fetch_event and response_fingerprints <= persisted_fingerprints else "failed"
            action_count = len(response_fingerprints) if actions_state == "ready" else len(persisted_actions)

            persisted_adjusted = db.scalars(select(MarketCandleAdjusted).where(
                MarketCandleAdjusted.company_isin == COMPANY_ISIN,
                MarketCandleAdjusted.timeframe == "1D",
                MarketCandleAdjusted.source == "upstox",
                MarketCandleAdjusted.policy_version == POLICY_VERSION,
                MarketCandleAdjusted.candle_date >= from_date,
                MarketCandleAdjusted.candle_date <= to_date,
            )).all()
            raw_hashes = {row.raw_response_hash for row in persisted_raw}
            series_cache = {}
            related_adjusted = []
            for row in persisted_adjusted:
                if row.policy_hash != POLICY_HASH or row.series_object_hash not in series_cache:
                    if row.policy_hash != POLICY_HASH:
                        continue
                    try:
                        series_bytes = store.read_bytes(row.series_object_hash)
                        if digest_bytes(series_bytes) != row.series_hash:
                            raise DataValidationError("Adjusted series hash does not match its stored bytes")
                        series_cache[row.series_object_hash] = json.loads(series_bytes)
                    except (OSError, ValueError, Phase0Error, UnicodeDecodeError, TypeError):
                        series_cache[row.series_object_hash] = None
                series = series_cache[row.series_object_hash]
                if (series and series.get("raw_candle_response_hash") in raw_hashes
                        and series.get("raw_series_input_hash") == row.raw_series_input_hash
                        and series.get("policy_version") == row.policy_version
                        and series.get("policy_hash") == row.policy_hash):
                    related_adjusted.append(row)
            verified_adjusted = [row for row in related_adjusted if row.verification_state == "verified"]
            adjusted_dates = {row.candle_date for row in verified_adjusted}
            adjusted_missing = derive_missing_periods(from_date, to_date, adjusted_dates)

            first_date = min(persisted_dates) if persisted_dates else None
            unresolved_actions = [row for row in persisted_actions if action_blocks_adjustment(
                row, action_scope(row, from_date, to_date, first_date),
            )]
            if unresolved_actions:
                adjusted_state = "needs_review"
            elif adjusted_dates:
                adjusted_state = "partial" if adjusted_missing else "ready"
            elif any(row.verification_state == "needs_review" for row in related_adjusted):
                adjusted_state = "needs_review"
            else:
                adjusted_state = "failed"

            latest_date = max(persisted_dates) if persisted_dates else None
            raw_inserted = raw_inserted if raw_committed else 0
            adjusted_count = len(verified_adjusted)
            action_summaries = [{
                "event_id": row.id,
                "raw_event_type": row.raw_event_type,
                "event_type": row.event_type,
                "ratio_raw": row.ratio_raw,
                "normalized_share_multiplier": str(row.normalized_share_multiplier) if row.normalized_share_multiplier is not None else None,
                "ratio_convention": row.ratio_convention,
                "announcement_date": row.announcement_date.isoformat() if row.announcement_date else None,
                "ex_date": row.ex_date.isoformat() if row.ex_date else None,
                "record_date": row.record_date.isoformat() if row.record_date else None,
                "verification_state": row.verification_state,
                "scope": action_scope({"event_type": row.event_type, "ex_date": row.ex_date}, from_date, to_date, first_date),
                "event_fingerprint": row.event_fingerprint,
                "evidence_object_hash": row.evidence_object_hash,
            } for row in persisted_actions]
            readiness = derive_readiness_rows(
                db, company_isin=COMPANY_ISIN, from_date=from_date, to_date=to_date,
                candle_dates=persisted_dates,
                adjusted_candle_dates=adjusted_dates,
                raw_state=raw_state, actions_state=actions_state,
                adjusted_state=adjusted_state, action_count=action_count,
            )
            validation = _failed_validation(error_message)
            report = Stage0Report(
                run_id=job.id, job_id=job.id, status="failed",
                live_upstox_run=bool(getattr(adapter, "is_live", False) and any(k in refs for k in ("raw_candle_response", "corporate_actions_response"))),
                company={
                    "name": company.legal_name,
                    "symbol": instrument.trading_symbol if instrument else "RELIANCE",
                    "exchange": instrument.exchange if instrument else "NSE",
                    "isin": company.isin,
                    "instrument_key": instrument.instrument_key if instrument else None,
                },
                requested_window={"from_date": from_date.isoformat(), "requested_to_date": to_date.isoformat()},
                latest_returned_candle_date=latest_date.isoformat() if latest_date else None,
                counts={"raw_candles": len(persisted_raw), "raw_rows_inserted": raw_inserted,
                        "adjusted_candles": adjusted_count, "corporate_actions": action_count},
                objects=refs,
                corporate_actions=action_summaries,
                validation=validation,
                readiness=readiness,
                blocker={"code": error_code, "message": error_message},
                created_at=run_time,
            )
            refs["validation_report_path"] = _report_file(settings, report)
            job.output_refs = refs
            job.result_json = _safe_json(report.model_dump(mode="json"))
            job.status = "failed"
            job.error_code = error_code
            job.error_message = error_message
            job.latest_returned_candle_date = latest_date
            job.updated_at = datetime.now(timezone.utc)
            db.commit()
            return job.result_json
        except Exception:
            db.rollback()
            raise






