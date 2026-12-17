from collections import defaultdict
from datetime import date
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session, load_only

from app.models import (
    ApprovalBatch, ApprovalDecision, ApprovalDecisionDetection, Company, TechnicalPatternResult, utc_now,
)
from app.services.canonical import canonical_json_bytes


ACTIVE_STATES = {
    "FORMING", "NEAR_PIVOT", "BREAKOUT_ATTEMPT",
    "BREAKOUT_PRICE_CONFIRMED", "BREAKOUT_VOLUME_CONFIRMED",
}
LOCAL_ACTOR = "local-user"


class ApprovalConflict(ValueError):
    pass


class ApprovalInvalid(ValueError):
    pass


class ApprovalNotFound(ValueError):
    pass


def _detection_ref(row):
    return {
        "identity_sha256": row.identity_sha256,
        "pattern": row.pattern,
        "variant": row.variant,
        "timeframe": row.timeframe,
        "as_of": row.as_of.isoformat(),
        "state": row.state,
        "rulebook_version": row.rulebook_version,
        "rulebook_sha256": row.rulebook_sha256,
        "input_series_sha256": row.input_series_sha256,
        "detected_at": row.detected_at.isoformat(),
        "production_qualification_enabled": row.production_qualification_enabled,
    }


def _snapshot_candidates(db: Session, as_of: date | None):
    if as_of is None:
        as_of = db.scalar(select(func.max(TechnicalPatternResult.as_of)))
    if as_of is None:
        return None, [], []

    rows = db.execute(
        select(TechnicalPatternResult, Company.legal_name)
        .options(load_only(
            TechnicalPatternResult.company_isin, TechnicalPatternResult.identity_sha256,
            TechnicalPatternResult.pattern, TechnicalPatternResult.variant, TechnicalPatternResult.timeframe,
            TechnicalPatternResult.as_of, TechnicalPatternResult.state, TechnicalPatternResult.rulebook_version,
            TechnicalPatternResult.rulebook_sha256, TechnicalPatternResult.input_series_sha256,
            TechnicalPatternResult.detected_at, TechnicalPatternResult.production_qualification_enabled,
        ))
        .join(Company, Company.isin == TechnicalPatternResult.company_isin)
        .where(TechnicalPatternResult.as_of == as_of)
        .order_by(TechnicalPatternResult.company_isin, TechnicalPatternResult.pattern,
                  TechnicalPatternResult.variant, TechnicalPatternResult.identity_sha256)
    ).all()
    identities = [row.identity_sha256 for row, _ in rows]
    reviewed = set(db.scalars(select(ApprovalDecisionDetection.detection_identity).where(
        ApprovalDecisionDetection.detection_identity.in_(identities),
    )).all()) if identities else set()
    company_ids = sorted({row.company_isin for row, _ in rows})
    failed_variants = set()
    if company_ids:
        failures = db.scalars(select(TechnicalPatternResult).where(
            TechnicalPatternResult.company_isin.in_(company_ids),
            TechnicalPatternResult.as_of > as_of,
            TechnicalPatternResult.state == "FAILED",
        )).all()
        failed_variants = {(row.company_isin, row.pattern, row.variant) for row in failures}

    grouped = defaultdict(list)
    names = {}
    excluded = []
    for row, legal_name in rows:
        names[row.company_isin] = legal_name
        if row.identity_sha256 in reviewed:
            continue
        if row.state in ACTIVE_STATES and (row.company_isin, row.pattern, row.variant) not in failed_variants:
            grouped[row.company_isin].append(row)
        else:
            excluded.append({
                "company_isin": row.company_isin,
                "company_name": legal_name,
                "detection_ids": [row.identity_sha256],
                "reason": "superseded_by_failure" if row.state in ACTIVE_STATES else row.state.lower(),
            })

    candidates = [{
        "company_isin": isin,
        "company_name": names[isin],
        "as_of": as_of.isoformat(),
        "detection_ids": [row.identity_sha256 for row in company_rows],
        "detections": [_detection_ref(row) for row in company_rows],
    } for isin, company_rows in sorted(grouped.items())]
    return as_of, candidates, excluded


def list_pending_approvals(db: Session, *, as_of: date | None = None):
    as_of, candidates, excluded = _snapshot_candidates(db, as_of)
    return {
        "as_of": as_of.isoformat() if as_of else None,
        "total_companies": len(candidates),
        "items": candidates,
        "excluded_count": len(excluded),
        "excluded": excluded,
    }


def _batch_payload(batch: ApprovalBatch):
    return {
        "batch_id": batch.id,
        "status": batch.status,
        "decision": batch.decision,
        "actor_id": batch.actor_id,
        "snapshot": batch.snapshot_json,
        "result": batch.result_json,
        "created_at": batch.created_at.isoformat(),
        "decided_at": batch.decided_at.isoformat() if batch.decided_at else None,
    }


def create_approval_snapshot(db: Session, *, idempotency_key: str, as_of: date | None,
                             selected_company_isins: list[str] | None):
    request = {
        "as_of": as_of.isoformat() if as_of else None,
        "selected_company_isins": selected_company_isins,
    }
    request_hash = sha256(canonical_json_bytes(request)).hexdigest()
    previous = db.scalar(select(ApprovalBatch).where(ApprovalBatch.idempotency_key == idempotency_key))
    if previous:
        if previous.request_sha256 != request_hash:
            raise ApprovalConflict("This idempotency key was already used for a different snapshot request")
        return _batch_payload(previous)

    as_of, candidates, excluded = _snapshot_candidates(db, as_of)
    all_candidates = candidates
    if selected_company_isins is not None:
        selected = set(selected_company_isins)
        candidates = [item for item in all_candidates if item["company_isin"] in selected]
        present = {item["company_isin"] for item in all_candidates}
        excluded.extend({
            "company_isin": isin,
            "company_name": db.scalar(select(Company.legal_name).where(Company.isin == isin)),
            "detection_ids": [],
            "reason": "not_pending_in_scope",
        } for isin in sorted(selected - present))
        excluded.extend({
            "company_isin": item["company_isin"],
            "company_name": item["company_name"],
            "detection_ids": item["detection_ids"],
            "reason": "not_selected",
        } for item in all_candidates if item["company_isin"] not in selected)

    # Record every detection visible at snapshot time so later same-day rows stay out of this batch.
    observed_ids = sorted({
        identity
        for identity in db.scalars(select(TechnicalPatternResult.identity_sha256).where(
            TechnicalPatternResult.as_of == as_of,
        )).all()
    }) if as_of else []
    snapshot = {
        "scope": {
            "as_of": as_of.isoformat() if as_of else None,
            "selected_company_isins": selected_company_isins,
            "kind": "selected" if selected_company_isins is not None else "all_pending",
        },
        "snapshot_at": utc_now().isoformat(),
        "company_count": len(candidates),
        "included": candidates,
        "excluded": excluded,
        "observed_detection_ids": observed_ids,
    }
    batch = ApprovalBatch(
        id=str(uuid4()), idempotency_key=idempotency_key, request_sha256=request_hash,
        actor_id=LOCAL_ACTOR, snapshot_json=snapshot, status="prepared", result_json={},
    )
    db.add(batch)
    db.flush()
    return _batch_payload(batch)


def commit_approval_batch(db: Session, *, batch_id: str, decision: str, confirmed: bool,
                          expected_company_count: int, reason: str | None):
    batch = db.get(ApprovalBatch, batch_id)
    if batch is None:
        raise ApprovalNotFound("Approval snapshot not found")
    expected = batch.snapshot_json["company_count"]
    if not confirmed:
        raise ApprovalInvalid("Explicit confirmation is required")
    if expected_company_count != expected:
        raise ApprovalConflict("Confirmed company count does not match the saved snapshot")
    if expected == 0:
        raise ApprovalInvalid("The snapshot contains no pending companies")
    if batch.status == "committed":
        if batch.decision != decision:
            raise ApprovalConflict("This snapshot was already committed with a different decision")
        return _batch_payload(batch)

    included = batch.snapshot_json["included"]
    detection_ids = sorted({identity for item in included for identity in item["detection_ids"]})
    rows = db.scalars(select(TechnicalPatternResult).where(
        TechnicalPatternResult.identity_sha256.in_(detection_ids),
    )).all()
    rows_by_id = {row.identity_sha256: row for row in rows}
    reviewed = set(db.scalars(select(ApprovalDecisionDetection.detection_identity).where(
        ApprovalDecisionDetection.detection_identity.in_(detection_ids),
    )).all())

    saved = []
    excluded_after = []
    for item in included:
        identities = item["detection_ids"]
        if any(identity in reviewed for identity in identities):
            excluded_after.append({"company_isin": item["company_isin"], "detection_ids": identities,
                                   "reason": "already_decided_after_snapshot"})
            continue
        if any(identity not in rows_by_id or rows_by_id[identity].state not in ACTIVE_STATES
               for identity in identities):
            excluded_after.append({"company_isin": item["company_isin"], "detection_ids": identities,
                                   "reason": "no_longer_eligible"})
            continue
        decision_row = ApprovalDecision(
            id=str(uuid4()), batch_id=batch.id, company_isin=item["company_isin"], decision=decision,
            actor_id=LOCAL_ACTOR, reason=reason, detection_refs=item["detections"],
        )
        db.add(decision_row)
        db.flush()
        db.add_all(ApprovalDecisionDetection(
            detection_identity=identity, decision_id=decision_row.id,
            company_isin=item["company_isin"],
        ) for identity in identities)
        saved.append({"company_isin": item["company_isin"], "decision_id": decision_row.id})

    scope_date = batch.snapshot_json["scope"]["as_of"]
    if scope_date:
        current_ids = set(db.scalars(select(TechnicalPatternResult.identity_sha256).where(
            TechnicalPatternResult.as_of == date.fromisoformat(scope_date),
            TechnicalPatternResult.state.in_(ACTIVE_STATES),
        )).all())
        observed = set(batch.snapshot_json["observed_detection_ids"])
        saved_ids = {identity for item in included for identity in item["detection_ids"]}
        added_ids = sorted(current_ids - observed - saved_ids)
        if added_ids:
            added_rows = db.scalars(select(TechnicalPatternResult).where(
                TechnicalPatternResult.identity_sha256.in_(added_ids),
            )).all()
            by_company = defaultdict(list)
            for row in added_rows:
                by_company[row.company_isin].append(row.identity_sha256)
            excluded_after.extend({"company_isin": isin, "detection_ids": ids,
                                   "reason": "discovered_after_snapshot"}
                                  for isin, ids in sorted(by_company.items()))

    batch.status = "committed"
    batch.decision = decision
    batch.decided_at = utc_now()
    batch.result_json = {
        "decision": decision,
        "decisions_saved": saved,
        "decisions_saved_count": len(saved),
        "excluded_after_snapshot": excluded_after,
        "actor_id": LOCAL_ACTOR,
    }
    db.flush()
    return _batch_payload(batch)


def list_approval_batches(db: Session, *, limit: int = 50):
    batches = db.scalars(select(ApprovalBatch).order_by(
        ApprovalBatch.created_at.desc(), ApprovalBatch.id,
    ).limit(limit)).all()
    output = []
    for batch in batches:
        payload = _batch_payload(batch)
        decisions = db.scalars(select(ApprovalDecision).where(
            ApprovalDecision.batch_id == batch.id,
        ).order_by(ApprovalDecision.company_isin)).all()
        payload["decisions"] = [{
            "company_isin": row.company_isin,
            "decision": row.decision,
            "actor_id": row.actor_id,
            "reason": row.reason,
            "detection_refs": row.detection_refs,
            "decided_at": row.decided_at.isoformat(),
        } for row in decisions]
        output.append(payload)
    return output
