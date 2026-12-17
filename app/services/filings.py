from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.adapters.nse_filings import (
    NSEDownload, NSEFilingAdapter, NSEFilingCandidate, parse_financial_document, parse_ixbrl, retry_delay,
)
from app.adapters.registry import create_adapter
from app.core.errors import DataValidationError, ProviderError
from app.core.job_policy import JOB_LEASE_SECONDS, MAX_JOB_ATTEMPTS
from app.core.rate_limit import PersistentPilotRateLimiter
from app.models import CollectionJob, Company, FetchEvent, FinancialFact, SourceDocument
from app.services.canonical import canonical_json_bytes, digest_bytes
from app.services.financial_normalization import normalize_nse_document
from app.storage.object_store import LocalObjectStore


_SOURCE_CIRCUIT = PersistentPilotRateLimiter()


RETRYABLE_FILING_CLASSIFICATIONS = {
    "429", "transient_5xx", "transient_timeout", "transient_transport_error", "circuit_open", "source_busy",
}


@dataclass(frozen=True)
class FilingRunResult:
    status: str
    job_id: str
    source_document_id: str | None = None
    content_sha256: str | None = None
    fact_count: int = 0
    error_code: str | None = None
    retry_after_seconds: float | None = None


def collect_nse_filing(db, store: LocalObjectStore, candidate: NSEFilingCandidate,
                       adapter: NSEFilingAdapter | None = None) -> FilingRunResult:
    adapter = adapter or create_adapter("filing", "nse")
    _ensure_company(db, candidate)
    job, owner = _claim_job(db, candidate)
    if not owner:
        retry_wait = _retry_wait_seconds(db, job)
        document_id = result_document_id(job)
        if job.status == "completed" and document_id:
            document = db.get(SourceDocument, document_id)
            if document is None:
                raise DataValidationError("Completed filing job references a missing source document")
            _verify_source_provenance(document, candidate)
        return FilingRunResult("waiting" if retry_wait else job.status, job.id, result_document_id(job),
                               error_code=job.error_code, retry_after_seconds=retry_wait or None)

    return _collect_claimed_nse_filing(db, store, candidate, job, adapter)


def enqueue_nse_filing(db, candidate) -> FilingRunResult:
    _ensure_company(db, candidate)
    identity = _filing_job_identity(candidate)
    idempotency_key = digest_bytes(canonical_json_bytes(identity))
    job_id = str(uuid.uuid4())
    insert = _insert_for_dialect(db, CollectionJob.__table__).values(
        id=job_id,
        idempotency_key=idempotency_key,
        company_isin=candidate.company_isin,
        source=candidate.source,
        adapter_family="filing",
        operation="discover_download_parse_ixbrl",
        scope=_filing_job_scope(candidate),
        requested_from_date=candidate.period_start or candidate.period_end,
        requested_to_date=candidate.period_end,
        status="queued",
        output_refs={},
        attempts=0,
    ).on_conflict_do_nothing(index_elements=[CollectionJob.__table__.c.idempotency_key]).returning(CollectionJob.__table__.c.id)
    inserted_id = db.execute(insert).scalar_one_or_none()
    db.commit()
    job = db.scalar(select(CollectionJob).where(CollectionJob.idempotency_key == idempotency_key))
    if job is None:
        raise DataValidationError("Queued filing job could not be read after insertion")
    if inserted_id != job_id:
        _verify_filing_job_scope(db, job, candidate)
        if job.status == "failed" and retryable_filing_job(db, job):
            retry_wait = _retry_wait_seconds(db, job)
            if retry_wait > 0:
                return FilingRunResult("waiting", job.id, result_document_id(job),
                                       error_code=job.error_code, retry_after_seconds=retry_wait)
            if job.attempts < MAX_JOB_ATTEMPTS:
                db.execute(update(CollectionJob).where(
                    CollectionJob.id == job.id,
                    CollectionJob.status == "failed",
                    CollectionJob.attempts < MAX_JOB_ATTEMPTS,
                ).values(
                    status="queued", error_code=None, error_message=None, result_json=None,
                    updated_at=datetime.now(timezone.utc),
                ))
                db.commit()
                job = db.get(CollectionJob, job.id)
    if job.status == "completed":
        document = db.get(SourceDocument, result_document_id(job))
        if document is None:
            raise DataValidationError("Completed filing job references a missing source document")
        _verify_source_provenance(document, candidate)
    retry_wait = _retry_wait_seconds(db, job)
    return FilingRunResult("waiting" if retry_wait else job.status, job.id, result_document_id(job),
                           error_code=job.error_code, retry_after_seconds=retry_wait or None)


def _collect_claimed_nse_filing(db, store, candidate, job, adapter):

    source_document = None
    response_classification = None
    lease_owner_id = job.lease_owner_id
    try:
        _lock_active_job_lease(db, job.id, lease_owner_id)
        db.commit()
        half_open_probe = _SOURCE_CIRCUIT.check_allowed(db, source="nse", event_fields={
            "job_id": job.id, "source": "nse", "adapter_family": "filing",
            "operation": "download_ixbrl", "endpoint": job.scope["source_url"],
            "requested_from_date": job.requested_from_date, "requested_to_date": job.requested_to_date,
            "attempt_no": job.attempts, "egress_profile_id": "direct-default",
        })
        download = adapter.download(candidate)
        response_classification = download.classification
        if download.error_code:
            _record_fetch_event(db, job, download, lease_owner_id=lease_owner_id, half_open_probe=half_open_probe)
            raise ProviderError(download.error_code, "NSE filing fetch did not return a parseable document", retryable=download.classification in {"429", "transient_5xx", "transient_timeout", "transient_transport_error"})

        _lock_active_job_lease(db, job.id, lease_owner_id)
        raw_object = store.put_bytes(download.body)
        _record_fetch_event(db, job, download, object_hash=raw_object.sha256, lease_owner_id=lease_owner_id, half_open_probe=half_open_probe)
        _lock_active_job_lease(db, job.id, lease_owner_id)
        source_document = _persist_source_document(db, job, candidate, download, raw_object.sha256)
        facts = parse_financial_document(download.body, candidate)
        parsed_bytes = canonical_json_bytes([_fact_json(fact) for fact in facts])
        parsed_object = store.put_bytes(parsed_bytes)
        job = _lock_active_job_lease(db, job.id, lease_owner_id)
        _persist_facts(db, source_document, candidate, facts)
        source_document.parse_status = "parsed"
        source_document.parsed_object_hash = parsed_object.sha256
        normalize_nse_document(db, source_document)
        job.status = "completed"
        job.error_code = None
        job.error_message = None
        job.result_json = {
            "source_document_id": source_document.id,
            "content_sha256": raw_object.sha256,
            "parsed_object_hash": parsed_object.sha256,
            "fact_count": len(facts),
        }
        job.lease_owner_id = None
        job.lease_expires_at = None
        db.commit()
        return FilingRunResult("completed", job.id, source_document.id, raw_object.sha256, len(facts))
    except Exception as exc:
        db.rollback()
        try:
            job = _lock_active_job_lease(db, job.id, lease_owner_id)
        except _JobLeaseLost:
            db.rollback()
            return FilingRunResult("lease_lost", job.id)
        source_document = db.scalar(select(SourceDocument).where(
            SourceDocument.source == candidate.source,
            SourceDocument.source_document_id == candidate.source_document_id,
            SourceDocument.revision_identity == candidate.revision_identity,
        ))
        if source_document is not None and source_document.parse_status != "parsed":
            source_document.parse_status = "failed"
        paused = response_classification is not None and response_classification.startswith("403-")
        job.status = "paused" if paused else "failed"
        job.error_code = response_classification if paused else exc.code if isinstance(exc, ProviderError) else type(exc).__name__[:80]
        job.error_message = str(exc)[:500] if isinstance(exc, (ProviderError, DataValidationError)) else "Filing collection failed during validation or persistence."
        job.updated_at = datetime.now(timezone.utc)
        job.lease_owner_id = None
        job.lease_expires_at = None
        db.commit()
        return FilingRunResult(job.status, job.id, source_document.id if source_document else None,
                               source_document.content_sha256 if source_document else None,
                               error_code=job.error_code)


def reprocess_nse_filing_source(db, store: LocalObjectStore, source_document_id: str) -> FilingRunResult:
    """Reparse an already stored NSE response without creating another fetch attempt."""
    document = db.scalar(select(SourceDocument).where(SourceDocument.id == source_document_id).with_for_update())
    if document is None or document.source != "nse" or document.storage_key != document.content_sha256:
        raise DataValidationError("NSE source document is missing or has invalid immutable storage identity")
    metadata = (document.metadata_json or {}).get("listing_metadata", {})
    try:
        candidate = NSEFilingCandidate(
            company_isin=document.company_isin,
            company_name=metadata["company_name"],
            exchange=document.exchange,
            source=document.source,
            source_document_id=document.source_document_id,
            source_url=document.source_url,
            document_type=document.document_type,
            reporting_period_label=document.reporting_period_label,
            period_start=document.period_start,
            period_end=document.period_end,
            filing_date=document.filing_date,
            audited_status=document.audited_status,
            accounting_basis=document.accounting_basis,
            revision_identity=document.revision_identity,
        )
    except (KeyError, TypeError) as exc:
        raise DataValidationError("NSE source document has incomplete stored listing metadata") from exc
    _verify_source_provenance(document, candidate, document.content_sha256)
    job = db.scalar(select(CollectionJob).where(CollectionJob.id == document.collection_job_id).with_for_update())
    if job is None or job.source != "nse" or job.adapter_family != "filing" or job.company_isin != document.company_isin:
        raise DataValidationError("NSE source document has no matching filing job")
    if job.status not in {"failed", "completed"}:
        raise DataValidationError("NSE filing can only be reprocessed after its collection attempt has stopped")
    body = store.read_bytes(document.storage_key)
    if digest_bytes(body) != document.content_sha256:
        raise DataValidationError("NSE source document bytes do not match the stored evidence hash")
    try:
        parse_ixbrl(body, candidate)
    except DataValidationError as exc:
        legacy_parser_error = str(exc)
    else:
        legacy_parser_error = None
    facts = parse_financial_document(body, candidate)
    parsed_object = store.put_bytes(canonical_json_bytes([_fact_json(fact) for fact in facts]))
    old_history = (job.result_json or {}).get("reprocessing", {})
    history = old_history or {
        "original_status": job.status,
        "original_error_code": job.error_code,
        "original_error_message": job.error_message,
        "attempts_before_reprocessing": job.attempts,
        "fetch_events_before_reprocessing": db.scalar(select(func.count()).select_from(FetchEvent).where(FetchEvent.job_id == job.id)),
    }
    _persist_facts(db, document, candidate, facts)
    document.parse_status = "parsed"
    document.parsed_object_hash = parsed_object.sha256
    normalize_nse_document(db, document)
    job.status = "completed"
    job.error_code = None
    job.error_message = None
    job.result_json = {
        **(job.result_json or {}),
        "source_document_id": document.id,
        "content_sha256": document.content_sha256,
        "parsed_object_hash": parsed_object.sha256,
        "fact_count": len(facts),
        "reprocessing": {
            **history,
            "method": "immutable_local_source",
            "reason": "content-based NSE filing parser",
            "legacy_ixbrl_parser_error": legacy_parser_error,
        },
    }
    db.commit()
    return FilingRunResult("completed", job.id, document.id, document.content_sha256, len(facts))


def process_claimed_nse_filing(db, store, candidate, job, adapter=None):
    if job.status != "running" or not job.lease_owner_id:
        raise DataValidationError("Filing worker received a job it does not own")
    try:
        _lock_active_job_lease(db, job.id, job.lease_owner_id)
    except _JobLeaseLost:
        db.rollback()
        return FilingRunResult("lease_lost", job.id)
    _verify_filing_job_scope(db, job, candidate)
    db.commit()
    return _collect_claimed_nse_filing(db, store, candidate, job, adapter or create_adapter("filing", "nse"))


def _ensure_company(db, candidate):
    insert = _insert_for_dialect(db, Company.__table__).values(
        isin=candidate.company_isin,
        legal_name=candidate.company_name,
    ).on_conflict_do_nothing(index_elements=[Company.__table__.c.isin])
    db.execute(insert)
    db.commit()


def _claim_job(db, candidate):
    identity = _filing_job_identity(candidate)
    idempotency_key = digest_bytes(canonical_json_bytes(identity))
    job_id = str(uuid.uuid4())
    lease_owner_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    insert = _insert_for_dialect(db, CollectionJob.__table__).values(
        id=job_id,
        idempotency_key=idempotency_key,
        company_isin=candidate.company_isin,
        source=candidate.source,
        adapter_family="filing",
        operation="discover_download_parse_ixbrl",
        scope=_filing_job_scope(candidate),
        requested_from_date=candidate.period_start or candidate.period_end,
        requested_to_date=candidate.period_end,
        status="running",
        lease_owner_id=lease_owner_id,
        lease_expires_at=now + timedelta(seconds=JOB_LEASE_SECONDS),
        output_refs={},
        attempts=1,
    ).on_conflict_do_nothing(index_elements=[CollectionJob.__table__.c.idempotency_key]).returning(CollectionJob.__table__.c.id)
    inserted_id = db.execute(insert).scalar_one_or_none()
    db.commit()
    job = db.scalar(select(CollectionJob).where(CollectionJob.idempotency_key == idempotency_key))
    if inserted_id == job_id:
        return job, True
    if job.status in {"running", "completed", "completed_with_issues", "paused"} or job.attempts >= MAX_JOB_ATTEMPTS:
        return job, False
    if job.status == "failed" and not retryable_filing_job(db, job):
        return job, False
    if _retry_wait_seconds(db, job) > 0:
        return job, False
    claimed = db.execute(update(CollectionJob).where(
        CollectionJob.id == job.id,
        CollectionJob.status == job.status,
        CollectionJob.status.notin_(["running", "completed", "completed_with_issues"]),
    ).values(
        status="running",
        attempts=CollectionJob.attempts + 1,
        error_code=None,
        error_message=None,
        result_json=None,
        lease_owner_id=str(uuid.uuid4()),
        lease_expires_at=datetime.now(timezone.utc) + timedelta(seconds=JOB_LEASE_SECONDS),
        updated_at=datetime.now(timezone.utc),
    ))
    db.commit()
    job = db.get(CollectionJob, job.id)
    return job, claimed.rowcount == 1


def _filing_job_identity(candidate):
    return {
        "source": candidate.source,
        "company_isin": candidate.company_isin,
        "source_document_id": candidate.source_document_id,
        "revision_identity": candidate.revision_identity,
    }


def _filing_job_scope(candidate):
    listing_metadata = {
        "company_isin": candidate.company_isin,
        "company_name": candidate.company_name,
        "source_url": candidate.source_url,
        "reporting_period_label": candidate.reporting_period_label,
        "period_start": candidate.period_start.isoformat() if candidate.period_start else None,
        "period_end": candidate.period_end.isoformat(),
        "filing_date": candidate.filing_date.isoformat(),
        "audited_status": candidate.audited_status,
        "accounting_basis": candidate.accounting_basis,
        "revision_identity": candidate.revision_identity,
    }
    return {
        **_filing_job_identity(candidate),
        "source_url": candidate.source_url,
        "period_end": candidate.period_end.isoformat(),
        "listing_metadata": listing_metadata,
    }


def _verify_filing_job_scope(db, job, candidate):
    scope = job.scope or {}
    stored_metadata = scope.get("listing_metadata")
    if stored_metadata is not None:
        if stored_metadata != _filing_job_scope(candidate)["listing_metadata"]:
            raise DataValidationError("Filing job identity conflicts with submitted listing metadata")
        return
    document = db.scalar(select(SourceDocument).where(
        SourceDocument.source == candidate.source,
        SourceDocument.source_document_id == candidate.source_document_id,
        SourceDocument.revision_identity == candidate.revision_identity,
    ))
    if document is not None:
        _verify_source_provenance(document, candidate)
        return
    if (scope.get("source_url") != candidate.source_url
            or scope.get("period_end") != candidate.period_end.isoformat()
            or job.company_isin != candidate.company_isin):
        raise DataValidationError("Filing job identity conflicts with submitted listing metadata")
    raise DataValidationError("Existing filing job lacks enough stored metadata to safely resume")


def _persist_source_document(db, job, candidate, download, content_hash):
    existing = db.scalar(select(SourceDocument).where(
        SourceDocument.source == candidate.source,
        SourceDocument.source_document_id == candidate.source_document_id,
        SourceDocument.revision_identity == candidate.revision_identity,
    ))
    if existing is not None:
        _verify_source_provenance(existing, candidate, content_hash)
        if existing.parse_status != "parsed":
            existing.parse_status = "pending"
        db.commit()
        return existing

    source_document = SourceDocument(
        id=str(uuid.uuid4()),
        collection_job_id=job.id,
        company_isin=candidate.company_isin,
        exchange=candidate.exchange,
        source=candidate.source,
        source_document_id=candidate.source_document_id,
        source_url=candidate.source_url,
        document_type=candidate.document_type,
        reporting_period_label=candidate.reporting_period_label,
        period_start=candidate.period_start,
        period_end=candidate.period_end,
        filing_date=candidate.filing_date,
        audited_status=candidate.audited_status,
        accounting_basis=candidate.accounting_basis,
        revision_identity=candidate.revision_identity,
        content_sha256=content_hash,
        storage_key=content_hash,
        content_type=download.content_type,
        parse_status="pending",
        metadata_json={
            "adapter_family": "filing",
            "listing_metadata": {
                "company_name": candidate.company_name,
                "reporting_period_label": candidate.reporting_period_label,
                "period_start": candidate.period_start.isoformat() if candidate.period_start else None,
                "period_end": candidate.period_end.isoformat(),
                "filing_date": candidate.filing_date.isoformat(),
                "audited_status": candidate.audited_status,
                "accounting_basis": candidate.accounting_basis,
                "revision_identity": candidate.revision_identity,
            },
        },
    )
    db.add(source_document)
    db.commit()
    return source_document


def _verify_source_provenance(existing, candidate, content_hash=None):
    metadata = (
        existing.company_isin, existing.exchange, existing.source_url, existing.document_type,
        existing.reporting_period_label, existing.period_start, existing.period_end, existing.filing_date,
        existing.audited_status, existing.accounting_basis,
    )
    expected = (
        candidate.company_isin, candidate.exchange, candidate.source_url, candidate.document_type,
        candidate.reporting_period_label, candidate.period_start, candidate.period_end, candidate.filing_date,
        candidate.audited_status, candidate.accounting_basis,
    )
    existing_company_name = existing.metadata_json.get("listing_metadata", {}).get("company_name")
    if (content_hash is not None and existing.content_sha256 != content_hash) or metadata != expected or existing_company_name != candidate.company_name:
        raise DataValidationError("NSE filing identity conflicts with previously stored provenance")


def _persist_facts(db, source_document, candidate, facts):
    for fact in facts:
        identity = {
            "company_isin": candidate.company_isin,
            "source_document_id": candidate.source_document_id,
            "revision_identity": candidate.revision_identity,
            "qname": fact.qname,
            "context_ref": fact.context_ref,
            "unit_ref": fact.unit_ref,
            "dimensions": fact.dimensions,
        }
        identity_hash = digest_bytes(canonical_json_bytes(identity))
        existing = db.scalar(select(FinancialFact).where(FinancialFact.fact_identity_hash == identity_hash))
        values = {
            "source_document_id": source_document.id,
            "company_isin": candidate.company_isin,
            "xbrl_qname": fact.qname,
            "context_ref": fact.context_ref,
            "unit_ref": fact.unit_ref,
            "dimensions": fact.dimensions,
            "raw_label": fact.raw_label,
            "normalized_metric_name": fact.normalized_metric_name,
            "value_raw": fact.value_raw,
            "numeric_value": fact.numeric_value,
            "text_value": fact.text_value,
            "unit": fact.unit,
            "period_start": fact.period_start,
            "period_end": fact.period_end,
            "accounting_basis": candidate.accounting_basis,
            "revision_identity": candidate.revision_identity,
            "source_ref": f"{candidate.source_url}#context={fact.context_ref};unit={fact.unit_ref or ''}",
        }
        if existing is not None:
            if any(getattr(existing, key) != value for key, value in values.items()):
                raise DataValidationError("Stored filing fact conflicts with deterministic recomputation")
            continue
        db.add(FinancialFact(
            source_document_id=source_document.id,
            company_isin=candidate.company_isin,
            fact_identity_hash=identity_hash,
            raw_label=fact.raw_label,
            normalized_metric_name=fact.normalized_metric_name,
            xbrl_qname=fact.qname,
            context_ref=fact.context_ref,
            unit_ref=fact.unit_ref,
            dimensions=fact.dimensions,
            value_raw=fact.value_raw,
            numeric_value=fact.numeric_value,
            text_value=fact.text_value,
            unit=fact.unit,
            period_start=fact.period_start,
            period_end=fact.period_end,
            accounting_basis=candidate.accounting_basis,
            revision_identity=candidate.revision_identity,
            source_ref=f"{candidate.source_url}#context={fact.context_ref};unit={fact.unit_ref or ''}",
        ))
    db.flush()


class _JobLeaseLost(Exception):
    pass


def _lock_active_job_lease(db, job_id, lease_owner_id):
    if not lease_owner_id:
        raise _JobLeaseLost
    now = datetime.now(timezone.utc)
    job = db.scalar(select(CollectionJob).where(
        CollectionJob.id == job_id,
        CollectionJob.status == "running",
        CollectionJob.lease_owner_id == lease_owner_id,
        CollectionJob.lease_expires_at > now,
    ).with_for_update().execution_options(populate_existing=True))
    if job is None:
        raise _JobLeaseLost
    return job


def _record_fetch_event(db, job, download: NSEDownload, object_hash=None, lease_owner_id=None, half_open_probe=False):
    _lock_active_job_lease(db, job.id, lease_owner_id)
    snippet = download.body[:2048]
    snippet_text = snippet.decode("utf-8", errors="ignore").casefold()
    challenge_markers = [marker for marker in ("captcha", "challenge", "akamai", "bot detection") if marker in snippet_text]
    retry_after = download.headers.get("retry-after")
    next_retry = retry_delay(download, job.attempts)
    db.add(FetchEvent(
        job_id=job.id,
        source="nse",
        adapter_family="filing",
        operation="download_ixbrl",
        endpoint=job.scope["source_url"],
        requested_from_date=job.requested_from_date,
        requested_to_date=job.requested_to_date,
        attempt_no=job.attempts,
        outcome="success" if download.error_code is None else "paused" if download.classification == "403-challenge" else "failed",
        http_status=download.status,
        duration_ms=download.duration_ms,
        response_sha256=digest_bytes(download.body) if download.error_code is None else None,
        body_snippet_sha256=digest_bytes(snippet) if snippet else None,
        response_object_hash=object_hash,
        error_class=download.error_class,
        egress_profile_id="direct-default",
        classification_evidence={
            "classifier_version": "nse-filing-v1",
            "classification": download.classification,
            "redacted_response_headers": download.headers,
            "body_snippet_sha256": digest_bytes(snippet) if snippet else None,
            "challenge_markers": challenge_markers,
            "retry_after": retry_after,
            "retry_after_seconds": next_retry,
            "egress_profile_id": "direct-default",
            "circuit_breaker_version": "internal_v1",
            "half_open_probe": half_open_probe,
        },
        attempted_at=datetime.now(timezone.utc),
    ))
    db.flush()
    event = db.scalar(select(FetchEvent).where(FetchEvent.job_id == job.id).order_by(FetchEvent.id.desc()).limit(1))
    _SOURCE_CIRCUIT.record_result(db, event, success=download.error_code is None, error_class=download.error_class)


def _retry_wait_seconds(db, job):
    if job.status != "failed":
        return 0.0
    event = db.scalar(select(FetchEvent).where(FetchEvent.job_id == job.id).order_by(FetchEvent.attempted_at.desc()))
    if event is None:
        return 0.0
    delay = event.classification_evidence.get("retry_after_seconds")
    if delay is None:
        return 0.0
    attempted_at = event.attempted_at
    if attempted_at.tzinfo is None:
        attempted_at = attempted_at.replace(tzinfo=timezone.utc)
    elapsed = (datetime.now(timezone.utc) - attempted_at.astimezone(timezone.utc)).total_seconds()
    return max(0.0, float(delay) - elapsed)


def retryable_filing_job(db, job):
    event = db.scalar(select(FetchEvent).where(
        FetchEvent.job_id == job.id,
    ).order_by(FetchEvent.attempted_at.desc()))
    return bool(
        event
        and event.outcome in {"failed", "blocked"}
        and (event.classification_evidence.get("classification") or event.error_class) in RETRYABLE_FILING_CLASSIFICATIONS
    )


def _fact_json(fact):
    return {
        "raw_label": fact.raw_label,
        "normalized_metric_name": fact.normalized_metric_name,
        "qname": fact.qname,
        "context_ref": fact.context_ref,
        "unit_ref": fact.unit_ref,
        "dimensions": fact.dimensions,
        "value_raw": fact.value_raw,
        "numeric_value": str(fact.numeric_value) if fact.numeric_value is not None else None,
        "text_value": fact.text_value,
        "unit": fact.unit,
        "period_start": fact.period_start.isoformat() if fact.period_start else None,
        "period_end": fact.period_end.isoformat(),
    }


def _insert_for_dialect(db, table):
    inserts = {"postgresql": postgresql_insert, "sqlite": sqlite_insert}
    insert = inserts.get(db.get_bind().dialect.name)
    if insert is None:
        raise RuntimeError("Filing job claims require PostgreSQL or SQLite")
    return insert(table)


def result_document_id(job):
    return (job.result_json or {}).get("source_document_id")
