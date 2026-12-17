from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy import literal, case, func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    ApprovalDecision, ApprovalDecisionDetection, Company, CompanyDatasetReadiness, CorporateAction,
    CollectionJob, FinancialReconciliation, FundamentalEvaluation, Instrument, MarketCandleRaw,
    NormalizedFinancialRecord, NSEReportImport, NSEReportRow, SourceDocument,
    TechnicalPatternResult, utc_now,
)
from app.core.errors import StorageIntegrityError
from app.services.approvals import ACTIVE_STATES
from app.services.canonical import canonical_json_bytes, digest_bytes
from app.services.financial_normalization import NORMALIZATION_POLICY_VERSION
from app.storage.object_store import LocalObjectStore


CALCULATION_POLICY_VERSION = "fundamental_autonomous_calculation_v3"
THRESHOLD_RULEBOOK_VERSION = "fundamental_autonomous_v1_2026_11"
PRODUCTION_QUALIFICATION_ENABLED = False
AUTONOMOUS_RESEARCH_POLICY_VERSION = "autonomous_research_v1"
_OFFICIAL_FINANCIAL_SOURCES = {"nse", "bse", "issuer"}
_BALANCE_SHEET_CONCEPTS = {
    "total_assets", "total_liabilities", "current_assets", "current_liabilities", "total_debt",
    "long_term_debt", "short_term_debt", "cash_and_cash_equivalents", "shareholders_equity", "working_capital",
}
_MAPPED_CONCEPTS = {
    "revenue_from_operations", "profit_before_tax", "profit_before_exceptional_items_and_tax",
    "net_profit_continuing_operations", "total_profit", "profit_attributable_to_parent",
    "eps_basic", "eps_diluted", "operating_cash_flow", "return_on_equity",
    "return_on_capital_employed", "net_debt_to_ebitda", "operating_profit", "net_profit", "ebitda",
    "total_assets", "total_liabilities", "working_capital", "current_assets", "current_liabilities",
    "total_debt", "long_term_debt",
    "short_term_debt", "cash_and_cash_equivalents", "shareholders_equity", "finance_costs",
    "other_income", "ebit", "depreciation_and_amortization", "capital_expenditure",
    "investing_cash_flow", "financing_cash_flow",
}
_MAPPED_CONCEPTS.update(_BALANCE_SHEET_CONCEPTS)
_RATIO_UNITS = {
    "return_on_equity": "percent", "return_on_capital_employed": "percent",
    "net_debt_to_ebitda": "ratio",
    "gross_non_performing_assets": "percent", "net_non_performing_assets": "percent",
    "capital_adequacy_ratio": "percent", "solvency_ratio": "ratio",
}
_MAPPED_CONCEPTS.update(_RATIO_UNITS)
_RECONCILIATION_ACCEPTED = {"verified_match", "verified_source_priority"}
_SUPPORTED_NORMALIZATION_POLICIES = {"financial_normalization_v2", NORMALIZATION_POLICY_VERSION}
_NON_BUSINESS_DIMENSION_FIELDS = {
    "html_table", "html_row", "section_path", "period_type", "period_label",
    "context_ref", "unit_ref", "pdf_page", "pdf_cell",
}


class EvaluationNotFound(LookupError):
    pass


class EvaluationNotEligible(ValueError):
    pass


def _decision_rows(db: Session, company_isin: str | None = None):
    query = (
        select(ApprovalDecision, ApprovalDecisionDetection, TechnicalPatternResult)
        .join(ApprovalDecisionDetection, ApprovalDecisionDetection.decision_id == ApprovalDecision.id)
        .join(TechnicalPatternResult,
              TechnicalPatternResult.identity_sha256 == ApprovalDecisionDetection.detection_identity)
        .where(ApprovalDecision.decision == "approved")
    )
    if company_isin:
        query = query.where(ApprovalDecision.company_isin == company_isin)
    return db.execute(query.order_by(ApprovalDecision.decided_at, TechnicalPatternResult.as_of)).all()


def current_approved_detections(db: Session, company_isin: str | None = None) -> list[dict]:
    """Return approved detections that are still the latest active result per detector variant."""
    decisions = _decision_rows(db, company_isin)
    companies = sorted({row.company_isin for _, _, row in decisions})
    latest_by_variant = {}
    if companies:
        rows = db.scalars(select(TechnicalPatternResult).where(
            TechnicalPatternResult.company_isin.in_(companies),
        )).all()
        for row in rows:
            key = (row.company_isin, row.pattern, row.variant, row.timeframe)
            current = latest_by_variant.get(key)
            if current is None or (row.as_of, row.detected_at, row.identity_sha256) > (
                current.as_of, current.detected_at, current.identity_sha256,
            ):
                latest_by_variant[key] = row

    output = {}
    for decision, membership, row in decisions:
        key = (row.company_isin, row.pattern, row.variant, row.timeframe)
        current = latest_by_variant.get(key)
        if current is None or current.identity_sha256 != row.identity_sha256 or row.state not in ACTIVE_STATES:
            continue
        ref = {
            "identity_sha256": row.identity_sha256,
            "pattern": row.pattern,
            "variant": row.variant,
            "timeframe": row.timeframe,
            "as_of": row.as_of.isoformat(),
            "state": row.state,
            "rulebook_version": row.rulebook_version,
            "rulebook_sha256": row.rulebook_sha256,
            "production_qualification_enabled": row.production_qualification_enabled,
            "decision_id": decision.id,
            "decision_at": decision.decided_at.isoformat(),
            "actor_id": decision.actor_id,
        }
        output[row.identity_sha256] = {"company_isin": row.company_isin, **ref}
    return sorted(output.values(), key=lambda item: (item["company_isin"], item["pattern"], item["identity_sha256"]))


def current_research_detections(db: Session, company_isin: str | None = None) -> list[dict]:
    result = TechnicalPatternResult
    rank = func.row_number().over(partition_by=(
        result.company_isin, result.pattern, case((result.pattern == "VCP", result.variant)), result.timeframe,
    ), order_by=(result.as_of.desc(), result.detected_at.desc(), result.identity_sha256.desc()))
    query = select(result.id, rank.label("position")).where(
        result.pattern.in_(("VCP", "BULL_FLAG")), result.timeframe == "1D",
        result.evidence["autonomous_research"]["policy_version"].as_string() == literal(AUTONOMOUS_RESEARCH_POLICY_VERSION, literal_execute=True),
    )
    if company_isin:
        query = query.where(result.company_isin == company_isin.upper())
    ranked = query.subquery()
    current_rows = db.scalars(select(result).join(ranked, ranked.c.id == result.id).where(
        ranked.c.position == 1, result.state.in_(ACTIVE_STATES),
    )).all()
    return [{
        "company_isin": row.company_isin, "identity_sha256": row.identity_sha256,
        "pattern": row.pattern, "variant": row.variant, "timeframe": row.timeframe,
        "as_of": row.as_of.isoformat(), "state": row.state,
        "rulebook_version": row.rulebook_version, "rulebook_sha256": row.rulebook_sha256,
        "production_qualification_enabled": False,
        "research_policy_version": AUTONOMOUS_RESEARCH_POLICY_VERSION,
        "data_quality": (row.evidence or {}).get("autonomous_research", {}),
    } for row in sorted(current_rows, key=lambda item: (
        item.company_isin, item.pattern, item.identity_sha256,
    ))]


def list_fundamental_queue(db: Session):
    approvals = current_research_detections(db)
    grouped = defaultdict(list)
    for item in approvals:
        grouped[item["company_isin"]].append(item)
    companies = db.scalars(select(Company).where(Company.isin.in_(grouped)).order_by(Company.legal_name)).all() if grouped else []
    return {
        "calculation_policy_version": CALCULATION_POLICY_VERSION,
        "threshold_rulebook_version": THRESHOLD_RULEBOOK_VERSION,
        "production_qualification_enabled": PRODUCTION_QUALIFICATION_ENABLED,
        "total_companies": len(grouped),
        "items": [{
            "company_isin": company.isin,
            "company_name": company.legal_name,
            "technical_detection_count": len(grouped[company.isin]),
            "detections": grouped[company.isin],
            "latest_evaluations": _latest_evaluations_for_company(db, company.isin),
        } for company in companies],
    }


def list_potential_trade_candidates(db: Session):
    from app.services.exchange_calendar import latest_completed_session, next_trading_session
    from app.services.universe import MARKET_CAP_CEILING_INR, MARKET_CAP_FLOOR_INR
    from app.services.vcp_screening import _research_candle_admitted

    all_evaluations = db.scalars(select(FundamentalEvaluation).order_by(
        FundamentalEvaluation.created_at.desc(), FundamentalEvaluation.id.desc(),
    )).all()
    latest_evaluations = {}
    for row in all_evaluations:
        latest_evaluations.setdefault(row.company_isin, row)
    detections = current_research_detections(db)
    detections_by_company = defaultdict(list)
    for detection in detections:
        detections_by_company[detection["company_isin"]].append(detection)
    strong_evaluations = {}
    for isin, row in latest_evaluations.items():
        current_ids = {item["identity_sha256"] for item in detections_by_company.get(isin, [])}
        expected_ids = set((row.result_json or {}).get("technical_detection_ids", []))
        if row.status == "strong_fundamentals" and expected_ids and expected_ids.issubset(current_ids):
            strong_evaluations[isin] = row

    calendar = latest_completed_session(db, exchange="NSE", segment="NSE_EQ")
    latest_session = date.fromisoformat(calendar["session_date"]) if calendar.get("session_date") else None
    candidates, blockers = [], set()
    if latest_session and detections_by_company and not db.scalar(select(MarketCandleRaw.id).where(
        MarketCandleRaw.company_isin.in_(detections_by_company), _research_candle_admitted(),
        MarketCandleRaw.timeframe == "1D", MarketCandleRaw.candle_date == latest_session,
    ).limit(1)):
        blockers.add("latest_completed_session_price_missing")
    next_session = next_trading_session(db, exchange="NSE", segment="NSE_EQ", after=latest_session) if latest_session else None
    report = db.scalar(select(NSEReportImport).order_by(
        NSEReportImport.report_date.desc(), NSEReportImport.imported_at.desc(),
    ).limit(1))
    report_rows = db.scalars(select(NSEReportRow).where(
        NSEReportRow.archive_sha256 == report.archive_sha256,
        NSEReportRow.family == "market_cap", NSEReportRow.series == "EQ",
        NSEReportRow.mapping_status == "mapped", NSEReportRow.market_cap_inr.is_not(None),
    )).all() if report else []
    caps = {}
    for row in report_rows:
        if ((row.row_payload or {}).get("Category") == "Listed"
                and MARKET_CAP_FLOOR_INR < row.market_cap_inr < MARKET_CAP_CEILING_INR):
            caps.setdefault(row.company_isin, []).append(row)
    companies = {row.isin: row for row in db.scalars(select(Company).where(
        Company.isin.in_(strong_evaluations),
    )).all()} if strong_evaluations else {}
    instruments = db.scalars(select(Instrument).where(
        Instrument.company_isin.in_(strong_evaluations), Instrument.exchange == "NSE",
        Instrument.segment == "NSE_EQ", Instrument.instrument_type == "EQ",
        Instrument.active_in_latest_master.is_(True),
    )).all() if strong_evaluations else []
    instrument_by_isin = defaultdict(list)
    for item in instruments:
        instrument_by_isin[item.company_isin].append(item)
    price_rows = db.scalars(select(MarketCandleRaw).where(
        MarketCandleRaw.company_isin.in_(strong_evaluations), _research_candle_admitted(),
        MarketCandleRaw.timeframe == "1D", MarketCandleRaw.candle_date == latest_session,
    ).order_by(MarketCandleRaw.candle_timestamp.desc())).all() if strong_evaluations and latest_session else []
    latest_prices = defaultdict(list)
    for price in price_rows:
        latest_prices[(price.company_isin, price.source)].append(price)

    for isin, evaluation in strong_evaluations.items():
        company = companies.get(isin)
        matching_detections = [item for item in detections_by_company[isin]
                               if item["identity_sha256"] in set((evaluation.result_json or {}).get("technical_detection_ids", []))]
        eligible = (company is not None and len(caps.get(isin, [])) == 1
                    and len(instrument_by_isin.get(isin, [])) == 1)
        if not eligible:
            blockers.add("eligible_universe_or_instrument_mapping_not_current")
            continue
        cap = caps[isin][0]
        instrument = instrument_by_isin[isin][0]
        symbol = instrument.trading_symbol
        for detection in matching_detections:
            quality = detection.get("data_quality", {})
            if not latest_session or detection["as_of"] != latest_session.isoformat():
                blockers.add("latest_completed_session_detection_missing")
                continue
            latest_source = quality.get("latest_candle_source") or "upstox"
            matched_hashes = {item["payload_hash"] for item in quality.get("supplemental_candles", [])
                              if item["date"] == detection["as_of"] and item["source"] == latest_source}
            price = next((item for item in latest_prices[(isin, latest_source)]
                          if item.instrument_key == instrument.instrument_key and (
                              latest_source == "upstox" or item.payload_hash in matched_hashes
                          )), None)
            if price is None:
                blockers.add("latest_completed_session_price_missing")
                continue
            if quality.get("pattern_quality") == "review_required":
                blockers.add("material_pattern_data_quality_review_required")
                continue
            if detection["state"] == "BREAKOUT_PRICE_CONFIRMED":
                blockers.add("breakout_volume_confirmation_missing")
                continue
            stage_rank = {"NEAR_PIVOT": 0, "BREAKOUT_VOLUME_CONFIRMED": 1}.get(detection["state"])
            if stage_rank is None:
                continue
            row = db.scalar(select(TechnicalPatternResult).where(
                TechnicalPatternResult.identity_sha256 == detection["identity_sha256"],
            ))
            geometry = (row.evidence or {}).get("geometry", {}) if row else {}
            if not geometry:
                continue
            pivot = geometry.get("pivot")
            distance = abs(float(price.close) - float(pivot)) / abs(float(pivot)) if pivot else None
            from app.services.technical_detections import load_rulebook
            proximity = load_rulebook(detection["pattern"])[0]["daily_parameters"]["near_pivot_max_fraction"]
            if distance is None or distance > proximity:
                blockers.add("outside_shortlist_pivot_proximity")
                continue
            breakout_volume = ((row.evidence or {}).get("breakout") or {}).get("volume", {}).get("ratio")
            dry_up = (geometry.get("dry_up") or {}).get("ratio")
            volume_rank = -float(breakout_volume) if breakout_volume is not None else (
                float(dry_up) if dry_up is not None else float("inf"))
            candidates.append({
                "company_isin": isin, "company_name": company.legal_name, "symbol": symbol,
                "sector": (evaluation.result_json or {}).get("company_profile", {}).get("sector"),
                "market_cap_inr": str(cap.market_cap_inr), "latest_close": str(price.close),
                "latest_candle_date": price.candle_date.isoformat(), "market_data_source": price.source,
                "price_basis": quality.get("price_basis") or "provider_supplied_methodology_unspecified",
                "pattern": detection["pattern"], "variant": detection["variant"],
                "stage": detection["state"], "pivot": pivot, "invalidation_level": geometry.get("support"),
                "technical_detection_id": detection["identity_sha256"],
                "fundamental_classification": "strong_fundamentals",
                "fundamental_policy_version": evaluation.result_json.get("research_policy", {}).get("version"),
                "fundamental_checks": [{key: check[key] for key in ("criterion", "state", "value", "unit", "threshold", "period_end")
                                        if key in check}
                                       for check in evaluation.result_json.get("research_policy", {}).get("checks", [])],
                "fundamental_score": None, "technical_score": None,
                "reasons": ["active rulebook detection", "all mandatory fundamental policy checks passed"],
                "risk_factors": ["provider historical-price adjustment methodology is unspecified"],
                "chart_url": f"/api/v1/technical-detections/{detection['identity_sha256']}/chart-evidence",
                "rank_factors": {"stage_order": stage_rank, "breakout_volume_ratio_desc": breakout_volume,
                                 "volume_dry_up_ratio_asc": dry_up, "pivot_distance_fraction": distance,
                                 "history_bars": (row.evidence or {}).get("input_bars")},
                "_rank": (stage_rank, volume_rank, distance if distance is not None else float("inf"),
                          -(row.evidence or {}).get("input_bars", 0), symbol),
            })
    candidates.sort(key=lambda item: item["_rank"])
    unique_candidates = {}
    for item in candidates:
        existing = unique_candidates.get(item["company_isin"])
        if existing is None:
            item["additional_patterns"] = []
            unique_candidates[item["company_isin"]] = item
        else:
            existing["additional_patterns"].append({
                "pattern": item["pattern"], "variant": item["variant"], "stage": item["stage"],
                "pivot": item["pivot"],
            })
    candidates = list(unique_candidates.values())
    for index, item in enumerate(candidates, 1):
        item["research_rank"] = index
        item.pop("_rank")
    stale_data = {"latest_completed_session_price_missing", "latest_completed_session_detection_missing"}
    watchlist_status = ("available" if candidates else "unavailable_stale_market_data" if blockers & stale_data
                        else "empty_no_qualified_candidates")
    if report is None:
        blockers.add("eligible_market_cap_report_missing")
        watchlist_status = "unavailable_stale_eligible_universe"
        candidates = []
    elif (date.today() - report.report_date).days > get_settings().nse_market_cap_max_age_days:
        blockers.add("eligible_market_cap_report_is_stale")
        watchlist_status = "unavailable_stale_eligible_universe"
        candidates = []
    if not latest_session:
        blockers.add("exchange_calendar_session_missing")
        watchlist_status = "unavailable_exchange_calendar"
    return {
        "qualification_enabled": True,
        "research_only": True,
        "ranking_method": "Mature near-pivot setups first, then fresh volume-confirmed breakouts within the same rulebook pivot proximity. Ties use volume, pivot distance, history and symbol. Completed breakouts require volume confirmation. Each candidate requires strong fundamentals and a detection and price from the latest completed session.",
        "threshold_rulebook_version": THRESHOLD_RULEBOOK_VERSION,
        "strong_evaluation_count": len(strong_evaluations),
        "watchlist_status": watchlist_status,
        "latest_completed_session": latest_session.isoformat() if latest_session else None,
        "next_trading_session": next_session,
        "items": candidates[:5],
        "blocked_by": sorted(blockers),
    }


def saved_watchlist(db, *, session=None):
    from app.models import ResearchWatchlist
    from app.services.exchange_calendar import latest_completed_session
    if session is None:
        session = latest_completed_session(db, exchange="NSE", segment="NSE_EQ").get("session_date")
    row = db.scalar(select(ResearchWatchlist).where(
        ResearchWatchlist.session_date == date.fromisoformat(session),
    ).order_by(ResearchWatchlist.id.desc()).limit(1)) if session else None
    if row:
        return row.payload
    return {"qualification_enabled": True, "research_only": True, "items": [], "strong_evaluation_count": 0,
            "watchlist_status": "awaiting_completed_screen", "latest_completed_session": session,
            "next_trading_session": None, "blocked_by": ["current_session_snapshot_missing"]}


def publish_watchlist(db, summary):
    from app.models import ResearchWatchlist
    result = list_potential_trade_candidates(db)
    session = result["latest_completed_session"]
    if not session or summary["latest_completed_session"] != session:
        return
    totals = summary["counts"]
    result["coverage"] = {"eligible": summary.get("eligible_listed_rows", summary["eligible_companies"]), "processed": summary["companies_processed"],
                          "current": totals.get("companies_with_current_session_candle", 0)}
    issues = set(result["blocked_by"])
    incomplete = set()
    result["source_report_date"] = summary.get("source_report_date")
    if "source_report_date" in summary and summary["source_report_date"] != session:
        incomplete.add("session_universe_report_missing")
    if not result["coverage"]["eligible"] or result["coverage"]["current"] < result["coverage"]["eligible"]:
        incomplete.add("incomplete_market_coverage")
    if totals.get("companies_with_incomplete_history"):
        incomplete.add("incomplete_historical_coverage")
    if summary["evaluation_errors"]:
        incomplete.add("fundamental_evaluation_failed")
    if totals.get("VCP:DATA_BLOCKED") or totals.get("BULL_FLAG:DATA_BLOCKED"):
        incomplete.add("technical_inputs_blocked")
    if summary.get("needs_review_companies"):
        incomplete.add("incomplete_financial_evidence")
    if summary.get("collection_schedule_errors"):
        incomplete.add("candidate_collection_schedule_failed")
    if summary.get("unique_candidates_with_due_collection_jobs"):
        incomplete.add("candidate_evidence_collection_pending")
    incomplete.update(issues & {"latest_completed_session_detection_missing", "latest_completed_session_price_missing",
                                "material_pattern_data_quality_review_required", "eligible_universe_or_instrument_mapping_not_current"})
    issues.update(incomplete)
    result["blocked_by"] = sorted(issues)
    if incomplete and result["watchlist_status"] in {"available", "empty_no_qualified_candidates"}:
        result["watchlist_status"] = "incomplete_research"
    if saved_watchlist(db, session=session) != result:
        db.add(ResearchWatchlist(session_date=date.fromisoformat(session), payload=result))
        db.flush()
    return result


def research_accounting_basis(db, isin):
    bases = set(db.scalars(select(NormalizedFinancialRecord.accounting_basis).where(
        NormalizedFinancialRecord.company_isin == isin,
    ).distinct()))
    return "standalone" if "standalone" in bases and "consolidated" not in bases else "consolidated"


def _statement_conflicts(records):
    groups = defaultdict(lambda: defaultdict(list))
    for row in records:
        if (row.canonical_unit != "INR" or row.canonical_value is None or row.validation_state != "normalized"
                or row.source not in _OFFICIAL_FINANCIAL_SOURCES
                or set(row.source_dimensions or {}) - _NON_BUSINESS_DIMENSION_FIELDS):
            continue
        groups[(row.source_document_id, row.accounting_basis, row.period_start, row.period_end)][row.financial_concept].append(row)
    conflicts = {}
    for concepts in groups.values():
        for total, left, right, reason in (
            ("total_assets", "total_liabilities", "shareholders_equity", "balance_sheet_does_not_balance"),
            ("cash_closing", "cash_opening", "cash_change_including_fx", "cash_flow_opening_to_closing_mismatch"),
        ):
            rows = [concepts.get(key, []) for key in (total, left, right)]
            if not all(len(group) == 1 for group in rows):
                continue
            a, b, c = [group[0] for group in rows]
            # Half a displayed unit per input permits rounding in the published table.
            tolerance = sum((row.scale_to_canonical or 1) * Decimal(10) ** (
                -len(row.original_value_raw.rstrip(")").partition(".")[2])) / 2 for row in (a, b, c))
            if abs(a.canonical_value - b.canonical_value - c.canonical_value) > tolerance:
                conflicts.update({row.id: reason for row in (a, b, c)})
    return conflicts


def evaluate_company(db: Session, *, company_isin: str, accounting_basis: str,
                     object_store: LocalObjectStore | None = None, allow_inactive=False) -> dict:
    company_isin = company_isin.strip().upper()
    company = db.get(Company, company_isin)
    if company is None:
        raise EvaluationNotFound("Company not found")
    if accounting_basis not in {"standalone", "consolidated"}:
        raise ValueError("Accounting basis must be standalone or consolidated")
    detections = [item for item in current_research_detections(db, company_isin)
                  if item["company_isin"] == company_isin]
    if not detections and not allow_inactive:
        raise EvaluationNotEligible("No current active detection from the autonomous research policy is available")

    records = db.scalars(select(NormalizedFinancialRecord).where(
        NormalizedFinancialRecord.company_isin == company_isin,
        NormalizedFinancialRecord.accounting_basis == accounting_basis,
    ).order_by(NormalizedFinancialRecord.period_end, NormalizedFinancialRecord.id)).all()
    documents_by_id = {}
    document_ids = {row.source_document_id for row in records if row.source_document_id}
    if document_ids:
        documents_by_id = {item.id: item for item in db.scalars(select(SourceDocument).where(
            SourceDocument.id.in_(document_ids),
        )).all()}
    job_ids = {row.source_job_id for row in records if row.source_job_id}
    jobs_by_id = {item.id: item for item in db.scalars(select(CollectionJob).where(
        CollectionJob.id.in_(job_ids),
    )).all()} if job_ids else {}
    reconciliation_rows = db.scalars(select(FinancialReconciliation).where(
        FinancialReconciliation.company_isin == company_isin,
    )).all()
    reconciliations_by_record = defaultdict(list)
    for item in reconciliation_rows:
        reconciliations_by_record[item.provider_record_id].append(item)
        reconciliations_by_record[item.filing_record_id].append(item)

    store = object_store or LocalObjectStore(get_settings().data_objects_dir)
    document_integrity = {}
    accepted, rejected, record_quality = [], [], []
    statement_conflicts = _statement_conflicts(records)
    eps_ends = [r.period_end for r in records if r.financial_concept in {"eps_basic", "eps_diluted"}]
    action_date = db.scalar(select(func.max(CorporateAction.ex_date)).where(
        CorporateAction.company_isin == company_isin, CorporateAction.event_type.in_(("split", "bonus")),
        CorporateAction.ex_date.between(min(eps_ends), max(eps_ends)),
    )) if eps_ends else None
    for record in records:
        document = documents_by_id.get(record.source_document_id)
        reason = _record_rejection_reason(
            record, company_isin=company_isin, accounting_basis=accounting_basis,
            document=document, source_job=jobs_by_id.get(record.source_job_id),
            reconciliations=reconciliations_by_record.get(record.id, []),
            object_store=store, document_integrity=document_integrity,
        )
        reason = reason or statement_conflicts.get(record.id)
        if (not reason and action_date and record.financial_concept in {"eps_basic", "eps_diluted"}
                and record.period_end < action_date and (document is None or document.filing_date < action_date)):
            reason = "eps_comparative_share_basis_unverified_after_split_or_bonus"
        record_quality.append({
            "record_id": record.id,
            "eligible": reason is None,
            "reason": reason,
            "source_document_id": record.source_document_id,
            "document_parse_status": document.parse_status if document else None,
            "document_content_sha256": document.content_sha256 if document else None,
            "source": record.source,
            "source_confidence": "provider_reported_unverified" if record.source == "upstox" else "official_filing",
            "source_publication_date": record.source_publication_date.isoformat() if record.source_publication_date else None,
            "normalization_policy_version": record.normalization_policy_version,
        })
        if reason:
            rejected.append({"record_id": record.id, "financial_concept": record.financial_concept,
                             "period_end": record.period_end.isoformat(), "reason": reason})
        else:
            accepted.append(record)

    selected, duplicate_issues = _select_latest_period_records(accepted)
    metrics_by_concept = defaultdict(list)
    for record in selected:
        metrics_by_concept[record.financial_concept].append(record)
    derived_metrics = _derive_annual_metrics(metrics_by_concept)
    for concept, rows in derived_metrics.items():
        metrics_by_concept[concept].extend(rows)
    for duplicate in duplicate_issues:
        rejected.append(duplicate)

    readiness_rows = db.scalars(select(CompanyDatasetReadiness).where(
        CompanyDatasetReadiness.company_isin == company_isin,
    ).order_by(CompanyDatasetReadiness.dataset_family)).all()
    readiness = [{"dataset_family": row.dataset_family, "state": row.state,
                  "policy_version": row.requirement_policy_version, "calculated_at": row.calculated_at.isoformat()}
                 for row in readiness_rows]
    profile_job = db.scalar(select(CollectionJob).where(
        CollectionJob.company_isin == company_isin,
        CollectionJob.source == "upstox", CollectionJob.operation == "collect_company_profile",
        CollectionJob.status.in_(("completed", "completed_with_issues")),
    ).order_by(CollectionJob.updated_at.desc(), CollectionJob.id.desc()).limit(1))
    profile_result = profile_job.result_json if profile_job and isinstance(profile_job.result_json, dict) else {}
    company_sector = profile_result.get("sector") if isinstance(profile_result.get("sector"), str) else None
    description = profile_result.get("company_profile")
    if isinstance(description, str) and "engaged in the depository services business" in description.casefold():
        company_sector = "Depository services"
    snapshot = {
        "eps_share_basis_action_date": action_date.isoformat() if action_date else None,
        "company_isin": company_isin,
        "accounting_basis": accounting_basis,
        "calculation_policy_version": CALCULATION_POLICY_VERSION,
        "normalization_inputs": [{
            "record_id": row.id, "source_evidence_hash": row.source_evidence_hash,
            "validation_state": row.validation_state, "validation_issues": row.validation_issues,
            "concept": row.financial_concept, "period_end": row.period_end.isoformat(),
            "period_type": row.period_type, "canonical_value": str(row.canonical_value) if row.canonical_value is not None else None,
            "source_document_id": row.source_document_id,
            "source_job_id": row.source_job_id,
            "source_available_at": row.source_available_at.isoformat(),
            "source_confidence": "provider_reported_unverified" if row.source == "upstox" else "official_filing",
        } for row in records],
        "record_quality": record_quality,
        "reconciliations": [{"id": row.id, "provider_record_id": row.provider_record_id,
                             "filing_record_id": row.filing_record_id, "status": row.comparison_status,
                             "policy_version": row.policy_version} for row in reconciliation_rows],
        "technical_detection_ids": [item["identity_sha256"] for item in detections],
        "technical_detections": detections,
        "readiness": readiness,
        "company_profile": {"sector": company_sector, "source_job_id": profile_job.id if profile_job else None},
    }
    input_hash = digest_bytes(canonical_json_bytes(snapshot))
    evaluation_key = digest_bytes(canonical_json_bytes({
        "input_snapshot_sha256": input_hash,
        "company_isin": company_isin,
        "accounting_basis": accounting_basis,
        "calculation_policy_version": CALCULATION_POLICY_VERSION,
        "threshold_rulebook_version": THRESHOLD_RULEBOOK_VERSION,
    }))
    existing = db.scalar(select(FundamentalEvaluation).where(FundamentalEvaluation.evaluation_key == evaluation_key))
    if existing is not None:
        return evaluation_payload(existing)

    result = _build_result(
        company=company, accounting_basis=accounting_basis, detections=detections,
        metrics_by_concept=metrics_by_concept, rejected_records=rejected,
        readiness=readiness, input_hash=input_hash, company_sector=company_sector,
    )
    evaluation = FundamentalEvaluation(
        id=str(uuid4()), evaluation_key=evaluation_key, company_isin=company_isin,
        accounting_basis=accounting_basis, status=result["verdict"],
        calculation_policy_version=CALCULATION_POLICY_VERSION,
        input_snapshot_sha256=input_hash,
        input_record_ids=sorted({row.id for row in records}),
        approval_detection_ids=[item["identity_sha256"] for item in detections],
        result_json=result, created_at=utc_now(),
    )
    db.add(evaluation)
    db.flush()
    return evaluation_payload(evaluation)


def latest_evaluation(db: Session, *, company_isin: str, accounting_basis: str | None = None):
    query = select(FundamentalEvaluation).where(FundamentalEvaluation.company_isin == company_isin.upper())
    if accounting_basis:
        query = query.where(FundamentalEvaluation.accounting_basis == accounting_basis)
    row = db.scalar(query.order_by(FundamentalEvaluation.created_at.desc(), FundamentalEvaluation.id.desc()).limit(1))
    return evaluation_payload(row) if row else None


def evaluation_history(db: Session, *, company_isin: str, accounting_basis: str | None = None, limit: int = 20):
    query = select(FundamentalEvaluation).where(FundamentalEvaluation.company_isin == company_isin.upper())
    if accounting_basis:
        query = query.where(FundamentalEvaluation.accounting_basis == accounting_basis)
    rows = db.scalars(query.order_by(
        FundamentalEvaluation.created_at.desc(), FundamentalEvaluation.id.desc(),
    ).limit(limit)).all()
    return [evaluation_payload(row) for row in rows]


def evaluation_payload(row: FundamentalEvaluation) -> dict:
    return {
        "evaluation_id": row.id,
        "company_isin": row.company_isin,
        "accounting_basis": row.accounting_basis,
        "verdict": row.status,
        "calculation_policy_version": row.calculation_policy_version,
        "input_snapshot_sha256": row.input_snapshot_sha256,
        "approval_detection_ids": row.approval_detection_ids,
        "created_at": row.created_at.isoformat(),
        "result": row.result_json,
    }


def _latest_evaluations_for_company(db: Session, company_isin: str):
    rows = db.scalars(select(FundamentalEvaluation).where(
        FundamentalEvaluation.company_isin == company_isin,
    ).order_by(FundamentalEvaluation.created_at.desc(), FundamentalEvaluation.id.desc())).all()
    result = {}
    for row in rows:
        result.setdefault(row.accounting_basis, evaluation_payload(row))
    return result


def _record_rejection_reason(record, *, company_isin, accounting_basis, document, reconciliations,
                             object_store, document_integrity, source_job=None):
    provider = record.source == "upstox"
    if not provider and record.source not in _OFFICIAL_FINANCIAL_SOURCES:
        return "source_not_permitted_for_research"
    if provider and record.normalization_policy_version != "financial_normalization_autonomous_v1":
        return "source_semantics_not_approved"
    if record.financial_concept not in _MAPPED_CONCEPTS:
        return "concept_mapping_not_approved"
    if record.validation_state != "normalized" or record.validation_issues:
        return "record_validation_not_passed"
    if record.financial_concept in _RATIO_UNITS:
        valid_unit = record.canonical_unit == _RATIO_UNITS[record.financial_concept]
        valid_currency = record.currency in {None, "INR"}
    else:
        expected_unit = "INR/share" if record.financial_concept in {"eps_basic", "eps_diluted"} else "INR"
        valid_unit = record.canonical_unit == expected_unit
        valid_currency = record.currency == "INR"
    if record.canonical_value is None or not valid_unit or not valid_currency:
        return "canonical_currency_value_unavailable"
    try:
        if not _decimal(record.canonical_value).is_finite():
            return "canonical_value_not_finite"
    except ValueError:
        return "canonical_value_invalid"
    supported = _SUPPORTED_NORMALIZATION_POLICIES | {"financial_normalization_autonomous_v1"}
    if record.normalization_policy_version not in supported:
        return "normalization_policy_not_approved_for_evaluation"
    if not provider and any(key not in _NON_BUSINESS_DIMENSION_FIELDS for key in (record.source_dimensions or {})):
        return "dimensioned_fact_not_approved_for_composition"
    if provider:
        if (source_job is None or source_job.source != "upstox" or source_job.company_isin != company_isin
                or source_job.status not in {"completed", "completed_with_issues"}
                or record.source_evidence_hash not in (source_job.output_refs or {}).values()):
            return "provider_response_provenance_mismatch"
        if record.source_evidence_hash not in document_integrity:
            try:
                object_store.read_bytes(record.source_evidence_hash)
                document_integrity[record.source_evidence_hash] = True
            except (OSError, ValueError, StorageIntegrityError):
                document_integrity[record.source_evidence_hash] = False
        if not document_integrity[record.source_evidence_hash]:
            return "provider_response_object_unavailable_or_invalid"
        available_at = record.source_available_at
        if available_at.tzinfo is None:
            available_at = available_at.replace(tzinfo=timezone.utc)
        if available_at > datetime.now(timezone.utc):
            return "provider_response_available_in_the_future"
        if record.source_dimensions.get("accounting_basis") not in {None, accounting_basis}:
            return "provider_response_basis_mismatch"
        if record.source_job_id is None:
            return "provider_response_job_missing"
    else:
        if not record.source_document_id or document is None:
            return "source_document_missing"
        if (document.company_isin != company_isin or document.source != record.source
                or document.accounting_basis != accounting_basis or document.parse_status != "parsed"
                or ("financial" not in document.document_type.casefold() and document.document_type != "annual_report_pdf")
                or document.content_sha256 != record.source_evidence_hash
                or document.filing_date != record.source_publication_date):
            return "source_document_provenance_mismatch"
        if record.source in {"bse", "issuer"}:
            url = urlsplit(document.source_url or "")
            if url.scheme != "https" or not url.hostname or url.username or url.password:
                return "official_source_url_invalid"
            if record.source == "bse" and not (
                url.hostname == "bseindia.com" or url.hostname.endswith(".bseindia.com")
            ):
                return "official_source_url_invalid"
            if record.source == "issuer" and (document.metadata_json or {}).get("issuer_identity_verified") is not True:
                return "issuer_identity_not_verified"
        if document.filing_date > datetime.now(timezone.utc).date():
            return "source_publication_date_is_in_the_future"
        if record.source_evidence_hash not in document_integrity:
            try:
                object_store.read_bytes(record.source_evidence_hash)
                document_integrity[record.source_evidence_hash] = True
            except (OSError, ValueError, StorageIntegrityError):
                document_integrity[record.source_evidence_hash] = False
        if not document_integrity[record.source_evidence_hash]:
            return "source_document_object_unavailable_or_invalid"
    if reconciliations and any(item.comparison_status not in _RECONCILIATION_ACCEPTED for item in reconciliations):
        return "source_reconciliation_semantics_unresolved"
    if record.period_type == "point_in_time" and record.financial_concept in _BALANCE_SHEET_CONCEPTS | _RATIO_UNITS.keys():
        if record.period_start is not None:
            return "reporting_period_invalid"
        return None
    if record.period_type not in {"quarterly", "annual"}:
        return "period_type_not_supported_for_mvp"
    if record.period_start is None or record.period_end < record.period_start:
        return "reporting_period_invalid"
    return None


def _select_latest_period_records(records):
    grouped = defaultdict(list)
    for row in records:
        grouped[(row.financial_concept, row.accounting_basis, row.period_type,
                 row.period_start, row.period_end)].append(row)
    selected, issues = [], []
    for key, candidates in grouped.items():
        official = [row for row in candidates if row.source in _OFFICIAL_FINANCIAL_SOURCES]
        priority_candidates = official or candidates
        def released(row):
            return (row.source_publication_date or date.min) if official else row.source_available_at

        newest = max(map(released, priority_candidates))
        latest = [row for row in priority_candidates if released(row) == newest]
        values = {Decimal(row.canonical_value) for row in latest}
        if len(values) != 1:
            issues.append({"financial_concept": key[0], "period_end": key[4].isoformat(),
                           "reason": "conflicting_latest_source_facts"})
            continue
        selected.append(sorted(latest, key=lambda row: row.id)[0])
        if official:
            official_values = {Decimal(row.canonical_value) for row in official if row.canonical_value is not None}
            secondary_values = {Decimal(row.canonical_value) for row in candidates
                                if row.source not in _OFFICIAL_FINANCIAL_SOURCES and row.canonical_value is not None}
            if official_values and secondary_values and official_values.isdisjoint(secondary_values):
                issues.append({"financial_concept": key[0], "period_end": key[4].isoformat(),
                               "reason": "provider_conflict_official_filing_selected"})
    return selected, issues


def _derive_annual_metrics(by_concept):
    """Calculate ratios only from explicit, period-aligned input records."""
    output = defaultdict(list)

    def at(concept, period_end):
        period_types = {"annual", "point_in_time"} if concept in _BALANCE_SHEET_CONCEPTS else {"annual"}
        rows = [row for row in by_concept.get(concept, [])
                if row.period_type in period_types and row.period_end == period_end]
        if rows:
            official = [row for row in rows if row.source in _OFFICIAL_FINANCIAL_SOURCES]
            preferred = official or rows
            values = {(None if concept in _BALANCE_SHEET_CONCEPTS else row.period_start, row.canonical_value)
                      for row in preferred}
            return preferred[0] if len(values) == 1 else None
        return next((row for row in output.get(concept, []) if row.period_end == period_end), None)

    def derived(concept, value, inputs, formula, unit="percent"):
        if not inputs or value is None or not value.is_finite():
            return None
        source_hash = digest_bytes(canonical_json_bytes({
            "concept": concept, "formula": formula,
            "input_ids": sorted(row.id for row in inputs), "value": str(value),
        }))
        period = inputs[0]
        reference = max(inputs, key=lambda row: (row.source_available_at, row.id))
        return SimpleNamespace(
            id=source_hash, financial_concept=concept, canonical_value=value,
            canonical_unit=unit, accounting_basis=period.accounting_basis,
            period_start=period.period_start, period_end=period.period_end,
            period_type=period.period_type, source="derived", source_document_id=None,
            source_job_id=None, source_evidence_hash=source_hash,
            source_publication_date=reference.source_publication_date,
            source_available_at=reference.source_available_at, original_concept=formula,
            revision_identity="derived", source_dimensions={"formula": formula,
            "input_record_ids": sorted(row.id for row in inputs)},
        )

    annual_periods = sorted({row.period_end for rows in by_concept.values() for row in rows
                             if row.period_type == "annual"})
    explicit_equity_ends = {row.period_end for row in by_concept.get("shareholders_equity", [])
                            if row.period_type in {"annual", "point_in_time"}}
    for period_end in annual_periods:
        assets, liabilities = (at(concept, period_end) for concept in ("total_assets", "total_liabilities"))
        if assets and liabilities and period_end not in explicit_equity_ends:
            row = derived("shareholders_equity",
                          _decimal(assets.canonical_value) - _decimal(liabilities.canonical_value),
                          [assets, liabilities], "total_assets - total_liabilities", unit="INR")
            if row:
                output["shareholders_equity"].append(row)

    for period_end in annual_periods:
        try:
            previous_end = period_end.replace(year=period_end.year - 1)
        except ValueError:
            previous_end = None
        profit = at("profit_attributable_to_parent", period_end) or at("net_profit", period_end)
        if profit and not at("return_on_equity", period_end):
            opening = at("shareholders_equity", previous_end) if previous_end else None
            closing = at("shareholders_equity", period_end)
            if opening and closing:
                denominator = (_decimal(opening.canonical_value) + _decimal(closing.canonical_value)) / 2
                if denominator > 0:
                    row = derived("return_on_equity", _decimal(profit.canonical_value) / denominator * 100,
                                  [profit, opening, closing], "annual_net_profit / average_opening_closing_equity * 100")
                    if row: output["return_on_equity"].append(row)
        if not at("return_on_capital_employed", period_end):
            opening_assets, closing_assets = at("total_assets", previous_end), at("total_assets", period_end)
            opening_current = at("current_liabilities", previous_end)
            closing_current = at("current_liabilities", period_end)
            pbt, finance, other_income = (at(concept, period_end) for concept in
                                          ("profit_before_tax", "finance_costs", "other_income"))
            if all((opening_assets, closing_assets, opening_current, closing_current, pbt, finance, other_income)):
                opening_capital = _decimal(opening_assets.canonical_value) - _decimal(opening_current.canonical_value)
                closing_capital = _decimal(closing_assets.canonical_value) - _decimal(closing_current.canonical_value)
                average_capital = (opening_capital + closing_capital) / 2
                if average_capital > 0:
                    numerator = (_decimal(pbt.canonical_value) + _decimal(finance.canonical_value)
                                 - _decimal(other_income.canonical_value))
                    row = derived("return_on_capital_employed", numerator / average_capital * 100,
                                  [pbt, finance, other_income, opening_assets, closing_assets,
                                   opening_current, closing_current],
                                  "(PBT + finance_costs - other_income) / average_capital_employed * 100")
                    if row: output["return_on_capital_employed"].append(row)
        debt, cash, ebitda = (at(concept, period_end) for concept in
                              ("total_debt", "cash_and_cash_equivalents", "ebitda"))
        if debt is None:
            long_term, short_term = (at(concept, period_end) for concept in ("long_term_debt", "short_term_debt"))
            if long_term and short_term:
                debt = derived("total_debt", _decimal(long_term.canonical_value) + _decimal(short_term.canonical_value),
                               [long_term, short_term], "reported_noncurrent_borrowings + reported_current_borrowings",
                               unit="INR")
                if debt:
                    output["total_debt"].append(debt)
        if ebitda is None:
            ebit, depreciation = (at(concept, period_end) for concept in
                                  ("ebit", "depreciation_and_amortization"))
            if ebit and depreciation:
                ebitda = derived("ebitda", _decimal(ebit.canonical_value) + _decimal(depreciation.canonical_value),
                                 [ebit, depreciation], "EBIT + reported_depreciation_and_amortization", unit="INR")
        if debt and cash and ebitda and _decimal(ebitda.canonical_value) > 0 and not at("net_debt_to_ebitda", period_end):
            row = derived("net_debt_to_ebitda",
                          (_decimal(debt.canonical_value) - _decimal(cash.canonical_value))
                          / _decimal(ebitda.canonical_value),
                          [ebitda, debt, cash], "(interest_bearing_debt - cash_and_cash_equivalents) / EBITDA",
                          unit="ratio")
            if row: output["net_debt_to_ebitda"].append(row)
        current_equity = at("shareholders_equity", period_end)
        if debt and current_equity:
            if _decimal(current_equity.canonical_value) > 0:
                row = derived("debt_to_equity", _decimal(debt.canonical_value)
                              / _decimal(current_equity.canonical_value), [debt, current_equity],
                              "interest_bearing_debt / shareholders_equity", unit="ratio")
                if row: output["debt_to_equity"].append(row)
        current_assets = at("current_assets", period_end)
        current_liabilities_row = at("current_liabilities", period_end)
        if current_assets and current_liabilities_row and _decimal(current_liabilities_row.canonical_value) > 0:
            row = derived("current_ratio", _decimal(current_assets.canonical_value)
                          / _decimal(current_liabilities_row.canonical_value),
                          [current_assets, current_liabilities_row], "current_assets / current_liabilities", unit="ratio")
            if row: output["current_ratio"].append(row)
        cashflow, capex = at("operating_cash_flow", period_end), at("capital_expenditure", period_end)
        if cashflow and capex:
            row = derived("free_cash_flow", _decimal(cashflow.canonical_value) - _decimal(capex.canonical_value),
                          [cashflow, capex], "operating_cash_flow - reported_capital_expenditure", unit="INR")
            if row: output["free_cash_flow"].append(row)
    return dict(output)


def _build_result(*, company, accounting_basis, detections, metrics_by_concept,
                  rejected_records, readiness, input_hash, company_sector=None):
    revenue = metrics_by_concept.get("revenue_from_operations", [])
    revenue_metrics = _growth_metrics("revenue_from_operations", revenue, "revenue")
    revenue_metrics.extend(_annual_cagr_metrics(revenue, "revenue_annual_cagr"))

    earnings_metrics = []
    for concept, name in (
        ("profit_attributable_to_parent", "profit_attributable_to_parent"),
        ("net_profit_continuing_operations", "net_profit_continuing_operations"),
        ("net_profit", "net_profit"),
        ("total_profit", "total_profit"),
        ("profit_before_exceptional_items_and_tax", "profit_before_exceptional_items_and_tax"),
        ("eps_basic", "eps_basic"),
        ("eps_diluted", "eps_diluted"),
    ):
        earnings_metrics.extend(_growth_metrics(concept, metrics_by_concept.get(concept, []), name))

    profitability_metrics = _margin_metrics(metrics_by_concept)
    cashflow_metrics = _cashflow_metrics(metrics_by_concept)
    composition_reasons = ["production_qualification_disabled"]
    if not detections or not all(item["production_qualification_enabled"] for item in detections):
        composition_reasons.append("technical_detection_not_production_qualified")
    readiness_by_family = {item["dataset_family"]: item["state"] for item in readiness}
    required_readiness = (
        f"financial_income_quarterly_{accounting_basis}",
        f"financial_income_annual_{accounting_basis}",
        f"financial_balance_sheet_{accounting_basis}",
        f"financial_cash_flow_{accounting_basis}",
    )
    for family in required_readiness:
        state = readiness_by_family.get(family)
        if state != "ready":
            composition_reasons.append(f"dataset_not_ready:{family}:{state or 'missing'}")
    branches = [
        {
            "branch": 1, "name": "business_quality_and_classification", "status": "insufficient_data",
            "classifications": [{"category": category, "state": "unclassified",
                                 "review_state": "not_reviewed", "evidence": [],
                                 "explanation": "Classification requires reviewed company and industry evidence; market capitalization alone is not a classification."}
                                for category in ("market_leader", "top_competitor", "institutional_favourite", "turnaround")],
            "metrics": [], "missing_evidence": ["market_share_or_peer_position", "industry_growth", "business_quality_review"],
        },
        _branch(2, "revenue_growth", revenue_metrics, ["revenue_from_operations"], rejected_records,
                {"revenue_from_operations", "provider_reported:revenue"}),
        _branch(3, "earnings_and_eps", earnings_metrics,
                ["profit_attributable_to_parent", "eps_basic", "eps_diluted"], rejected_records,
                {"profit_attributable_to_parent", "net_profit_continuing_operations", "total_profit",
                 "profit_before_exceptional_items_and_tax", "eps_basic", "eps_diluted",
                 "provider_reported:net_profit", "provider_reported:operating_profit"}),
        _branch(4, "profitability_and_returns", profitability_metrics,
                ["profit_before_tax", "profit_attributable_to_parent", "revenue_from_operations"], rejected_records,
                {"profit_before_tax", "profit_attributable_to_parent", "revenue_from_operations",
                 "provider_reported:revenue", "provider_reported:operating_profit", "provider_reported:net_profit"}),
        _branch(6, "cash_flow_and_earnings_quality", cashflow_metrics,
                ["operating_cash_flow", "profit_attributable_to_parent"], rejected_records,
                {"operating_cash_flow", "profit_attributable_to_parent", "provider_reported:net_profit"}),
    ]
    research_policy = _evaluate_v1_research_policy(metrics_by_concept, company_sector)
    composition_reasons.extend(research_policy["review_reasons"])
    composition_reasons.extend(research_policy["rejection_reasons"])
    return {
        "company_isin": company.isin,
        "company_name": company.legal_name,
        "accounting_basis": accounting_basis,
        "as_of": utc_now().isoformat(),
        "calculation_policy_version": CALCULATION_POLICY_VERSION,
        "threshold_rulebook": {
            "version": THRESHOLD_RULEBOOK_VERSION, "status": "research_only",
            "scope": "versioned research qualification; trading automation remains disabled",
        },
        "production_qualification_enabled": PRODUCTION_QUALIFICATION_ENABLED,
        "input_snapshot_sha256": input_hash,
        "technical_detections": detections,
        "dataset_readiness": readiness,
        "data_quality": {
            "eligible_source_record_count": sum(row.source != "derived"
                                                 for rows in metrics_by_concept.values() for row in rows),
            "derived_metric_count": sum(row.source == "derived"
                                         for rows in metrics_by_concept.values() for row in rows),
            "rejected_record_count": len(rejected_records),
            "rejected_record_reasons": rejected_records,
            "source_confidence": "provider_reported_unverified" if any(
                row.source == "upstox" for rows in metrics_by_concept.values() for row in rows
            ) else "official_filing_or_missing",
            "source_policy": "NSE filing hashes and parsed provenance, or Upstox response hashes and completed job provenance, are checked. Provider values remain unverified absent independent corroboration.",
        },
        "company_profile": {"sector": company_sector},
        "financial_statements": [{
            "record_id": row.id, "concept": row.financial_concept,
            "value": _format_decimal(_decimal(row.canonical_value)), "unit": row.canonical_unit,
            "period_start": row.period_start.isoformat() if row.period_start else None,
            "period_end": row.period_end.isoformat(), "period_type": row.period_type,
            "accounting_basis": row.accounting_basis, "source": row.source,
            "source_confidence": "provider_reported_unverified" if row.source == "upstox" else "official_filing",
            "source_reference": row.source_ref, "source_evidence_sha256": row.source_evidence_hash,
            "source_available_at": row.source_available_at.isoformat(),
        } for rows in metrics_by_concept.values() for row in rows if row.source != "derived"],
        "derived_metrics": [
            {"concept": row.financial_concept, "value": _format_decimal(_decimal(row.canonical_value)),
             "unit": row.canonical_unit, "formula": row.original_concept,
             "evidence": _evidence(row)}
            for rows in metrics_by_concept.values() for row in rows if row.source == "derived"
        ],
        "branches": branches,
        "research_policy": research_policy,
        "verdict": research_policy["verdict"],
        "composition": {
            "verdict": research_policy["verdict"],
            "reasons": composition_reasons,
            "qualifies_potential_trade_candidate": False,
            "research_qualifies": research_policy["verdict"] == "strong_fundamentals",
            "production_qualification_enabled": False,
        },
    }


def _evaluate_v1_research_policy(by_concept, sector):
    sector_text = (sector or "").casefold()
    financial_sector = any(token in sector_text for token in (
        "bank", "insurance", "financial service", "finance", "nbfc", "capital market", "lending", "depository",
    ))
    if financial_sector:
        return _evaluate_financial_sector_research_policy(by_concept, sector)
    annual_end = _latest_reported_annual_end(by_concept)
    quarter_end = _latest_reported_quarter_end(by_concept)
    checks = []
    revenue = by_concept.get("revenue_from_operations", [])
    checks.append(_latest_growth_check(
        "quarterly_sales_yoy", revenue, count=3, minimum=Decimal(0), strict_minimum=True, expected_end=quarter_end,
    ))
    eps_basic = by_concept.get("eps_basic", [])
    eps_diluted = by_concept.get("eps_diluted", [])
    eps_records = eps_basic if eps_basic else eps_diluted
    eps_source = "eps_basic" if eps_basic else "eps_diluted" if eps_diluted else "eps_basic_or_diluted"
    checks.append(_latest_growth_check(
        "quarterly_eps_yoy", eps_records, count=2, minimum=Decimal(20), concept=eps_source, expected_end=quarter_end,
    ))

    annual_sales = _annual_cagr_metrics(revenue, "revenue_annual_cagr")
    cagr = annual_sales[0]
    if cagr.get("value") is not None and cagr["period"]["end"] == annual_end.isoformat():
        value = _decimal(annual_sales[0]["value"])
        checks.append({"criterion": "three_year_annual_sales_cagr", "state": "met" if value > 0 else "failed",
                       "threshold": "> 0%", "value": _format_decimal(value), "unit": "percent",
                       "evidence": annual_sales[0].get("evidence", [])})
    else:
        checks.append({"criterion": "three_year_annual_sales_cagr", "state": "review_required",
                       "threshold": "> 0%", "value": None,
                       "reason": cagr.get("reason", "latest_fiscal_year_evidence_missing")})

    annual_eps = eps_records
    checks.append(_latest_growth_check(
        "annual_eps_growth_trend", annual_eps, count=1, minimum=Decimal(0), period_type="annual",
        concept=eps_source, strict_minimum=True, expected_end=annual_end,
    ))
    checks.extend([
        _latest_value_check("roe", by_concept.get("return_on_equity", []), minimum=Decimal(15),
                            period_type="annual", expected_end=annual_end, unit="percent"),
        _latest_value_check("roce", by_concept.get("return_on_capital_employed", []), minimum=Decimal(15),
                            period_type="annual", expected_end=annual_end, unit="percent"),
        _latest_value_check("latest_annual_operating_cash_flow", by_concept.get("operating_cash_flow", []),
                            minimum=Decimal(0), period_type="annual", expected_end=annual_end,
                            unit="INR", strict_minimum=True),
        _latest_value_check("net_debt_to_ebitda", by_concept.get("net_debt_to_ebitda", []),
                            maximum=Decimal(3), period_type="annual", expected_end=annual_end, unit="ratio"),
    ])

    hard_failures = [item for item in checks if item["state"] == "failed"]
    review_reasons = [item.get("reason", item["criterion"] + "_requires_review")
                      for item in checks if item["state"] == "review_required"]
    verdict = ("weak_fundamentals" if hard_failures else
               "needs_review" if review_reasons else "strong_fundamentals")
    preferences = [
        {"criterion": "margin_trend", "state": "comparative_preference", "reason":
         "Net margin and PBT margin are displayed by period; operating margin is unmapped and no numeric stability threshold was supplied."},
        {"criterion": "ownership_and_pledging", "state": "comparative_preference", "reason":
         "Promoter, FII, DII, retail and pledge trends are reviewed when collected; no combined ownership cutoff applies."},
        {"criterion": "peer_growth_and_emerging_competitors", "state": "comparative_preference", "reason":
         "Peer taxonomy and emerging-competitor evidence are not available in the normalized research inputs."},
    ]
    return {
        "version": THRESHOLD_RULEBOOK_VERSION,
        "label": "Autonomous V1 research policy; provider-only evidence is disclosed",
        "scope": "nonfinancial companies with comparable records and explicit source provenance",
        "production_qualification_enabled": False,
        "verdict": verdict,
        "checks": checks,
        "rejection_reasons": [item["criterion"] + "_below_policy" for item in hard_failures],
        "review_reasons": review_reasons,
        "comparative_preferences": preferences,
    }


def _evaluate_financial_sector_research_policy(by_concept, sector):
    annual_end = _latest_reported_annual_end(by_concept)
    profits = (by_concept.get("profit_attributable_to_parent") or by_concept.get("net_profit")
               or by_concept.get("net_profit_continuing_operations", []))
    eps = by_concept.get("eps_basic") or by_concept.get("eps_diluted", [])
    checks = [
        _latest_growth_check("annual_net_profit_growth", profits, count=1, minimum=Decimal(0),
                             period_type="annual", strict_minimum=True, expected_end=annual_end),
        _latest_value_check("roe", by_concept.get("return_on_equity", []), minimum=Decimal(15),
                            period_type="annual", expected_end=annual_end, unit="percent"),
        _latest_growth_check("quarterly_eps_yoy", eps, count=1, minimum=Decimal(20), concept="eps_basic_or_diluted",
                             expected_end=_latest_reported_quarter_end(by_concept)),
    ]
    sector_text = (sector or "").casefold()
    if "insurance" in sector_text:
        sector_metrics = (("solvency_ratio", "solvency_ratio"),)
    elif "bank" in sector_text:
        sector_metrics = (("gross_non_performing_assets", "GNPA"),
                          ("net_non_performing_assets", "NNPA"),
                          ("capital_adequacy_ratio", "capital_adequacy_ratio"))
    elif "nbfc" in sector_text or "lending" in sector_text:
        sector_metrics = (("gross_non_performing_assets", "GNPA"),
                          ("net_non_performing_assets", "NNPA"))
    else:
        sector_metrics = ()
    if not sector_metrics:
        checks.append({"criterion": "financial_subsector_metrics", "state": "review_required",
                       "value": sector, "reason": "financial_subsector_policy_not_mapped"})
    for concept, title in sector_metrics:
        rows = by_concept.get(concept, [])
        checks.append({"criterion": title, "state": "review_required",
                       "value": None if not rows else _format_decimal(_decimal(max(rows, key=lambda row: row.period_end).canonical_value)),
                       "reason": "sector_metric_not_collected" if not rows else "subsector_threshold_not_established",
                       "evidence": [_evidence(max(rows, key=lambda row: row.period_end))] if rows else []})
    failures = [item for item in checks if item["state"] == "failed"]
    reviews = [item.get("reason", item["criterion"] + "_requires_review")
               for item in checks if item["state"] == "review_required"]
    return {
        "version": "financial_sector_research_v1_2026_11",
        "label": "Autonomous financial-sector research policy; provider-only evidence is disclosed",
        "scope": "banks, insurers, NBFCs and lenders; industrial leverage metrics are not applied",
        "production_qualification_enabled": False,
        "verdict": "weak_fundamentals" if failures else "needs_review" if reviews else "strong_fundamentals",
        "checks": checks,
        "rejection_reasons": [item["criterion"] + "_below_policy" for item in failures],
        "review_reasons": reviews,
        "comparative_preferences": [],
        "sector": sector,
    }


def _latest_growth_check(criterion, records, *, count, minimum, period_type="quarterly", concept=None,
                         strict_minimum=False, expected_end=None):
    threshold = f"{'>' if strict_minimum else '>='} {_format_decimal(minimum)}%"
    by_end = defaultdict(list)
    for row in records:
        if row.period_type == period_type:
            by_end[row.period_end].append(row)
    end = expected_end or max(by_end, default=None)
    rows = {}
    for period_end, matches in by_end.items():
        signatures = {(getattr(row, "period_start", None), row.canonical_value) for row in matches}
        if len(signatures) == 1:
            rows[period_end] = matches[0]
    target_ends = [end] if end else []
    if end and period_type == "quarterly":
        for offset in range(1, count):
            year, month_idx = divmod(end.year * 12 + (end.month - 1) - 3 * offset, 12)
            target_ends.append(date(year, month_idx + 1, monthrange(year, month_idx + 1)[1]))
    latest = [rows[day] for day in reversed(target_ends) if day in rows]
    observations = []
    failed = False
    missing_reason = f"requires_{count}_comparable_{period_type}_periods" if len(latest) < count else None
    if missing_reason and period_type == "annual" and by_end:
        missing_reason = "latest_fiscal_year_evidence_missing"
    for current in latest:
        try:
            prior = rows.get(current.period_end.replace(year=current.period_end.year - 1))
        except ValueError:
            prior = None
        if prior is None:
            missing_reason = "comparable_prior_year_period_missing"
            continue
        prior_value, current_value = _decimal(prior.canonical_value), _decimal(current.canonical_value)
        if prior_value <= 0 or current_value < 0:
            missing_reason = "nonpositive_earnings_base_or_negative_current_value"
            continue
        growth = (current_value / prior_value - Decimal(1)) * Decimal(100)
        observations.append({"period_end": current.period_end.isoformat(), "value": _format_decimal(growth),
                             "evidence": [_evidence(current), _evidence(prior)]})
        failed |= growth <= minimum if strict_minimum else growth < minimum
    if missing_reason and not failed:
        return {"criterion": criterion, "state": "review_required", "threshold": threshold,
                "value": None, "reason": missing_reason, "observations": observations,
                "evidence": [_evidence(row) for row in latest]}
    result = {"criterion": criterion, "state": "failed" if failed else "met",
            "threshold": threshold, "value": [item["value"] for item in observations],
            "source_concept": concept, "observations": observations}
    if missing_reason:
        result["reason"] = missing_reason
    return result


def _latest_reported_annual_end(by_concept):
    return max((row.period_end for rows in by_concept.values() for row in rows
                if row.period_type == "annual" and row.source != "derived"), default=None)


def _latest_reported_quarter_end(by_concept):
    concepts = ("revenue_from_operations", "eps_basic", "eps_diluted", "profit_attributable_to_parent", "net_profit")
    return max((row.period_end for concept in concepts for row in by_concept.get(concept, [])
                if row.period_type == "quarterly"), default=None)


def _latest_value_check(criterion, records, *, minimum=None, maximum=None, period_type=None, unit,
                        strict_minimum=False, expected_end=None):
    candidates = [row for row in records if period_type is None or row.period_type == period_type]
    threshold = (("> " if strict_minimum else ">= ") + str(minimum) if minimum is not None else "")
    if maximum is not None:
        threshold += (" and " if threshold else "") + f"<= {maximum}"
    if not candidates:
        return {"criterion": criterion, "state": "review_required", "value": None, "unit": unit,
                "threshold": threshold,
                "reason": "required_mapped_financial_evidence_missing"}
    latest = max(candidates, key=lambda row: row.period_end)
    if expected_end is not None and latest.period_end != expected_end:
        return {"criterion": criterion, "state": "review_required", "value": None, "unit": unit,
                "threshold": threshold, "reason": "latest_fiscal_year_evidence_missing",
                "evidence": [_evidence(latest)]}
    value = _decimal(latest.canonical_value)
    passed = (minimum is None or (value > minimum if strict_minimum else value >= minimum)) \
        and (maximum is None or value <= maximum)
    return {"criterion": criterion, "state": "met" if passed else "failed", "value": _format_decimal(value),
            "unit": unit, "threshold": threshold, "period_end": latest.period_end.isoformat(),
            "evidence": [_evidence(latest)]}


def _branch(number, name, metrics, required_concepts, rejected_records, blocker_concepts):
    metric_states = {metric.get("status") for metric in metrics}
    observed_concepts = {evidence.get("financial_concept") for metric in metrics
                         for evidence in metric.get("evidence", [])}
    aliases = {"provider_reported:revenue": "revenue_from_operations",
               "provider_reported:operating_profit": "operating_profit",
               "provider_reported:net_profit": "net_profit"}
    blocked = any(item["financial_concept"] in blocker_concepts
                  and aliases.get(item["financial_concept"], item["financial_concept"]) not in observed_concepts
                  for item in rejected_records)
    if blocked:
        status = "review"
    elif "calculated_no_threshold" in metric_states:
        status = "calculated_research_only"
    elif "review" in metric_states:
        status = "review"
    else:
        status = "insufficient_data"
    return {"branch": number, "name": name, "status": status, "metrics": metrics,
            "missing_evidence": [concept for concept in required_concepts if concept not in observed_concepts],
            "thresholds_applied": False}


def _growth_metrics(concept, records, prefix):
    quarters = sorted((row for row in records if row.period_type == "quarterly"), key=lambda row: row.period_end)
    annuals = sorted((row for row in records if row.period_type == "annual"), key=lambda row: row.period_end)
    metrics = []
    for current in quarters:
        prior = next((row for row in quarters if row.period_end.year == current.period_end.year - 1
                      and row.period_end.month == current.period_end.month
                      and row.period_end.day == current.period_end.day), None)
        if prior:
            metrics.append(_growth_observation(f"{prefix}_quarterly_yoy", current, prior))
    for current, prior in zip(quarters[1:], quarters[:-1]):
        if _quarter_distance(prior.period_end, current.period_end) == 1:
            item = _growth_observation(f"{prefix}_quarterly_sequential", current, prior)
            item["interpretation_note"] = "Sequential changes can be seasonal and are not a standalone pass criterion."
            metrics.append(item)
    for current in annuals:
        prior = next((row for row in annuals if row.period_end.year == current.period_end.year - 1
                      and row.period_end.month == current.period_end.month
                      and row.period_end.day == current.period_end.day), None)
        if prior:
            metrics.append(_growth_observation(f"{prefix}_annual_yoy", current, prior))
    return metrics


def _growth_observation(metric, current, prior):
    current_value, prior_value = _decimal(current.canonical_value), _decimal(prior.canonical_value)
    status, value, reason = "calculated_no_threshold", None, None
    if prior_value <= 0 or current_value < 0:
        status, reason = "review", "negative_or_zero_base_not_comparable"
    else:
        value = (current_value / prior_value - Decimal(1)) * Decimal(100)
    return _metric(metric, value, "percent", current, prior, status=status, reason=reason,
                   formula="(current_period / comparable_prior_period - 1) * 100")


def _annual_cagr_metrics(records, metric):
    annuals = sorted((row for row in records if row.period_type == "annual"), key=lambda row: row.period_end)
    if len(annuals) < 4:
        return [{"metric": metric, "status": "insufficient_data", "value": None, "unit": "percent",
                 "reason": "requires_at_least_four_comparable_annual_periods_for_three_year_cagr",
                 "evidence": [_evidence(row) for row in annuals]}]
    observations = []
    for end_index in range(len(annuals) - 1, 2, -1):
        end = annuals[end_index]
        start = next((row for row in annuals[:end_index]
                      if row.period_end.year == end.period_end.year - 3
                      and row.period_end.month == end.period_end.month
                      and row.period_end.day == end.period_end.day), None)
        if start:
            contiguous = {
                row.period_end.year for row in annuals
                if row.period_end.month == end.period_end.month and row.period_end.day == end.period_end.day
                and start.period_end.year <= row.period_end.year <= end.period_end.year
            }
            if contiguous == set(range(start.period_end.year, end.period_end.year + 1)):
                observations.append((start, end))
                break
    if not observations:
        return [{"metric": metric, "status": "insufficient_data", "value": None, "unit": "percent",
                 "reason": "no_contiguous_three_year_annual_comparison", "evidence": [_evidence(row) for row in annuals]}]
    start, end = observations[0]
    first, last = _decimal(start.canonical_value), _decimal(end.canonical_value)
    if first <= 0 or last < 0:
        return [_metric(metric, None, "percent", end, start, status="review",
                        reason="negative_or_zero_base_not_comparable",
                        formula="((end_value / start_value) ** (1 / years) - 1) * 100")]
    value = (last / first) ** (Decimal(1) / Decimal(3))
    return [_metric(metric, (value - Decimal(1)) * Decimal(100), "percent", end, start,
                    formula="((end_value / start_value) ** (1 / years) - 1) * 100", years=3)]


def _margin_metrics(by_concept):
    metrics = []
    for profit_concept, name in (("operating_profit", "operating_profit_margin"),
                                 ("profit_before_tax", "profit_before_tax_margin"),
                                 ("profit_attributable_to_parent", "net_profit_margin"),
                                 ("net_profit", "net_profit_margin")):
        profits = by_concept.get(profit_concept, [])
        if profit_concept == "profit_attributable_to_parent" and by_concept.get("net_profit"):
            continue
        revenues = by_concept.get("revenue_from_operations", [])
        for profit in profits:
            revenue = next((row for row in revenues if row.period_start == profit.period_start
                            and row.period_end == profit.period_end and row.period_type == profit.period_type
                            and row.accounting_basis == profit.accounting_basis), None)
            if not revenue:
                continue
            denominator = _decimal(revenue.canonical_value)
            if denominator == 0:
                metrics.append(_metric(name, None, "percent", profit, revenue, status="review",
                                       reason="zero_revenue_denominator", formula="profit / revenue * 100"))
            else:
                metrics.append(_metric(name, _decimal(profit.canonical_value) / denominator * Decimal(100),
                                       "percent", profit, revenue, formula="profit / revenue * 100"))
    return metrics


def _cashflow_metrics(by_concept):
    cashflows = by_concept.get("operating_cash_flow", [])
    profits = (by_concept.get("profit_attributable_to_parent") or by_concept.get("net_profit")
               or by_concept.get("net_profit_continuing_operations", []))
    metrics = []
    for cashflow in cashflows:
        profit = next((row for row in profits if row.period_start == cashflow.period_start
                       and row.period_end == cashflow.period_end and row.period_type == cashflow.period_type
                       and row.accounting_basis == cashflow.accounting_basis), None)
        if not profit:
            continue
        pat = _decimal(profit.canonical_value)
        if pat <= 0:
            metrics.append(_metric("operating_cash_flow_to_pat", None, "percent", cashflow, profit,
                                   status="review", reason="non_positive_pat_not_comparable",
                                   formula="operating_cash_flow / reported_net_profit * 100"))
        else:
            metrics.append(_metric("operating_cash_flow_to_pat",
                                   _decimal(cashflow.canonical_value) / pat * Decimal(100),
                                   "percent", cashflow, profit,
                                   formula="operating_cash_flow / reported_net_profit * 100"))
    return metrics


def _metric(name, value, unit, current, comparison, *, status="calculated_no_threshold", reason=None,
            formula, years=None):
    output = {
        "metric": name, "status": status,
        "value": _format_decimal(value) if value is not None else None,
        "unit": unit, "formula": formula,
        "period": {"start": current.period_start.isoformat() if current.period_start else None,
                   "end": current.period_end.isoformat(), "type": current.period_type},
        "accounting_basis": current.accounting_basis,
        "evidence": [_evidence(current), _evidence(comparison)],
    }
    if reason:
        output["reason"] = reason
    if years is not None:
        output["years"] = years
    return output


def _evidence(row):
    evidence = {
        "record_id": row.id,
        "source": row.source,
        "source_document_id": row.source_document_id,
        "source_evidence_sha256": row.source_evidence_hash,
        "source_publication_date": row.source_publication_date.isoformat() if row.source_publication_date else None,
        "source_concept": row.original_concept,
        "financial_concept": row.financial_concept,
        "value": _format_decimal(_decimal(row.canonical_value)),
        "unit": row.canonical_unit,
    }
    if row.source == "derived":
        evidence["formula"] = row.original_concept
        evidence["input_record_ids"] = (row.source_dimensions or {}).get("input_record_ids", [])
    return evidence


def _decimal(value):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Fundamental metric input is not a valid decimal") from exc
    if not result.is_finite():
        raise ValueError("Fundamental metric input is not finite")
    return result


def _format_decimal(value):
    return format(value.quantize(Decimal("0.000001")).normalize(), "f")


def _quarter_distance(previous: date, current: date):
    return (current.year - previous.year) * 4 + (current.month - previous.month) // 3
