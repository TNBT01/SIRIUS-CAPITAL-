from __future__ import annotations

import calendar
import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from app.core.errors import DataValidationError
from app.models import (
    CollectionJob, FinancialFact, FinancialReconciliation, NormalizedFinancialRecord, SourceDocument,
)
from app.services.canonical import canonical_json_bytes, digest_bytes
from app.storage.object_store import LocalObjectStore


NORMALIZATION_POLICY_VERSION = "financial_normalization_v3"
AUTONOMOUS_NORMALIZATION_POLICY_VERSION = "financial_normalization_autonomous_v1"
_NSE_CONCEPTS = {
    "revenue from operations": "revenue_from_operations",
    "other income": "other_income",
    "total income": "total_income",
    "total expenses": "total_expenses",
    "total profit before tax": "profit_before_tax",
    "profit before tax": "profit_before_tax",
    "total profit before exceptional items and tax": "profit_before_exceptional_items_and_tax",
    "total tax expenses": "total_tax_expense",
    "net profit loss for the period from continuing operations": "net_profit_continuing_operations",
    "net profit (loss) from discontinued operation after tax": "net_profit_discontinued_operations",
    "profit (loss) from discontinued operations before tax": "profit_before_tax_discontinued_operations",
    "total profit (loss) for period": "total_profit",
    "profit or loss, attributable to owners of parent": "profit_attributable_to_parent",
    "total profit or loss, attributable to non-controlling interests": "profit_attributable_to_non_controlling_interests",
    "basic earnings (loss) per share from continuing operations": "eps_basic",
    "diluted earnings (loss) per share from continuing operations": "eps_diluted",
    "basic earnings (loss) per share from continuing and discontinued operations": "eps_basic_continuing_and_discontinued_operations",
    "diluted earnings (loss) per share from continuing and discontinued operations": "eps_diluted_continuing_and_discontinued_operations",
    "basic earnings (loss) per share from discontinued operations": "eps_basic_discontinued_operations",
    "diluted earnings (loss) per share from discontinued operations": "eps_diluted_discontinued_operations",
    "total comprehensive income for the period": "total_comprehensive_income",
    "comprehensive income for the period attributable to owners of parent": "comprehensive_income_attributable_to_parent",
    "other comprehensive income net of taxes": "other_comprehensive_income",
    "total other comprehensive income": "other_comprehensive_income",
    "paid-up equity share capital": "paid_up_equity_capital",
    "face value of equity share capital": "face_value_per_share",
    "total assets": "total_assets", "total liabilities": "total_liabilities", "total equity": "shareholders_equity",
    "total current assets": "current_assets", "total current liabilities": "current_liabilities",
    "cash and cash equivalents": "cash_and_cash_equivalents",
    "finance costs": "finance_costs", "depreciation and amortisation expense": "depreciation_and_amortization",
    "cash flows from used in operating activities": "operating_cash_flow",
    "net cash from operating activities": "operating_cash_flow",
    "basic earnings per share": "eps_basic", "diluted earnings per share": "eps_diluted",
    "cash and cash equivalents at beginning of period": "cash_opening",
    "cash and cash equivalents at end of period": "cash_closing",
    "net change in cash and cash equivalents including exchange differences": "cash_change_including_fx",
}
_UPSTOX_COMPARABLES = {
    "revenue": ("revenue_from_operations", "total_income"),
    "operating_profit": ("profit_before_tax", "profit_before_exceptional_items_and_tax"),
    "net_profit": ("net_profit_continuing_operations", "total_profit", "profit_attributable_to_parent"),
}
_UPSTOX_OPERATIONS = {"collect_quarterly_income_statement": "quarterly", "collect_annual_income_statement": "annual"}
_AUTONOMOUS_UPSTOX_OPERATIONS = {
    **_UPSTOX_OPERATIONS, "collect_cash_flow": "annual", "collect_balance_sheet": "annual",
}
_UPSTOX_CANONICAL_CONCEPTS = {
    "revenue": "revenue_from_operations", "sales": "revenue_from_operations",
    "operating_profit": "operating_profit", "net_profit": "net_profit",
    "basic eps": "eps_basic", "eps basic": "eps_basic", "basic earnings per share": "eps_basic",
    "diluted eps": "eps_diluted", "eps diluted": "eps_diluted", "diluted earnings per share": "eps_diluted",
    "operating": "operating_cash_flow", "cash flow from operations": "operating_cash_flow",
    "investing": "investing_cash_flow", "cash flow from investing": "investing_cash_flow",
    "financing": "financing_cash_flow", "cash flow from financing": "financing_cash_flow",
}
_UPSTOX_FULL_STATEMENT_CONCEPTS = {
    "revenue from operations": "revenue_from_operations", "revenue": "revenue_from_operations",
    "sales": "revenue_from_operations", "total revenue": "total_income",
    "operating profit": "operating_profit", "ebit": "ebit", "ebitda": "ebitda",
    "profit before tax": "profit_before_tax", "net profit": "net_profit",
    "profit after tax": "net_profit", "total expenses": "total_expenses",
    "other income": "other_income", "finance costs": "finance_costs",
    "depreciation and amortisation": "depreciation_and_amortization",
    "depreciation and amortization": "depreciation_and_amortization",
    "basic eps": "eps_basic", "eps - basic": "eps_basic", "eps basic": "eps_basic",
    "basic earnings per share": "eps_basic", "diluted eps": "eps_diluted",
    "eps - diluted": "eps_diluted", "eps diluted": "eps_diluted",
    "diluted earnings per share": "eps_diluted",
    "cash flow from operations": "operating_cash_flow", "cash flow from investing": "investing_cash_flow",
    "cash flow from financing": "financing_cash_flow", "total assets": "total_assets",
    "total liabilities": "total_liabilities", "shareholders' equity": "shareholders_equity",
    "shareholders equity": "shareholders_equity", "total equity": "shareholders_equity",
    "current assets": "current_assets", "current liabilities": "current_liabilities",
    "total borrowings": "total_debt", "borrowings": "total_debt", "long term borrowings": "long_term_debt",
    "short term borrowings": "short_term_debt", "cash and cash equivalents": "cash_and_cash_equivalents",
    "cash and bank balances": "cash_and_cash_equivalents",
    "total asset": "total_assets", "total liability": "total_liabilities",
    "net current asset": "working_capital", "working capital": "working_capital",
    "finance costs": "finance_costs", "interest expense": "finance_costs",
    "capital expenditure": "capital_expenditure", "purchase of property plant and equipment": "capital_expenditure",
}


def normalize_nse_document(db, document: SourceDocument) -> int:
    if document.source not in {"nse", "bse", "issuer"} or document.parse_status != "parsed":
        raise DataValidationError("NSE financial normalization requires a parsed source document")
    facts = db.scalars(select(FinancialFact).where(
        FinancialFact.source_document_id == document.id,
    ).order_by(FinancialFact.id)).all()
    created = 0
    for fact in facts:
        record = _from_nse_fact(document, fact)
        created += int(_store_record(db, record))
    db.flush()
    _reconcile_company(db, document.company_isin)
    return created


def normalize_upstox_income_statement(db, job: CollectionJob, body: bytes) -> int:
    return normalize_upstox_autonomous_statement(db, job, body)


def normalize_upstox_autonomous_statement(db, job: CollectionJob, body: bytes) -> int:
    period_type = _AUTONOMOUS_UPSTOX_OPERATIONS.get(job.operation)
    if job.source != "upstox" or job.adapter_family != "market_data" or period_type is None:
        raise DataValidationError("Autonomous normalization received an unsupported Upstox job")
    evidence_hash = digest_bytes(body)
    if evidence_hash not in (job.output_refs or {}).values():
        raise DataValidationError("Upstox response bytes do not match the stored source hash")
    try:
        payload = json.loads(body, parse_float=Decimal)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DataValidationError("Stored Upstox financial response is not valid JSON") from exc
    data = payload.get("data") if isinstance(payload, dict) and payload.get("status") == "success" else None
    basis = (job.scope or {}).get("accounting_basis")
    expected_period = "quarterly" if period_type == "quarterly" else "yearly"
    if (not isinstance(data, dict) or data.get("type") != basis or data.get("units_in") != "crore"
            or data.get("time_period") != expected_period):
        raise DataValidationError("Upstox response basis or documented unit conflicts with its collection job")
    section_key = {"collect_quarterly_income_statement": "income_statement",
                   "collect_annual_income_statement": "income_statement",
                   "collect_cash_flow": "cash_flow", "collect_balance_sheet": "balance_sheet"}[job.operation]
    full_statement = data.get("full_statement") or []
    if not isinstance(full_statement, list):
        raise DataValidationError("Upstox full statement rows are malformed")
    full_statement_concepts = set()
    for item in full_statement:
        if isinstance(item, dict) and isinstance(item.get("particular"), str):
            label = " ".join(item["particular"].casefold().split())
            concept = _UPSTOX_CANONICAL_CONCEPTS.get(label) or _UPSTOX_FULL_STATEMENT_CONCEPTS.get(label)
            if concept:
                full_statement_concepts.add(concept)
    categories = data.get(section_key)
    if section_key == "balance_sheet" and categories is None:
        categories = data.get("history")
    if not isinstance(categories, list):
        raise DataValidationError(f"Upstox {section_key} rows are malformed")
    available_at = _aware(job.updated_at)
    revision = f"response:{evidence_hash}"
    created = 0

    def save(label, entry, section, line_index, history_index, actual_period_type):
        nonlocal created
        normalized_label = " ".join(label.casefold().split())
        concept = (_UPSTOX_CANONICAL_CONCEPTS.get(normalized_label)
                   or _UPSTOX_FULL_STATEMENT_CONCEPTS.get(normalized_label))
        if concept is None:
            return
        start, end = _upstox_period(entry, actual_period_type)
        value = _numeric(entry.get("value"))
        if value is None:
            return
        per_share = concept in {"eps_basic", "eps_diluted"}
        scale = Decimal(1) if per_share else Decimal("10000000")
        values = _upstox_record(
            job, evidence_hash, revision, available_at, basis, actual_period_type, label, value,
            start, end, {"statement_section": section, "line_index": str(line_index),
                         "history_index": str(history_index), "provider_period_label": entry["period"],
                         "accounting_basis": basis},
        )
        values.update({
            "financial_concept": concept, "original_unit": "INR/share" if per_share else "crore",
            "scale_to_canonical": scale, "canonical_value": value * scale,
            "canonical_unit": "INR/share" if per_share else "INR",
            "validation_state": "normalized", "validation_issues": [],
            "normalization_policy_version": AUTONOMOUS_NORMALIZATION_POLICY_VERSION,
        })
        created += int(_store_record(db, values))

    if section_key == "balance_sheet" and categories is data.get("history"):
        for history_index, entry in enumerate(categories):
            if not isinstance(entry, dict) or not isinstance(entry.get("period"), str):
                raise DataValidationError("Upstox balance-sheet period total has an invalid shape")
            for field, label in (("total_asset", "total asset"), ("total_liability", "total liability")):
                concept = _UPSTOX_FULL_STATEMENT_CONCEPTS.get(label)
                if field in entry and concept not in full_statement_concepts:
                    save(label, {"period": entry["period"], "value": entry[field]},
                         "balance_sheet_period_total", 0, history_index, "annual")
    else:
        for index, item in enumerate(categories):
            label = item.get("category") if isinstance(item, dict) else None
            history = item.get("history") if isinstance(item, dict) else None
            if not isinstance(label, str) or not isinstance(history, list):
                raise DataValidationError(f"Upstox {section_key} category has an invalid shape")
            for history_index, entry in enumerate(history):
                if isinstance(entry, dict) and isinstance(entry.get("period"), str):
                    save(label, entry, section_key + "_category", index, history_index, period_type)

    if period_type == "annual":
        for index, item in enumerate(full_statement):
            label = item.get("particular") if isinstance(item, dict) else None
            history = item.get("history") if isinstance(item, dict) else None
            if not isinstance(label, str) or not isinstance(history, list):
                raise DataValidationError("Upstox full statement line has an invalid shape")
            for history_index, entry in enumerate(history):
                if isinstance(entry, dict) and isinstance(entry.get("period"), str):
                    save(label, entry, "full_statement", index, history_index, "annual")
    db.flush()
    return created


def align_upstox_summary_totals(db, company_isin):
    """Separate a summary total from sales only when the same response proves the distinction."""
    rows = db.scalars(select(NormalizedFinancialRecord).where(
        NormalizedFinancialRecord.company_isin == company_isin,
        NormalizedFinancialRecord.source == "upstox",
        NormalizedFinancialRecord.financial_concept.in_(("revenue_from_operations", "total_income", "other_income")),
    )).all()
    details = {}
    for row in rows:
        if row.source_dimensions.get("statement_section") != "full_statement" or row.validation_state != "normalized":
            continue
        key = (row.source_job_id, row.accounting_basis, row.period_type, row.period_start, row.period_end)
        details.setdefault(key, {}).setdefault(row.financial_concept, []).append(row)
    changed = 0
    for row in rows:
        if (row.financial_concept != "revenue_from_operations" or row.validation_state != "normalized"
                or row.source_dimensions.get("statement_section") != "income_statement_category"):
            continue
        key = (row.source_job_id, row.accounting_basis, row.period_type, row.period_start, row.period_end)
        matched = details.get(key, {})
        if any(len(matched.get(c, [])) != 1 for c in ("revenue_from_operations", "total_income", "other_income")):
            continue
        sales, total, other = [matched[c][0] for c in ("revenue_from_operations", "total_income", "other_income")]
        if any(r.canonical_value is None or r.canonical_unit != "INR" for r in (row, sales, total, other)):
            continue
        if (row.canonical_value != sales.canonical_value and row.canonical_value == total.canonical_value
                and sales.canonical_value + other.canonical_value == total.canonical_value):
            row.validation_state = "needs_review"
            row.validation_issues = list(dict.fromkeys([*row.validation_issues, "summary_revenue_is_total_income_not_sales"]))
            row.source_dimensions = {**row.source_dimensions, "semantic_alignment_evidence": [sales.id, total.id, other.id],
                                     "semantic_alignment_formula": "detailed revenue + other income = total income = summary revenue"}
            changed += 1
    db.flush()
    return changed


def normalize_company_financial_sources(db, store: LocalObjectStore, company_isin: str) -> dict[str, int]:
    company_isin = company_isin.strip().upper()
    documents = db.scalars(select(SourceDocument).where(
        SourceDocument.company_isin == company_isin,
        SourceDocument.source.in_(("nse", "issuer", "bse")),
        SourceDocument.parse_status == "parsed",
    ).order_by(SourceDocument.period_end, SourceDocument.filing_date, SourceDocument.id)).all()
    jobs = db.scalars(select(CollectionJob).where(
        CollectionJob.company_isin == company_isin,
        CollectionJob.source == "upstox",
        CollectionJob.operation.in_(_AUTONOMOUS_UPSTOX_OPERATIONS),
        CollectionJob.status.in_(("completed", "completed_with_issues", "failed")),
    ).order_by(CollectionJob.updated_at, CollectionJob.id)).all()
    nse_created = upstox_created = 0
    issues = []
    for document in documents:
        try:
            nse_created += normalize_nse_document(db, document)
        except DataValidationError as exc:
            issues.append({"source": document.source, "document_id": document.id,
                           "reason": str(exc)[:200]})
    for job in jobs:
        if job.status == "failed" and job.error_code != "data_validation_error":
            continue
        object_hash = next((value for key, value in (job.output_refs or {}).items() if key.endswith("_raw")), None)
        if not object_hash:
            issues.append({"source": "upstox", "job_id": job.id, "reason": "raw_response_reference_missing"})
            continue
        try:
            body = store.read_bytes(object_hash)
        except (OSError, ValueError) as exc:
            issues.append({"source": "upstox", "job_id": job.id, "reason": type(exc).__name__})
            continue
        try:
            upstox_created += normalize_upstox_autonomous_statement(db, job, body)
        except DataValidationError as exc:
            issues.append({"source": "upstox", "job_id": job.id, "reason": str(exc)[:200]})
        else:
            if job.status == "failed":
                job.status = "completed_with_issues"
                job.result_json = {**(job.result_json or {}), "recovered_from_stored_response": True,
                                   "normalization_policy_version": AUTONOMOUS_NORMALIZATION_POLICY_VERSION}
                job.error_code = None
                job.error_message = None
                job.updated_at = datetime.now(timezone.utc)
    db.flush()
    aligned = align_upstox_summary_totals(db, company_isin)
    return {"nse_records_created": nse_created, "upstox_records_created": upstox_created,
            "summary_totals_disambiguated": aligned, "issues": issues}


def _from_nse_fact(document, fact):
    unit = fact.unit
    scale, canonical_unit, currency = _unit(unit)
    label = " ".join(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", fact.raw_label).casefold().split())
    if re.search(r"\bratio\b", label):
        scale, canonical_unit, currency = None, None, None
    concept = _NSE_CONCEPTS.get(label, "statement_line:" + re.sub(r"[^a-z0-9]+", "_", label).strip("_")[:80])
    if document.accounting_basis == "ownership" and unit == "percent":
        concept = "ownership_percentage"
    issues = []
    if str((fact.dimensions or {}).get("ocr", "")).lower() == "true":
        issues.append("ocr_value_requires_corroboration")
    if label not in _NSE_CONCEPTS and concept != "ownership_percentage":
        issues.append("source_concept_not_mapped")
    if fact.numeric_value is not None and scale is None:
        issues.append("source_unit_not_canonicalized")
    if fact.numeric_value is not None and re.search(r"\bratio\b", label):
        issues.append("ratio_value_not_calculated_or_unit_converted")
    if fact.text_value is not None:
        issues.append("non_numeric_source_fact")
    period_type = fact.dimensions.get("period_type") or _filing_period_type(document, fact)
    return {
        "company_isin": document.company_isin,
        "source": document.source,
        "financial_concept": concept,
        "original_concept": fact.raw_label,
        "original_value_raw": fact.value_raw,
        "original_numeric_value": fact.numeric_value,
        "original_unit": unit,
        "scale_to_canonical": scale,
        "canonical_value": fact.numeric_value * scale if fact.numeric_value is not None and scale is not None else None,
        "canonical_unit": canonical_unit,
        "currency": currency,
        "accounting_basis": document.accounting_basis,
        "period_start": fact.period_start,
        "period_end": fact.period_end,
        "period_type": period_type,
        "source_document_id": document.id,
        "source_fact_id": fact.id,
        "source_job_id": document.collection_job_id,
        "source_evidence_hash": document.content_sha256,
        "source_available_at": _aware(document.ingested_at),
        "source_publication_date": document.filing_date,
        "revision_identity": document.revision_identity,
        "source_dimensions": {**(fact.dimensions or {}), "context_ref": fact.context_ref, "unit_ref": fact.unit_ref or ""},
        "validation_state": "needs_review" if issues else "normalized",
        "validation_issues": issues,
        "source_ref": fact.source_ref,
        "normalization_policy_version": NORMALIZATION_POLICY_VERSION,
    }


def _upstox_record(job, evidence_hash, revision, available_at, basis, period_type, concept, value,
                   period_start, period_end, dimensions):
    unit = "crore"
    scale = Decimal("10000000")
    return {
        "company_isin": job.company_isin,
        "source": "upstox",
        "financial_concept": "provider_reported:" + re.sub(r"[^a-z0-9]+", "_", concept.casefold()).strip("_")[:90],
        "original_concept": concept,
        "original_value_raw": str(value),
        "original_numeric_value": value,
        "original_unit": unit,
        "scale_to_canonical": scale,
        "canonical_value": value * scale if value is not None else None,
        "canonical_unit": "INR",
        "currency": "INR",
        "accounting_basis": basis,
        "period_start": period_start,
        "period_end": period_end,
        "period_type": period_type,
        "source_document_id": None,
        "source_fact_id": None,
        "source_job_id": job.id,
        "source_evidence_hash": evidence_hash,
        "source_available_at": available_at,
        "source_publication_date": None,
        "revision_identity": revision,
        "source_dimensions": dimensions,
        "validation_state": "needs_review",
        "validation_issues": ["provider_concept_semantics_unresolved"],
        "source_ref": f"upstox-job:{job.id}#{dimensions['statement_section']}:{concept}",
        "normalization_policy_version": NORMALIZATION_POLICY_VERSION,
    }


def _store_record(db, values):
    identity = {
        "company_isin": values["company_isin"],
        "source": values["source"],
        "source_evidence_hash": values["source_evidence_hash"],
        "revision_identity": values["revision_identity"],
        "financial_concept": values["financial_concept"],
        "original_concept": values["original_concept"],
        "accounting_basis": values["accounting_basis"],
        "period_start": values["period_start"].isoformat() if values["period_start"] else None,
        "period_end": values["period_end"].isoformat(),
        "period_type": values["period_type"],
        "source_dimensions": values["source_dimensions"],
        "normalization_policy_version": values["normalization_policy_version"],
    }
    record_id = digest_bytes(canonical_json_bytes(identity))
    existing = db.get(NormalizedFinancialRecord, record_id)
    if existing is not None:
        for name, value in values.items():
            if name in {"source_available_at", "source_job_id"}:
                continue
            if getattr(existing, name) != value:
                raise DataValidationError("Canonical financial identity conflicts with previously normalized evidence")
        return False
    db.add(NormalizedFinancialRecord(id=record_id, source_identity_hash=record_id, **values))
    return True


def _reconcile_company(db, company_isin):
    provider_records = db.scalars(select(NormalizedFinancialRecord).where(
        NormalizedFinancialRecord.company_isin == company_isin,
        NormalizedFinancialRecord.source == "upstox",
        NormalizedFinancialRecord.normalization_policy_version == NORMALIZATION_POLICY_VERSION,
        NormalizedFinancialRecord.source_dimensions["statement_section"].as_string() == "income_statement_category",
    )).all()
    filing_records = db.scalars(select(NormalizedFinancialRecord).where(
        NormalizedFinancialRecord.company_isin == company_isin,
        NormalizedFinancialRecord.source == "nse",
        NormalizedFinancialRecord.normalization_policy_version == NORMALIZATION_POLICY_VERSION,
        NormalizedFinancialRecord.canonical_value.is_not(None),
    )).all()
    by_candidate = {}
    for record in filing_records:
        table_index = record.source_dimensions.get("html_table")
        if table_index not in {None, "1"}:
            continue
        by_candidate.setdefault((record.financial_concept, record.period_start, record.period_end,
                                 record.period_type, record.accounting_basis), []).append(record)
    for provider in provider_records:
        category = provider.original_concept.casefold()
        for candidate_concept in _UPSTOX_COMPARABLES.get(category, ()):
            candidates = by_candidate.get((candidate_concept, provider.period_start, provider.period_end,
                                           provider.period_type, provider.accounting_basis), ())
            for filing in candidates:
                if provider.canonical_value is None or filing.canonical_value is None:
                    continue
                difference = provider.canonical_value - filing.canonical_value
                status = "numeric_match_semantics_unresolved" if difference == 0 else "numeric_difference_semantics_unresolved"
                evidence = {
                    "provider_concept": provider.original_concept,
                    "filing_concept": filing.financial_concept,
                    "provider_evidence_hash": provider.source_evidence_hash,
                    "filing_evidence_hash": filing.source_evidence_hash,
                    "period_start": provider.period_start.isoformat() if provider.period_start else None,
                    "period_end": provider.period_end.isoformat(),
                    "numeric_match_does_not_establish_concept_equivalence": True,
                }
                pair = {
                    "provider_record_id": provider.id,
                    "filing_record_id": filing.id,
                    "policy_version": NORMALIZATION_POLICY_VERSION,
                }
                identity = {"company_isin": company_isin, **pair}
                record_id = digest_bytes(canonical_json_bytes(identity))
                existing = db.get(FinancialReconciliation, record_id)
                values = {
                    "id": record_id,
                    "company_isin": company_isin,
                    **pair,
                    "comparison_status": status,
                    "provider_value": provider.canonical_value,
                    "filing_value": filing.canonical_value,
                    "difference": difference,
                    "currency": "INR",
                    "evidence_json": evidence,
                }
                if existing is None:
                    db.add(FinancialReconciliation(**values))
                elif any(getattr(existing, name) != value for name, value in values.items()):
                    raise DataValidationError("Financial reconciliation identity conflicts with stored comparison evidence")
    db.flush()


def _unit(unit):
    normalized = (unit or "").casefold().replace(" ", "")
    if normalized == "percent":
        return Decimal("1"), "percent", None
    if normalized in {"inr_lakhs", "lakh", "lakhs"}:
        return Decimal("100000"), "INR", "INR"
    if normalized in {"inr_crores", "crore", "crores"}:
        return Decimal("10000000"), "INR", "INR"
    if normalized in {"inr_millions", "million", "millions"}:
        return Decimal("1000000"), "INR", "INR"
    if normalized in {"inr", "iso4217:inr", "inr_per_share", "inr/share"}:
        if normalized in {"inr_per_share", "inr/share"}:
            return Decimal("1"), "INR/share", "INR"
        return Decimal("1"), "INR", "INR"
    return None, None, None


def _filing_period_type(document, fact):
    if fact.period_start is None:
        return "point_in_time"
    days = (fact.period_end - fact.period_start).days + 1
    if 80 <= days <= 100:
        return "quarterly"
    return "annual" if 350 <= days <= 380 else "interim"


def _upstox_period(entry, period_type):
    if not isinstance(entry, dict) or not isinstance(entry.get("period"), str):
        raise DataValidationError("Upstox financial history has no valid period label")
    match = re.fullmatch(r"\s*([A-Za-z]{3})\s+(\d{4})\s*", entry["period"])
    months = {name.casefold(): index for index, name in enumerate(calendar.month_abbr) if name}
    if not match or match.group(1).casefold() not in months:
        raise DataValidationError("Upstox financial history period is not a supported month/year")
    month, year = months[match.group(1).casefold()], int(match.group(2))
    end = date(year, month, calendar.monthrange(year, month)[1])
    if period_type == "quarterly":
        if month not in {3, 6, 9, 12}:
            raise DataValidationError("Upstox quarterly statement period is not a quarter end")
        start_month = month - 2
        start_year = year
        if start_month <= 0:
            start_month += 12
            start_year -= 1
        start = date(start_year, start_month, 1)
    else:
        start = date(year - 1, month, 1) + timedelta(days=calendar.monthrange(year - 1, month)[1])
    return start, end


def _numeric(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise DataValidationError("Upstox financial value is not numeric")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise DataValidationError("Upstox financial value is invalid") from exc
    if not result.is_finite():
        raise DataValidationError("Upstox financial value is not finite")
    return result


def _aware(value):
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
