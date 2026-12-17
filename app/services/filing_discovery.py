"""Candidate-driven official filing jobs with immutable index and document evidence."""
import gzip
import json
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from urllib.parse import quote
from decimal import Decimal

import httpx
import pymupdf
from sqlalchemy import select

from app.adapters.filing_indexes import (
    DATE, EXCHANGE_INDEXES, ISSUER_DIRECTORIES, BSE_REGISTRY, BSE_JSON_INDEXES, registry_entries, NSE_JSON_INDEXES, nse_registry_entries, directory_entries, feed_entries, filing_date, permitted_url, issuer_index_links,
)
from app.adapters.nse_filings import (
    MAX_DOCUMENT_BYTES, NSEDownload, NSEFilingCandidate, parse_financial_document, secure_xml,
    indas_tables, _basis, _audit, IXBRLFact, _InlineXBRLParser,
)
from app.core.errors import DataValidationError
from app.models import CollectionJob, Company, Instrument, SourceRateLock
from app.services.canonical import canonical_json_bytes, digest_bytes
from app.services.filings import (
    FilingRunResult, _JobLeaseLost, _fact_json, _insert_for_dialect, _lock_active_job_lease,
    _persist_facts, _persist_source_document,
)
from app.services.financial_normalization import normalize_nse_document
from app.storage.object_store import LocalObjectStore

DISCOVER = "discover_official_filing_index"
EXTRACT = "extract_discovered_filing"
PARSER_REVISION = "financial_pdf_ocr_v5_structured"


def _queue(db, isin, source, operation, day, scope, identity):
    key = digest_bytes(canonical_json_bytes([isin, source, operation, identity]))
    db.execute(_insert_for_dialect(db, CollectionJob.__table__).values(
        id=str(uuid.uuid4()), idempotency_key=key, company_isin=isin, source=source,
        adapter_family="filing", operation=operation, scope=scope, requested_from_date=day,
        requested_to_date=day, status="queued", attempts=0, output_refs={},
    ).on_conflict_do_nothing(index_elements=["idempotency_key"]))
    job = db.scalar(select(CollectionJob).where(CollectionJob.idempotency_key == key))
    return {"job_id": job.id, "dataset": operation, "source": source, "status": job.status}


def enqueue_discovery(db, isin, day):
    indexes = dict(EXCHANGE_INDEXES)
    if isin in ISSUER_DIRECTORIES:
        indexes["issuer"] = (ISSUER_DIRECTORIES[isin][0],)
    jobs = [_queue(db, isin, source, DISCOVER, day, {"url": url}, [url, day.isoformat()])
            for source, urls in indexes.items() for url in urls]
    rejected = db.scalars(select(CollectionJob).where(
        CollectionJob.company_isin == isin, CollectionJob.operation == EXTRACT,
        CollectionJob.status == "failed", CollectionJob.error_code == "DataValidationError",
        CollectionJob.error_message.in_((
            "Publication date or reporting period is unavailable or inconsistent",
            "No issuer-matched financial PDF table with explicit basis, units and filing period",
        )),
        CollectionJob.requested_to_date <= day, CollectionJob.source == "issuer",
        CollectionJob.output_refs["document_hash"].as_string().is_not(None),
    )).all()
    for prior in rejected:
        if prior.scope.get("parser_revision") == PARSER_REVISION:
            continue
        scope = {**prior.scope, "parser_revision": PARSER_REVISION, "cached_job_id": prior.id}
        jobs.append(_queue(db, isin, prior.source, EXTRACT, day, scope, [prior.company_isin, prior.scope["url"], prior.output_refs["document_hash"], scope["parser_revision"]]))
    return list({job["job_id"]: job for job in jobs}.values())


def _fetch(url, limit, *, index, prefix=b"", etag=None, checkpoint=None):
    headers = {"Accept-Encoding": "identity"}
    if prefix and etag:
        headers.update({"Range": f"bytes={len(prefix)}-", "If-Range": etag})
    with httpx.stream("GET", url, headers=headers, timeout=httpx.Timeout(20, connect=8), follow_redirects=False) as response:
        response.raise_for_status()
        mime = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        types = {"application/json", "text/xml", "application/xml", "text/html", "application/xhtml+xml", "application/rss+xml"}
        if not index:
            types.update({"application/pdf", "application/octet-stream", "application/xbrl+xml"})
        if mime not in types:
            raise DataValidationError("Unexpected filing response content type")
        validator = response.headers.get("ETag", "")
        body = bytearray()
        size = None
        length = response.headers.get("Content-Length")
        if length is not None:
            if not re.fullmatch(r"[0-9]+", length) or int(length) > limit:
                raise DataValidationError("Invalid or oversized filing Content-Length")
        if response.status_code == 206:
            span = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
            if (not prefix or not span or int(span[1]) != len(prefix) or validator != etag
                    or int(span[2]) + 1 != int(span[3]) or int(span[3]) > limit):
                raise DataValidationError("Invalid range or changed validator on resumed filing")
            body.extend(prefix)
            size = int(span[3])
        elif response.status_code != 200:
            raise DataValidationError("Unexpected filing response status")
        elif length is not None and response.headers.get("Content-Encoding", "identity") == "identity":
            size = int(length)
        try:
            for chunk in response.iter_bytes(chunk_size=65536):
                if len(body) + len(chunk) > limit:
                    raise DataValidationError("Filing response exceeds byte limit")
                body.extend(chunk)
            if size is not None and len(body) != size:
                raise httpx.ReadError("Incomplete filing response")
        except httpx.TransportError:
            if (checkpoint and body and re.fullmatch(r'"[^"\r\n]+"', validator)
                    and response.headers.get("Content-Encoding", "identity") == "identity"):
                checkpoint(bytes(body), validator)
            raise
    return bytes(body), mime


@lru_cache(maxsize=1)
def _bse_codes(root, evidence_hash):
    rows = json.loads(gzip.decompress(LocalObjectStore(root).read_bytes(evidence_hash)))
    codes = {}
    for row in rows:
        isin = row.get("isin")
        code = str(row.get("exchange_token", ""))
        if (isin and row.get("exchange") == "BSE" and row.get("segment") == "BSE_EQ"
                and row.get("instrument_key") == f"BSE_EQ|{isin}" and re.fullmatch(r"[0-9]{6}", code)):
            codes.setdefault(isin, set()).add(code)
    return {isin: next(iter(values)) for isin, values in codes.items() if len(values) == 1}


def _discover(db, store, job, owner, symbol):
    source, isin, day = job.source, job.company_isin, job.requested_to_date
    url = job.scope["url"]
    expected = ISSUER_DIRECTORIES.get(isin, (None,))[0] if source == "issuer" else None
    if url not in EXCHANGE_INDEXES.get(source, ()) and url != expected:
        if source != "issuer" or not permitted_url(source, isin, url):
            raise DataValidationError("Unrecognized financial filing index")
        parent = job.scope.get("parent_url")
        if not parent or not permitted_url(source, isin, parent) or url not in issuer_index_links(
                store.read_bytes(job.scope["parent_hash"]), isin, parent):
            raise DataValidationError("Issuer directory link has no retained parent evidence")
    bse_code = None
    if source == "bse":
        master = db.scalar(select(CollectionJob).where(
            CollectionJob.operation == "refresh_instrument_mappings",
            CollectionJob.result_json["instrument_masters"]["BSE"]["object_hash"].as_string().is_not(None),
        ).order_by(CollectionJob.updated_at.desc()).limit(1))
        if master:
            bse_code = _bse_codes(str(store.root), master.result_json["instrument_masters"]["BSE"]["object_hash"]).get(isin)
        if not bse_code:
            raise DataValidationError("BSE scrip code has no unique ISIN mapping in the retained exchange master")
    scope_url = url
    is_registry = url in BSE_JSON_INDEXES
    is_nse_registry = url in NSE_JSON_INDEXES
    if is_nse_registry:
        url = url + "&symbol=" + quote(symbol, safe="")
    if is_registry:
        url = url + "?" + BSE_JSON_INDEXES[scope_url][0] + "=" + bse_code
    cached = db.scalar(select(CollectionJob).where(
        CollectionJob.operation == DISCOVER, CollectionJob.source == source,
        CollectionJob.requested_to_date == day, CollectionJob.scope["url"].as_string() == scope_url,
        *([CollectionJob.company_isin == isin] if is_registry or is_nse_registry else []),
        CollectionJob.output_refs["index_hash"].as_string().is_not(None),
    ).limit(1))
    if cached:
        index_hash = cached.output_refs["index_hash"]
        body = store.read_bytes(index_hash)
    else:
        body, _ = _fetch(url, 8 * 1024 * 1024, index=True)
        index_hash = store.put_bytes(body).sha256
    job = _lock_active_job_lease(db, job.id, owner)
    job.output_refs = {"index_hash": index_hash}
    db.commit()
    entries = (nse_registry_entries(body, isin, symbol, day, NSE_JSON_INDEXES[scope_url]) if is_nse_registry else
               registry_entries(body, isin, bse_code, day, BSE_JSON_INDEXES[scope_url][1]) if is_registry else
               directory_entries(body, isin, day, url) if source == "issuer" else
               feed_entries(body, source, isin, symbol, bse_code, day, url))
    job = _lock_active_job_lease(db, job.id, owner)
    jobs = []
    depth = job.scope.get("depth", 0)
    if source == "issuer" and depth < 2:
        for child in issuer_index_links(body, isin, url):
            if child in {expected, job.scope.get("parent_url")}:
                continue
            child_scope = {"url": child, "parent_url": url, "parent_hash": index_hash, "depth": depth + 1}
            jobs.append(_queue(db, isin, source, DISCOVER, day, child_scope, [child, day.isoformat()])["job_id"])
    indexes = len(jobs)
    for entry in entries:
        scope = {**entry, "index_hash": index_hash, "index_url": url}
        jobs.append(_queue(db, isin, source, EXTRACT, day, scope, entry)["job_id"])
    return {"index_hash": index_hash, "directories_identified": indexes,
            "documents_identified": len(set(jobs[indexes:])), "document_jobs": list(dict.fromkeys(jobs))}


def _metadata(body, job, name, symbol):
    scope = job.scope
    published = filing_date(scope.get("published"))
    end = filing_date(scope.get("period_end"))
    kind = scope["kind"]
    if body.startswith(b"%PDF-"):
        with pymupdf.open(stream=body, filetype="pdf") as document:
            if document.needs_pass or len(document) > 1500:
                raise DataValidationError("Encrypted or oversized financial PDF")
            cover = " ".join(document[0].get_text().split())
            if not cover:
                from app.adapters.financial_pdf import scanned_page
                with scanned_page(document[0]) as scanned:
                    cover = " ".join(scanned[0].get_text().split())
        if published is None:
            cover = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", cover, flags=re.I)
            stamp = re.search(r"(" + DATE + r")\s+(?:To,?\s+)?(?:The Manager,?\s+)?(?:Department of Corporate Services?,?\s+|Listing Department,?\s+)?(?:BSE Limited|National Stock Exchange)", cover, re.I)
            if not stamp and re.search(r"BSE Limited|National Stock Exchange", cover, re.I):
                stamp = re.search(r"Outcome of Board Meeting held today\s+i\.e\.\s*(" + DATE + ")", cover, re.I)
            published = filing_date(stamp[1]) if stamp else None
        match = re.search(r"(?:quarter|year|months?)\s+ended\s+(" + DATE + ")", cover, re.I)
        cover_end = filing_date(match[1]) if match else None
        if end and cover_end and end != cover_end:
            raise DataValidationError("Index and filing cover disagree on reporting period")
        end = end or cover_end
        audited = re.search(r"\b(unaudited|audited)\s+(?:(?:standalone|consolidated)\s+)?financial results", cover, re.I)
        audit = audited[1].lower() if audited else "unavailable"
        document_type = "annual_report_pdf" if kind == "annual" else "shareholding_pdf" if kind == "shareholding" else "financial_results_pdf"
        bases = ["consolidated", "standalone"] if kind != "shareholding" else ["ownership"]
    elif re.search(br"<ix:(?:nonfraction|nonnumeric)\b", body, re.I):
        parser = _InlineXBRLParser()
        parser.feed(body.decode("utf-8-sig"))
        parser.close()
        metadata = {}
        for fact in parser.facts:
            if fact["tag"] == "ix:nonnumeric":
                key = fact["qname"].split(":")[-1].lower()
                metadata.setdefault(key, set()).add(fact["value_raw"].strip())
        filing_dates = {filing_date(v) for k in ("dateoffiling", "dateofsubmission")
                        for v in metadata.get(k, ())}
        if published is None and len(filing_dates) == 1:
            published = filing_dates.pop()
        ends = {filing_date(v) for k in ("dateofendofreportingperiod", "quarterended") for v in metadata.get(k, ())}
        if end is None and len(ends) == 1:
            end = ends.pop()
        bases = {"ownership"} if kind == "shareholding" else {
            v.lower() for k, values in metadata.items() if "standaloneorconsolidated" in k for v in values
            if v.lower() in {"standalone", "consolidated"}}
        if len(bases) != 1:
            raise DataValidationError("Inline XBRL accounting basis is ambiguous")
        audit, document_type = "unavailable", "shareholding_ixbrl" if kind == "shareholding" else "financial_ixbrl"
    elif re.search(br"<(?:html|table)\b", body[:65536], re.I):
        _, metadata = indas_tables(body.decode("utf-8-sig"))
        if metadata.get("isin", "").upper() != job.company_isin:
            raise DataValidationError("HTML statement has no matching issuer ISIN")
        report_end = filing_date(metadata.get("date of end of reporting period")
                                 or metadata.get("date of end of reporting period for the quarter ended"))
        if end and report_end and report_end != end:
            raise DataValidationError("HTML statement and listing reporting dates disagree")
        end = end or report_end
        published = published or filing_date(metadata.get("date of filing") or metadata.get("date of submission"))
        bases = {_basis(metadata.get("nature of report standalone or consolidated", ""))}
        audit = _audit(metadata.get("whether results are audited or unaudited for the quarter ended", ""))
        document_type = "financial_results_html"
    else:
        root = secure_xml(body)
        if root.tag != "{http://www.xbrl.org/2003/instance}xbrl":
            raise DataValidationError("Discovery requires a supported XBRL instance or financial PDF")
        tags = [(e.tag.rsplit("}", 1)[-1].lower(), (e.text or "").strip()) for e in root.iter()]
        ends = {filing_date(value) for tag, value in tags if tag in {"dateofendofreportingperiod", "enddateofreportingperiod"}}
        bases = {value.lower() for tag, value in tags if "standaloneorconsolidated" in tag and value.lower() in {"consolidated","standalone"}}
        if kind == "shareholding":
            bases = {"ownership"}
            if not ends:
                ends = {filing_date(value) for tag, value in tags if tag in {"quarterended", "dateofreport"}}
        if len(ends) != 1 or None in ends or len(bases) != 1 or (end and end not in ends):
            raise DataValidationError("XBRL reporting period or accounting basis is ambiguous")
        end = ends.pop()
        audit, document_type = "unavailable", "shareholding_xbrl" if kind == "shareholding" else "financial_xbrl"
    if not published or not end or not end <= published <= job.requested_to_date:
        raise DataValidationError("Publication date or reporting period is unavailable or inconsistent")
    return end, published, audit, document_type, bases


def _extract(db, store, job, owner, symbol):
    scope = job.scope
    if not permitted_url(job.source, job.company_isin, scope["url"]):
        raise DataValidationError("Discovered document URL is outside the approved source")
    ownership = scope.get("ownership_percentages")
    if ownership:
        if job.source != "bse" or scope["index_url"] != EXCHANGE_INDEXES["bse"][2]:
            raise DataValidationError("Unrecognized ownership disclosure source")
        digest, mime = scope["index_hash"], "application/rss+xml"
        body = store.read_bytes(digest)
        matches = [r for r in feed_entries(body, "bse", job.company_isin, symbol, scope["scrip_code"],
                                           job.requested_to_date, scope["index_url"])
                   if r["url"] == scope["url"] and r.get("ownership_percentages") == ownership
                   and r["period_end"] == scope["period_end"] and r.get("published") == scope.get("published")]
        if len(matches) != 1:
            raise DataValidationError("Ownership disclosure differs from retained exchange index")
        end, published = date.fromisoformat(scope["period_end"]), date.fromisoformat(scope["published"])
        if not end <= published <= job.requested_to_date:
            raise DataValidationError("Invalid ownership disclosure dates")
        audit, doc_type, bases = "unavailable", "shareholding_rss", {"ownership"}
    elif job.output_refs.get("document_hash") or scope.get("cached_job_id"):
        original = db.get(CollectionJob, scope["cached_job_id"]) if scope.get("cached_job_id") else job
        if (not original or original.company_isin != job.company_isin or original.source != job.source
                or original.scope["url"] != scope["url"] or original.scope["index_hash"] != scope["index_hash"]):
            raise DataValidationError("Cached filing does not match the discovered document")
        digest, mime = original.output_refs["document_hash"], original.output_refs["content_type"]
        body = store.read_bytes(digest)
    else:
        def save_partial(body, validator):
            locked = _lock_active_job_lease(db, job.id, owner)
            locked.output_refs = {"partial_hash": store.put_bytes(body).sha256, "etag": validator}
            db.commit()

        partial = (job.output_refs or {}).get("partial_hash")
        body, mime = _fetch(scope["url"], MAX_DOCUMENT_BYTES, index=False,
                            prefix=store.read_bytes(partial) if partial else b"",
                            etag=(job.output_refs or {}).get("etag"), checkpoint=save_partial)
        digest = store.put_bytes(body).sha256
        job = _lock_active_job_lease(db, job.id, owner)
        job.output_refs = {"document_hash": digest, "content_type": mime}
        db.commit()
    name = (ISSUER_DIRECTORIES.get(job.company_isin) or ("", db.get(Company, job.company_isin).legal_name))[1]
    if not ownership:
        end, published, audit, doc_type, bases = _metadata(body, job, name, symbol)
    ids, count, rejected = [], 0, {}
    for basis in sorted(bases):
        doc_key = digest_bytes(canonical_json_bytes([scope["url"], job.company_isin, basis]))
        candidate = NSEFilingCandidate(job.company_isin, name, "BSE" if job.source == "bse" else "NSE",
            job.source, doc_key, scope["index_url"] if ownership else scope["url"], doc_type, scope["kind"],
            None, end, published, audit, basis, digest)
        try:
            facts = [IXBRLFact(label, label, "bse:ownershipPercentage", scope["scrip_code"] + ":" + label,
                               "percent", {}, raw, Decimal(raw), None, "percent", None, end)
                     for label, raw in ownership.items()] if ownership else parse_financial_document(body, candidate)
        except DataValidationError as exc:
            rejected[basis] = str(exc)[:240]
            continue
        job = _lock_active_job_lease(db, job.id, owner)
        document = _persist_source_document(db, job, candidate, NSEDownload(200, body, mime, {}, 0), digest)
        job = _lock_active_job_lease(db, job.id, owner)
        _persist_facts(db, document, candidate, facts)
        document.parsed_object_hash = store.put_bytes(canonical_json_bytes([_fact_json(f) for f in facts])).sha256
        document.parse_status = "parsed"
        document.metadata_json = {**document.metadata_json, "issuer_identity_verified": True,
                                  "index_sha256": scope["index_hash"], "index_url": scope["index_url"],
                                  "listed_document_url": scope["url"]}
        normalize_nse_document(db, document)
        ids.append(document.id)
        count += len(facts)
        db.commit()
    if not ids:
        raise DataValidationError(" / ".join(dict.fromkeys(rejected.values())) or "No verified statement facts")
    return {"documents": ids, "fact_count": count, "unparsed_bases": rejected}


def process_discovery_job(db, store, job):
    from app.core.job_policy import JOB_LEASE_SECONDS
    from app.services.leases import maintain_lease
    with maintain_lease(db, CollectionJob, job.id, job.lease_owner_id, JOB_LEASE_SECONDS):
        return _process_discovery_job(db, store, job)


def _process_discovery_job(db, store, job):
    owner = job.lease_owner_id
    try:
        symbol = db.scalars(select(Instrument.trading_symbol).where(
            Instrument.company_isin == job.company_isin, Instrument.exchange == "NSE",
            Instrument.segment == "NSE_EQ", Instrument.instrument_type == "EQ",
            Instrument.active_in_latest_master.is_(True),
        )).one()
        result = (_discover if job.operation == DISCOVER else _extract)(db, store, job, owner, symbol)
        job = _lock_active_job_lease(db, job.id, owner)
        job.status, job.result_json = "completed", result
        job.error_code = job.error_message = None
    except _JobLeaseLost:
        db.rollback()
        return FilingRunResult("lease_lost", job.id)
    except Exception as exc:
        db.rollback()
        try:
            job = _lock_active_job_lease(db, job.id, owner)
        except _JobLeaseLost:
            db.rollback()
            return FilingRunResult("lease_lost", job.id)
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        job.status = "paused" if status in {401, 403} else "failed"
        job.error_code = f"http_{status}" if status else type(exc).__name__
        job.error_message = str(exc)[:350] if isinstance(exc, DataValidationError) else job.error_code
        retryable = isinstance(exc, httpx.TransportError) or status == 429 or status in {500,502,503,504}
        delay = 30 * 2 ** (job.attempts - 1)
        if status and exc.response.headers.get("Retry-After"):
            header = exc.response.headers["Retry-After"]
            if header.isdigit():
                delay = max(delay, int(header))
            else:
                from email.utils import parsedate_to_datetime
                try:
                    delay = max(delay, (parsedate_to_datetime(header) - datetime.now(timezone.utc)).total_seconds())
                except (TypeError, ValueError, OverflowError):
                    pass
        if status == 429:
            db.execute(_insert_for_dialect(db, SourceRateLock.__table__).values(source=job.source)
                       .on_conflict_do_nothing(index_elements=["source"]))
            lock = db.scalar(select(SourceRateLock).where(SourceRateLock.source == job.source).with_for_update())
            now = datetime.now(timezone.utc)
            until = now + timedelta(seconds=min(delay, (datetime.max.replace(tzinfo=timezone.utc) - now).total_seconds() - 1))
            if not lock.breaker_open_until or lock.breaker_open_until.replace(tzinfo=timezone.utc) < until:
                lock.breaker_open_until = until
        job.result_json = {"retryable": retryable, "retry_delay_seconds": delay}
        if job.operation == EXTRACT and isinstance(exc, DataValidationError):
            fallbacks = [_queue(db, job.company_isin, source, DISCOVER, job.requested_to_date,
                                {"url": url}, [url, job.requested_to_date.isoformat()])
                         for source, urls in EXCHANGE_INDEXES.items() for url in urls]
            job.result_json = {**job.result_json, "authorized_source_fallback_jobs": fallbacks}
    job.lease_owner_id = job.lease_expires_at = None
    job.updated_at = datetime.now(timezone.utc)
    db.commit()
    return FilingRunResult(job.status, job.id, fact_count=(job.result_json or {}).get("fact_count", 0),
                           error_code=job.error_code)

