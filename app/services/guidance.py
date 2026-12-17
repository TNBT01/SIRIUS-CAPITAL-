from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from html.parser import HTMLParser
import unicodedata
import re
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import StorageIntegrityError
from app.models import (
    Company, ManagementGuidanceClaim,
    ManagementGuidanceResolution, NormalizedFinancialRecord, SourceDocument,
)
from app.services.canonical import canonical_json_bytes, digest_bytes
from app.services.fundamental_evaluation import (
    _decimal, _record_rejection_reason, _select_latest_period_records,
)
from app.storage.object_store import LocalObjectStore


GUIDANCE_RESOLUTION_POLICY_VERSION = "guidance_actual_comparison_v1"
GUIDANCE_HISTORY_FLOOR = {"resolved_claims": 8, "distinct_quarters": 6}
_METRICS = {
    "revenue_growth_pct": ("revenue_from_operations", "percent"),
    "profit_growth_pct": ("profit_attributable_to_parent", "percent"),
    "eps_growth_pct": ("eps_basic", "percent"),
    "revenue_amount_inr": ("revenue_from_operations", "INR"),
    "profit_attributable_to_parent_inr": ("profit_attributable_to_parent", "INR"),
    "eps_basic": ("eps_basic", "INR/share"),
}


class GuidanceNotFound(LookupError):
    pass


class GuidanceInvalid(ValueError):
    pass


class _VisibleTextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag.casefold() in {"script", "style", "noscript"}:
            self.hidden_depth += 1

    def handle_endtag(self, tag):
        if tag.casefold() in {"script", "style", "noscript"} and self.hidden_depth:
            self.hidden_depth -= 1

    def handle_data(self, data):
        if not self.hidden_depth:
            self.parts.append(data)


def create_guidance_claim(db: Session, *, company_isin: str, payload, object_store: LocalObjectStore):
    company_isin = company_isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise GuidanceNotFound("Company not found")
    document = db.get(SourceDocument, payload.source_document_id)
    if document is None or document.company_isin != company_isin:
        raise GuidanceNotFound("Source document not found for this company")
    _verified_document_text(document, object_store, payload.source_quote)
    if document.parse_status != "parsed":
        raise GuidanceInvalid("Guidance claims require a parsed source document")
    if document.filing_date > payload.target_period_end:
        raise GuidanceInvalid("The source was published after the target period ended and cannot be entered as forward guidance")
    if payload.accounting_basis != document.accounting_basis and document.accounting_basis in {"standalone", "consolidated"}:
        raise GuidanceInvalid("Claim accounting basis must match the source document")
    if ("://" in payload.source_location
            or re.search(r"(?:access_token|api_key|secret|password)=", payload.source_location, re.I)):
        raise GuidanceInvalid("Source location must be a page, paragraph, slide or timestamp, without URL parameters or credentials")

    supersedes = None
    if payload.supersedes_claim_id:
        supersedes = db.get(ManagementGuidanceClaim, payload.supersedes_claim_id)
        if supersedes is None or supersedes.company_isin != company_isin:
            raise GuidanceNotFound("Earlier guidance claim not found for this company")
        if (supersedes.metric_concept != payload.metric_concept
                or supersedes.accounting_basis != payload.accounting_basis
                or supersedes.target_period_start != payload.target_period_start
                or supersedes.target_period_end != payload.target_period_end):
            raise GuidanceInvalid("A revised or withdrawn claim must retain the prior metric, basis and target period")
        prior_document = db.get(SourceDocument, supersedes.source_document_id)
        if prior_document and document.filing_date < prior_document.filing_date:
            raise GuidanceInvalid("A revision source cannot predate the claim it supersedes")

    unit = _METRICS[payload.metric_concept][1]
    values = {
        "company_isin": company_isin,
        "source_document_id": document.id,
        "source_evidence_sha256": document.content_sha256,
        "source_quote": payload.source_quote,
        "source_location": payload.source_location,
        "metric_concept": payload.metric_concept,
        "comparison_operator": payload.comparison_operator,
        "target_value": payload.target_value,
        "target_upper_value": payload.target_upper_value,
        "canonical_unit": unit,
        "accounting_basis": payload.accounting_basis,
        "baseline_period_start": payload.baseline_period_start,
        "baseline_period_end": payload.baseline_period_end,
        "target_period_start": payload.target_period_start,
        "target_period_end": payload.target_period_end,
        "target_period_type": payload.target_period_type,
        "guidance_change": payload.guidance_change,
        "assumptions": payload.assumptions,
        "supersedes_claim_id": payload.supersedes_claim_id,
    }
    identity_payload = {
        key: value.isoformat() if isinstance(value, date) else str(value) if isinstance(value, Decimal) else value
        for key, value in values.items()
    }
    identity = digest_bytes(canonical_json_bytes(identity_payload))
    existing = db.scalar(select(ManagementGuidanceClaim).where(
        ManagementGuidanceClaim.claim_identity_sha256 == identity,
    ))
    if existing:
        return guidance_claim_payload(db, existing)
    row = ManagementGuidanceClaim(
        id=str(uuid4()), claim_identity_sha256=identity, **values,
        actor_id="local-user", created_at=datetime.now(timezone.utc),
    )
    db.add(row)
    db.flush()
    return guidance_claim_payload(db, row)


def resolve_guidance_claim(db: Session, *, claim_id: str, object_store: LocalObjectStore):
    claim = db.get(ManagementGuidanceClaim, claim_id)
    if claim is None:
        raise GuidanceNotFound("Guidance claim not found")
    successor = db.scalar(select(ManagementGuidanceClaim).where(
        ManagementGuidanceClaim.supersedes_claim_id == claim.id,
    ).order_by(ManagementGuidanceClaim.created_at.desc(), ManagementGuidanceClaim.id.desc()))
    if successor:
        status = "withdrawn" if successor.guidance_change == "withdrawn" else "revised"
        return _store_resolution(db, claim, status=status, reason=f"superseded_by:{successor.id}",
                                 actual_value=None, records=[], evidence=[])
    if claim.guidance_change == "withdrawn":
        return _store_resolution(db, claim, status="withdrawn", reason="guidance_withdrawn",
                                 actual_value=None, records=[], evidence=[])
    today = datetime.now(timezone.utc).date()
    if claim.target_period_end >= today:
        return _store_resolution(db, claim, status="open", reason="target_period_not_elapsed",
                                 actual_value=None, records=[], evidence=[])

    concept, unit = _METRICS[claim.metric_concept]
    query = select(NormalizedFinancialRecord).where(
        NormalizedFinancialRecord.company_isin == claim.company_isin,
        NormalizedFinancialRecord.accounting_basis == claim.accounting_basis,
        NormalizedFinancialRecord.financial_concept == concept,
    ).order_by(NormalizedFinancialRecord.period_end, NormalizedFinancialRecord.id)
    records = db.scalars(query).all()
    document_ids = {row.source_document_id for row in records if row.source_document_id}
    documents = {row.id: row for row in db.scalars(select(SourceDocument).where(
        SourceDocument.id.in_(document_ids),
    )).all()} if document_ids else {}
    # Financial reconciliation is loaded separately so unresolved source pairs cannot supply actuals.
    from app.models import FinancialReconciliation
    record_ids = [row.id for row in records]
    reconciliations = db.scalars(select(FinancialReconciliation).where(
        (FinancialReconciliation.provider_record_id.in_(record_ids)
         | FinancialReconciliation.filing_record_id.in_(record_ids)) if record_ids else False,
    )).all()
    by_record = defaultdict(list)
    for item in reconciliations:
        by_record[item.provider_record_id].append(item)
        by_record[item.filing_record_id].append(item)
    integrity = {}
    verified = []
    for row in records:
        reason = _record_rejection_reason(
            row, company_isin=claim.company_isin, accounting_basis=claim.accounting_basis,
            document=documents.get(row.source_document_id), reconciliations=by_record.get(row.id, []),
            object_store=object_store, document_integrity=integrity,
        )
        if reason is None:
            verified.append(row)
    selected, conflicts = _select_latest_period_records(verified)
    current = next((row for row in selected if row.period_start == claim.target_period_start
                    and row.period_end == claim.target_period_end and row.period_type == claim.target_period_type), None)
    if current is None:
        status = "incomparable" if conflicts or any(
            row.period_end == claim.target_period_end for row in verified
        ) else "unresolved"
        reason = "conflicting_or_nonmatching_actual_period" if status == "incomparable" else "no_verified_actual_for_target_period"
        return _store_resolution(db, claim, status=status, reason=reason,
                                 actual_value=None, records=[], evidence=[])
    if current.canonical_unit != ("INR/share" if concept == "eps_basic" else "INR") or current.currency != "INR":
        return _store_resolution(db, claim, status="incomparable", reason="actual_unit_mismatch",
                                 actual_value=None, records=[], evidence=[])

    actual_records = [current]
    actual = _decimal(current.canonical_value)
    if claim.metric_concept in {"revenue_growth_pct", "profit_growth_pct", "eps_growth_pct"}:
        prior = next((row for row in selected if row.period_start == claim.baseline_period_start
                      and row.period_end == claim.baseline_period_end and row.period_type == claim.target_period_type), None)
        comparable_dates = prior is not None and (
            prior.period_start.month, prior.period_start.day, prior.period_end.month, prior.period_end.day
        ) == (
            current.period_start.month, current.period_start.day, current.period_end.month, current.period_end.day
        )
        if not comparable_dates or _decimal(prior.canonical_value) <= 0 or actual < 0:
            return _store_resolution(db, claim, status="incomparable", reason="baseline_missing_or_non_comparable",
                                     actual_value=None, records=[current], evidence=[_actual_evidence(current)])
        actual = (actual / _decimal(prior.canonical_value) - Decimal(1)) * Decimal(100)
        actual_records.append(prior)
    if claim.comparison_operator == "exact":
        return _store_resolution(db, claim, status="incomparable", reason="exact_guidance_tolerance_not_approved",
                                 actual_value=actual, records=actual_records,
                                 evidence=[_actual_evidence(row) for row in actual_records])
    lower = Decimal(claim.target_value)
    upper = Decimal(claim.target_upper_value) if claim.target_upper_value is not None else None
    met = (actual >= lower if claim.comparison_operator == "minimum"
           else actual <= lower if claim.comparison_operator == "maximum"
           else lower <= actual <= upper)
    return _store_resolution(
        db, claim, status="met" if met else "missed", reason=None,
        actual_value=actual, records=actual_records,
        evidence=[_actual_evidence(row) for row in actual_records],
    )


def list_guidance_claims(db: Session, *, company_isin: str):
    claims = db.scalars(select(ManagementGuidanceClaim).where(
        ManagementGuidanceClaim.company_isin == company_isin.strip().upper(),
    ).order_by(ManagementGuidanceClaim.target_period_end, ManagementGuidanceClaim.created_at,
               ManagementGuidanceClaim.id)).all()
    current_resolutions = {}
    if claims:
        rows = db.scalars(select(ManagementGuidanceResolution).where(
            ManagementGuidanceResolution.claim_id.in_([row.id for row in claims]),
        ).order_by(ManagementGuidanceResolution.evaluated_at, ManagementGuidanceResolution.id)).all()
        for row in rows:
            current_resolutions[row.claim_id] = row
    withdrawn_claim_ids = {row.supersedes_claim_id for row in claims if row.guidance_change == "withdrawn"}
    successors = {row.supersedes_claim_id: row for row in claims if row.supersedes_claim_id}
    items = []
    resolved = []
    for row in claims:
        resolution = current_resolutions.get(row.id)
        if row.id in withdrawn_claim_ids:
            status, reason = "withdrawn", "superseded_by_withdrawal"
        elif row.id in successors:
            status, reason = "revised", f"superseded_by:{successors[row.id].id}"
        elif resolution:
            status, reason = resolution.status, resolution.reason
        elif row.guidance_change == "withdrawn":
            status, reason = "withdrawn", "guidance_withdrawn"
        elif row.target_period_end >= datetime.now(timezone.utc).date():
            status, reason = "open", "target_period_not_elapsed"
        else:
            status, reason = "unresolved", "actual_comparison_not_run"
        payload = _claim_payload(row, status=status, reason=reason, resolution=resolution)
        items.append(payload)
        if status in {"met", "missed"} and row.target_period_type == "quarterly":
            resolved.append(row)
    quarters = {row.target_period_end.isoformat() for row in resolved}
    floor_met = len(resolved) >= GUIDANCE_HISTORY_FLOOR["resolved_claims"] and len(quarters) >= GUIDANCE_HISTORY_FLOOR["distinct_quarters"]
    return {
        "company_isin": company_isin.strip().upper(),
        "total_claims": len(items),
        "items": items,
        "reliability_indicator": {
            "status": "score_method_not_approved" if floor_met else "insufficient_history",
            "resolved_comparable_claims": len(resolved),
            "distinct_resolved_quarters": len(quarters),
            "minimum_resolved_claims": GUIDANCE_HISTORY_FLOOR["resolved_claims"],
            "minimum_distinct_quarters": GUIDANCE_HISTORY_FLOOR["distinct_quarters"],
            "value": None,
        },
    }


def guidance_claim_payload(db: Session, claim: ManagementGuidanceClaim):
    resolution = db.scalar(select(ManagementGuidanceResolution).where(
        ManagementGuidanceResolution.claim_id == claim.id,
    ).order_by(ManagementGuidanceResolution.evaluated_at.desc(), ManagementGuidanceResolution.id.desc()).limit(1))
    successor = db.scalar(select(ManagementGuidanceClaim).where(
        ManagementGuidanceClaim.supersedes_claim_id == claim.id,
    ).order_by(ManagementGuidanceClaim.created_at.desc()).limit(1))
    status = "withdrawn" if successor and successor.guidance_change == "withdrawn" else (
        "revised" if successor else resolution.status if resolution else
        "open" if claim.target_period_end >= datetime.now(timezone.utc).date() else "unresolved"
    )
    return _claim_payload(claim, status=status, reason=resolution.reason if resolution else None,
                          resolution=resolution)


def _verified_document_text(document, object_store, quote):
    if (document.parse_status != "parsed" or document.storage_key != document.content_sha256
            or not document.content_sha256):
        raise GuidanceInvalid("Guidance evidence must reference a parsed document with an immutable content hash")
    try:
        body = object_store.read_bytes(document.content_sha256)
    except (OSError, ValueError, StorageIntegrityError) as exc:
        raise GuidanceInvalid("Stored source document is unavailable or failed its hash check") from exc
    content_type = document.content_type.casefold()
    try:
        raw_text = body.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise GuidanceInvalid("Document text cannot be verified with the supported local decoder") from exc
    if content_type in {"text/html", "application/xhtml+xml"}:
        parser = _VisibleTextParser()
        parser.feed(raw_text)
        source_text = " ".join(parser.parts)
    elif content_type.startswith("text/"):
        source_text = raw_text
    else:
        raise GuidanceInvalid("Quoted guidance verification currently supports parsed HTML or plain-text documents")
    if _normalize_quote(quote) not in _normalize_quote(source_text):
        raise GuidanceInvalid("The quoted passage was not found in the hash-verified source document")
    return document.content_sha256


def _normalize_quote(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _actual_evidence(row):
    return {
        "record_id": row.id,
        "financial_concept": row.financial_concept,
        "period_start": row.period_start.isoformat() if row.period_start else None,
        "period_end": row.period_end.isoformat(),
        "source_document_id": row.source_document_id,
        "source_evidence_sha256": row.source_evidence_hash,
        "value": str(row.canonical_value),
        "unit": row.canonical_unit,
    }


def _store_resolution(db, claim, *, status, reason, actual_value, records, evidence):
    source_snapshot = {
        "claim_identity_sha256": claim.claim_identity_sha256,
        "status": status,
        "reason": reason,
        "actual_value": str(actual_value) if actual_value is not None else None,
        "actual_record_ids": sorted(row.id for row in records),
        "actual_evidence": evidence,
        "policy_version": GUIDANCE_RESOLUTION_POLICY_VERSION,
    }
    key = digest_bytes(canonical_json_bytes(source_snapshot))
    existing = db.scalar(select(ManagementGuidanceResolution).where(
        ManagementGuidanceResolution.resolution_key == key,
    ))
    if existing:
        return _resolution_payload(existing)
    result = ManagementGuidanceResolution(
        id=str(uuid4()), resolution_key=key, claim_id=claim.id, status=status, reason=reason,
        actual_value=actual_value, actual_record_ids=sorted(row.id for row in records),
        actual_evidence=evidence, policy_version=GUIDANCE_RESOLUTION_POLICY_VERSION,
        evaluated_at=datetime.now(timezone.utc),
    )
    db.add(result)
    db.flush()
    return _resolution_payload(result)


def _resolution_payload(row):
    return {"status": row.status, "reason": row.reason,
            "actual_value": str(row.actual_value) if row.actual_value is not None else None,
            "actual_record_ids": row.actual_record_ids, "actual_evidence": row.actual_evidence,
            "policy_version": row.policy_version, "evaluated_at": row.evaluated_at.isoformat()}


def _claim_payload(row, *, status, reason, resolution):
    return {
        "claim_id": row.id,
        "source_document_id": row.source_document_id,
        "source_evidence_sha256": row.source_evidence_sha256,
        "source_quote": row.source_quote,
        "source_location": row.source_location,
        "metric_concept": row.metric_concept,
        "comparison_operator": row.comparison_operator,
        "target_value": str(row.target_value) if row.target_value is not None else None,
        "target_upper_value": str(row.target_upper_value) if row.target_upper_value is not None else None,
        "canonical_unit": row.canonical_unit,
        "accounting_basis": row.accounting_basis,
        "baseline_period_start": row.baseline_period_start.isoformat() if row.baseline_period_start else None,
        "baseline_period_end": row.baseline_period_end.isoformat() if row.baseline_period_end else None,
        "target_period_start": row.target_period_start.isoformat(),
        "target_period_end": row.target_period_end.isoformat(),
        "target_period_type": row.target_period_type,
        "guidance_change": row.guidance_change,
        "assumptions": row.assumptions,
        "supersedes_claim_id": row.supersedes_claim_id,
        "actor_id": row.actor_id,
        "created_at": row.created_at.isoformat(),
        "status": status,
        "status_reason": reason,
        "resolution": _resolution_payload(resolution) if resolution else None,
    }
