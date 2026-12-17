import re
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Company, CorporateAction, CorporateActionReview
from app.services.approvals import LOCAL_ACTOR
from app.services.canonical import canonical_json_bytes
from app.storage.object_store import LocalObjectStore


MAX_EVIDENCE_BYTES = 5 * 1024 * 1024
SOURCE_KINDS = {"nse", "bse", "issuer", "other_official"}
_SECRET_QUERY = re.compile(r"(?i)(access[_-]?token|api[_-]?key|secret|password|authorization)\s*=")


class ActionReviewError(ValueError):
    pass


class ActionReviewNotFound(ActionReviewError):
    pass


def review_payload(review: CorporateActionReview) -> dict:
    return {
        "id": review.id,
        "corporate_action_id": review.corporate_action_id,
        "company_isin": review.company_isin,
        "event_fingerprint": review.event_fingerprint,
        "decision": review.decision,
        "actor_id": review.actor_id,
        "reason": review.reason,
        "source_kind": review.source_kind,
        "source_title": review.source_title,
        "source_reference": review.source_reference,
        "published_date": review.published_date.isoformat() if review.published_date else None,
        "evidence_sha256": review.evidence_object_hash,
        "evidence_content_type": review.evidence_content_type,
        "evidence_size_bytes": review.evidence_size_bytes,
        "normalized_share_multiplier": str(review.normalized_share_multiplier)
        if review.normalized_share_multiplier is not None else None,
        "ratio_convention": review.ratio_convention,
        "created_at": review.created_at.isoformat(),
    }


def list_action_reviews(db: Session, corporate_action_id: int) -> list[dict]:
    if db.get(CorporateAction, corporate_action_id) is None:
        raise ActionReviewNotFound("Corporate action not found")
    rows = db.scalars(select(CorporateActionReview).where(
        CorporateActionReview.corporate_action_id == corporate_action_id,
    ).order_by(CorporateActionReview.created_at.desc(), CorporateActionReview.id.desc())).all()
    return [review_payload(row) for row in rows]


def list_recent_action_reviews(db: Session, limit: int = 100) -> list[dict]:
    rows = db.execute(select(CorporateActionReview, CorporateAction.event_type, Company.legal_name).join(
        CorporateAction, CorporateAction.id == CorporateActionReview.corporate_action_id,
    ).join(Company, Company.isin == CorporateActionReview.company_isin).order_by(
        CorporateActionReview.created_at.desc(), CorporateActionReview.id.desc(),
    ).limit(limit)).all()
    return [{**review_payload(review), "event_type": event_type, "company_name": company_name}
            for review, event_type, company_name in rows]


def create_action_review(
    db: Session,
    store: LocalObjectStore,
    *,
    corporate_action_id: int,
    decision: str,
    confirmed: bool,
    reason: str | None,
    source_kind: str,
    source_title: str,
    source_reference: str,
    published_date: date | None,
    content_type: str,
    evidence: bytes,
    share_multiplier: Decimal | None = None,
    ratio_convention: str | None = None,
) -> dict:
    if decision not in {"verify", "reject", "defer"}:
        raise ActionReviewError("decision must be verify, reject, or defer")
    if not confirmed:
        raise ActionReviewError("Confirm that the evidence matches the selected event")
    action = db.scalar(select(CorporateAction).where(
        CorporateAction.id == corporate_action_id,
    ).with_for_update())
    if action is None:
        raise ActionReviewNotFound("Corporate action not found")
    if action.event_type == "cash_dividend":
        raise ActionReviewError("Cash dividends do not require price-adjustment verification")
    if action.event_type not in {"bonus", "split", "rights", "demerger", "other"}:
        raise ActionReviewError("This corporate-action type is not supported for review")
    if source_kind not in SOURCE_KINDS:
        raise ActionReviewError("Select an official NSE, BSE, issuer, or other official source")
    source_title = source_title.strip()
    source_reference = source_reference.strip()
    reason = reason.strip() if reason else None
    ratio_convention = ratio_convention.strip() if ratio_convention else None
    if not source_title or len(source_title) > 200 or not source_reference or len(source_reference) > 500:
        raise ActionReviewError("A source title and reference are required")
    if reason and len(reason) > 1000:
        raise ActionReviewError("Review reason exceeds 1,000 characters")
    if decision in {"reject", "defer"} and not reason:
        raise ActionReviewError("A reason is required when rejecting or deferring evidence")
    if _SECRET_QUERY.search(source_reference) or _SECRET_QUERY.search(source_title):
        raise ActionReviewError("Source metadata must not contain credentials or secret query parameters")
    if source_reference.lower().startswith(("http://", "https://")):
        try:
            parsed = urlsplit(source_reference)
        except ValueError:
            raise ActionReviewError("Source link is malformed") from None
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or "upstox" in parsed.hostname.casefold()):
            raise ActionReviewError("Use an HTTPS official-source link without credentials, query strings, or fragments")
    if not evidence or len(evidence) > MAX_EVIDENCE_BYTES:
        raise ActionReviewError("Evidence must be between 1 byte and 5 MiB")
    if decision == "verify" and action.event_type in {"bonus", "split"}:
        try:
            share_multiplier = Decimal(str(share_multiplier))
        except (InvalidOperation, TypeError, ValueError):
            raise ActionReviewError("A verified bonus or split requires a share multiplier") from None
        normalized_multiplier = share_multiplier.normalize() if share_multiplier.is_finite() else share_multiplier
        if (not share_multiplier.is_finite() or share_multiplier <= 0 or normalized_multiplier.adjusted() >= 10
                or normalized_multiplier.as_tuple().exponent < -10 or not ratio_convention
                or len(ratio_convention) > 120):
            raise ActionReviewError("A verified bonus or split requires a positive multiplier and ratio convention")
    elif decision != "verify":
        share_multiplier = None
        ratio_convention = None

    evidence_sha256 = sha256(evidence).hexdigest()
    request_data = {
        "corporate_action_id": action.id,
        "event_fingerprint": action.event_fingerprint,
        "decision": decision,
        "actor_id": LOCAL_ACTOR,
        "reason": reason,
        "source_kind": source_kind,
        "source_title": source_title,
        "source_reference": source_reference,
        "published_date": published_date.isoformat() if published_date else None,
        "evidence_sha256": evidence_sha256,
        "content_type": content_type,
        "share_multiplier": str(share_multiplier) if share_multiplier is not None else None,
        "ratio_convention": ratio_convention,
    }
    request_sha256 = sha256(canonical_json_bytes(request_data)).hexdigest()
    existing = db.scalar(select(CorporateActionReview).where(
        CorporateActionReview.request_sha256 == request_sha256,
    ))
    if existing:
        return review_payload(existing)

    evidence_ref = store.put_bytes(evidence)
    review = CorporateActionReview(
        id=str(uuid4()), corporate_action_id=action.id, company_isin=action.company_isin,
        event_fingerprint=action.event_fingerprint, decision=decision, actor_id=LOCAL_ACTOR,
        reason=reason, source_kind=source_kind, source_title=source_title,
        source_reference=source_reference, published_date=published_date,
        evidence_object_hash=evidence_ref.sha256, evidence_content_type=content_type,
        evidence_size_bytes=evidence_ref.size, normalized_share_multiplier=share_multiplier,
        ratio_convention=ratio_convention, request_sha256=request_sha256,
    )
    db.add(review)
    if decision == "verify":
        action.verification_state = "verified"
        action.independent_evidence_object_hash = evidence_ref.sha256
        if share_multiplier is not None:
            action.normalized_share_multiplier = share_multiplier
            action.ratio_convention = ratio_convention
    else:
        action.verification_state = "needs_review"
        action.independent_evidence_object_hash = None
    db.flush()
    return review_payload(review)
