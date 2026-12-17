from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import aliased

from app.models import (
    CollectionJob, Company, CompanyDatasetReadiness, CorporateAction, FundamentalEvaluation, Instrument,
    MarketCandleAdjusted, MarketCandleRaw, NSEReportImport, NSEReportRow, TechnicalPatternResult,
)
from app.services.technical_detections import (
    AUTONOMOUS_RESEARCH_POLICY_VERSION, ENGINE_VERSION, _normalise_bars, detection_input_series_matches,
    evaluate_daily_patterns, load_rulebook, persist_daily_patterns,
)
from app.services.exchange_calendar import latest_completed_session, latest_sessions
from app.services.universe import MARKET_CAP_CEILING_INR, MARKET_CAP_FLOOR_INR


ACTIVE_VCP_STATES = {
    "FORMING", "NEAR_PIVOT", "BREAKOUT_ATTEMPT",
    "BREAKOUT_PRICE_CONFIRMED", "BREAKOUT_VOLUME_CONFIRMED",
}
PREVIEW_BLOCKERS = [
    "Historical provider price basis is unverified.",
    "Independent corporate-action coverage is not verified.",
]
AUTONOMOUS_ACTIVE_STATES = set(ACTIVE_VCP_STATES)
COMPATIBLE_SUPPLEMENT_BASIS = "exact_ohlcv_overlap_with_upstox"
SUPPLEMENT_SOURCES = ("yahoo", "nse_bhavcopy", "secondary_eod")


def _research_candle_admitted():
    primary = aliased(MarketCandleRaw)
    native_nse = and_(MarketCandleRaw.source == "nse_udiff", ~select(primary.id).where(
        primary.instrument_key == MarketCandleRaw.instrument_key, primary.timeframe == "1D",
        primary.source == "upstox",
    ).exists())
    return or_(MarketCandleRaw.source == "upstox", native_nse, and_(
        MarketCandleRaw.source.in_(SUPPLEMENT_SOURCES),
        select(CollectionJob.id).where(
            CollectionJob.company_isin == MarketCandleRaw.company_isin,
            CollectionJob.source == MarketCandleRaw.source,
            CollectionJob.operation == "collect_compatible_session_candles",
            CollectionJob.status == "completed",
            CollectionJob.requested_to_date == MarketCandleRaw.candle_date,
            CollectionJob.result_json["price_basis"].as_string() == COMPATIBLE_SUPPLEMENT_BASIS,
            CollectionJob.result_json["raw_response_hash"].as_string() == MarketCandleRaw.raw_response_hash,
            CollectionJob.result_json["overlap_payload_hash"].as_string().is_not(None),
        ).exists(),
    ))


def _research_series_rows(rows, supplemental_candles=None):
    if supplemental_candles is None:
        upstox_dates = {row.candle_date for row in rows if row.source == "upstox"}
        return [row for row in rows if row.source == "upstox" or row.candle_date not in upstox_dates]
    manifest = {(item["date"], item["source"], item["payload_hash"]) for item in supplemental_candles}
    supplemental_dates = {day for day, _, _ in manifest}
    return [row for row in rows if (
        (row.source == "upstox" and row.candle_date.isoformat() not in supplemental_dates)
        or (row.candle_date.isoformat(), row.source, row.payload_hash) in manifest
    )]


def _eligible_companies(db, through=None):
    query = select(NSEReportImport)
    if through:
        query = query.where(NSEReportImport.report_date <= through)
    report = db.scalar(query.order_by(
        NSEReportImport.report_date.desc(), NSEReportImport.imported_at.desc(),
    ).limit(1))
    if report is None:
        return {"source_report_date": None}, []
    source_rows = db.execute(select(
        NSEReportRow.company_isin, NSEReportRow.mapping_status, NSEReportRow.market_cap_inr,
        NSEReportRow.row_payload["Category"].as_string().label("category"),
    ).where(
        NSEReportRow.archive_sha256 == report.archive_sha256,
        NSEReportRow.family == "market_cap", NSEReportRow.series == "EQ",
        NSEReportRow.market_cap_inr.is_not(None),
    )).all()
    listed = [row for row in source_rows if row.category == "Listed"]
    mapped_by_isin = defaultdict(list)
    eligible_by_isin = defaultdict(list)
    for row in source_rows:
        if row.company_isin and row.mapping_status == "mapped":
            mapped_by_isin[row.company_isin].append(row)
    for row in listed:
        if (row.company_isin and row.mapping_status == "mapped"
                and MARKET_CAP_FLOOR_INR < row.market_cap_inr < MARKET_CAP_CEILING_INR):
            eligible_by_isin[row.company_isin].append(row)
    isins = list(eligible_by_isin)
    instruments = db.scalars(select(Instrument).where(
        Instrument.company_isin.in_(isins), Instrument.exchange == "NSE",
        Instrument.segment == "NSE_EQ", Instrument.instrument_type == "EQ",
        Instrument.active_in_latest_master.is_(True),
    )).all() if isins else []
    instruments_by_isin = defaultdict(list)
    for instrument in instruments:
        instruments_by_isin[instrument.company_isin].append(instrument)
    companies = {row.isin: row for row in db.scalars(select(Company).where(
        Company.isin.in_(isins),
    )).all()} if isins else {}
    safe = []
    for isin, rows in eligible_by_isin.items():
        if len(rows) != 1 or len(mapped_by_isin[isin]) != 1 or len(instruments_by_isin[isin]) != 1:
            continue
        company = companies.get(isin)
        if company is None:
            continue
        row = rows[0]
        instrument = instruments_by_isin[isin][0]
        safe.append({
            "company_isin": isin, "company_name": company.legal_name,
            "symbol": instrument.trading_symbol, "market_cap_inr": str(row.market_cap_inr),
            "market_cap_report_date": report.report_date.isoformat(),
        })
    safe.sort(key=lambda item: (-Decimal(item["market_cap_inr"]), item["symbol"]))
    return {"source_report_date": report.report_date.isoformat(), "eligible_listed_rows": sum(
        MARKET_CAP_FLOOR_INR < row.market_cap_inr < MARKET_CAP_CEILING_INR for row in listed
    )}, safe


def session_returns(db, isins, session):
    if not session or not isins:
        return {}
    dates = latest_sessions(db, exchange="NSE", segment="NSE_EQ", to_date=session, count=2)
    if len(dates) != 2 or dates[-1] != session.isoformat():
        return {}
    previous, current = map(date.fromisoformat, dates)
    quotes = defaultdict(lambda: defaultdict(list))
    for isin, key, day, source, close in db.execute(select(
        MarketCandleRaw.company_isin, MarketCandleRaw.instrument_key, MarketCandleRaw.candle_date,
        MarketCandleRaw.source, MarketCandleRaw.close,
    ).join(Instrument, Instrument.instrument_key == MarketCandleRaw.instrument_key).where(
        MarketCandleRaw.company_isin.in_(isins), MarketCandleRaw.candle_date.in_((previous, current)),
        MarketCandleRaw.timeframe == "1D", Instrument.exchange == "NSE", Instrument.segment == "NSE_EQ",
        Instrument.company_isin == MarketCandleRaw.company_isin, Instrument.active_in_latest_master.is_(True),
        _research_candle_admitted(),
    )):
        quotes[isin][day].append((key, source, close))
    returns = {}
    for isin, days in quotes.items():
        pair = []
        for day in (previous, current):
            primary = [row for row in days[day] if row[1] == "upstox"] or days[day]
            if len(primary) == 1:
                pair.append(primary[0])
        if len(pair) == 2 and pair[0][0] == pair[1][0] and min(pair[0][2], pair[1][2]) > 0:
            returns[isin] = (pair[1][2] - pair[0][2]) * 100 / pair[0][2]
    return returns


def run_autonomous_research_screen(db, *, batch_size=25, company_isins=None):
    """Run the frozen daily detectors on stored prices and persist each outcome."""
    if not 1 <= batch_size <= 100:
        raise ValueError("batch_size must be between 1 and 100")
    from app.services.fundamental_evaluation import EvaluationNotEligible, evaluate_company, research_accounting_basis

    report, companies = _eligible_companies(db)
    if company_isins is not None:
        requested_isins = {isin.strip().upper() for isin in company_isins}
        companies = [item for item in companies if item["company_isin"] in requested_isins]
    latest = latest_completed_session(db, exchange="NSE", segment="NSE_EQ")
    latest_session = date.fromisoformat(latest["session_date"]) if latest.get("session_date") else None
    from app.config import get_settings
    required_sessions = get_settings().daily_initial_candle_sessions
    from app.services.listing_dates import latest_register, listed_since
    register = latest_register(db)
    expected = set(latest_sessions(db, exchange="NSE", segment="NSE_EQ", to_date=latest_session,
                                   count=required_sessions)) if latest_session else set()
    changes = session_returns(db, [item["company_isin"] for item in companies], latest_session)
    companies.sort(key=lambda item: changes.get(item["company_isin"], 0) <= 0)
    totals = Counter()
    candidate_isins = set()
    collection_isins = set()
    evaluated = set()
    needs_review = set()
    failed_evaluations = {}
    normalization_issues = {}

    for offset in range(0, len(companies), batch_size):
        batch = companies[offset:offset + batch_size]
        isins = [item["company_isin"] for item in batch]
        instruments = db.scalars(select(Instrument).where(
            Instrument.company_isin.in_(isins), Instrument.exchange == "NSE",
            Instrument.segment == "NSE_EQ", Instrument.instrument_type == "EQ",
            Instrument.active_in_latest_master.is_(True),
        )).all()
        keys = [item.instrument_key for item in instruments]
        candles = db.scalars(select(MarketCandleRaw).where(
            MarketCandleRaw.company_isin.in_(isins), MarketCandleRaw.instrument_key.in_(keys),
            MarketCandleRaw.timeframe == "1D", MarketCandleRaw.candle_date <= latest_session, _research_candle_admitted(),
        ).order_by(MarketCandleRaw.company_isin, MarketCandleRaw.candle_date,
                   MarketCandleRaw.candle_timestamp)).all() if keys and latest_session else []
        by_isin = defaultdict(list)
        for candle in candles:
            by_isin[candle.company_isin].append(candle)
        actions = db.scalars(select(CorporateAction).where(
            CorporateAction.company_isin.in_(isins), CorporateAction.ex_date.is_not(None),
        ).order_by(CorporateAction.company_isin, CorporateAction.ex_date, CorporateAction.id)).all()
        actions_by_isin = defaultdict(list)
        for action in actions:
            actions_by_isin[action.company_isin].append(action)

        for company in batch:
            isin = company["company_isin"]
            rows = _research_series_rows(by_isin.get(isin, []))
            missing = expected.difference(row.candle_date.isoformat() for row in rows)
            listed = listed_since(register, isin, company["symbol"])
            if listed and latest_session and listed <= latest_session.isoformat():
                missing = {s for s in missing if s >= listed}
            if missing or len(expected) != required_sessions:
                totals["companies_with_incomplete_history"] += 1
            supplemental_candles = [{
                "date": row.candle_date.isoformat(), "source": row.source, "payload_hash": row.payload_hash,
            } for row in rows if row.source != "upstox"]
            event_rows = [event for event in actions_by_isin.get(isin, [])
                          if rows and event.ex_date <= rows[-1].candle_date]
            discontinuities = []
            for previous, current in zip(rows, rows[1:]):
                if previous.close and previous.close > 0:
                    change = current.close / previous.close - Decimal(1)
                    if abs(change) >= Decimal("0.35"):
                        discontinuities.append({
                            "date": current.candle_date.isoformat(),
                            "previous_close": str(previous.close), "close": str(current.close),
                            "change_percent": str((change * 100).quantize(Decimal("0.01"))),
                        })
            context = {
                "instrument_key": rows[0].instrument_key if rows else None,
                "price_basis": "nse_udiff_as_published" if rows and rows[0].source == "nse_udiff" else
                COMPATIBLE_SUPPLEMENT_BASIS if supplemental_candles else
                "provider_supplied_methodology_unspecified",
                "latest_candle_source": rows[-1].source if rows else None,
                "supplemental_candles": supplemental_candles,
                "corporate_action_coverage": "events_observed" if event_rows else "unknown_no_events_returned",
                "corporate_actions": [{
                    "date": row.ex_date.isoformat(), "type": row.event_type,
                    "source": row.source, "verification_state": row.verification_state,
                } for row in event_rows],
                "price_discontinuities": discontinuities,
                "latest_completed_session": latest_session.isoformat() if latest_session else None,
                "latest_candle_is_current": bool(rows and latest_session and rows[-1].candle_date == latest_session),
            }
            totals["companies_with_current_session_candle" if context["latest_candle_is_current"]
                   else "companies_with_stale_or_missing_session_candle"] += 1
            results = persist_daily_patterns(
                db, company_isin=isin, rows=rows, readiness_approved=False,
                block_reasons=[] if rows else ["no_historical_daily_candles"],
                as_of=rows[-1].candle_date if rows else None,
                autonomous_research=True, evidence_context=context,
            )
            active_patterns = [item for item in results if item["state"] in AUTONOMOUS_ACTIVE_STATES
                               and item["evidence"].get("geometry")]
            if active_patterns:
                candidate_isins.add(isin)
                if any((item["evidence"].get("autonomous_research") or {}).get("pattern_quality")
                       == "research_eligible" for item in active_patterns):
                    collection_isins.add(isin)
            if active_patterns or company_isins is not None:
                try:
                    from app.config import get_settings
                    from app.services.financial_normalization import normalize_company_financial_sources
                    from app.storage.object_store import LocalObjectStore
                    with db.begin_nested():
                        normalization = normalize_company_financial_sources(
                            db, LocalObjectStore(get_settings().data_objects_dir), isin,
                        ) if company_isins is None else {"issues": []}
                        evaluation = evaluate_company(db, company_isin=isin, accounting_basis=research_accounting_basis(db, isin),
                                         allow_inactive=company_isins is not None)
                    if evaluation["verdict"] == "needs_review":
                        needs_review.add(isin)
                    evaluated.add(isin)
                    if normalization.get("issues"):
                        normalization_issues[isin] = normalization["issues"]
                except EvaluationNotEligible as exc:
                    failed_evaluations[isin] = str(exc)
                except Exception as exc:
                    failed_evaluations[isin] = type(exc).__name__
            for result in results:
                totals[f"{result['pattern']}:{result['state']}"] += 1
                quality = result["evidence"].get("autonomous_research", {}).get("pattern_quality")
                if result["state"] in AUTONOMOUS_ACTIVE_STATES and result["evidence"].get("geometry"):
                    totals[f"{result['pattern']}:research_detections"] += 1
                    if quality == "review_required":
                        totals[f"{result['pattern']}:quality_review_detections"] += 1
            totals["companies_processed"] += 1
        db.commit()

    collection_jobs = {}
    collection_schedule_errors = {}
    if collection_isins and company_isins is None:
        from app.config import get_settings
        from app.services.daily_pipeline import _schedule_due_company_updates

        scheduled_at = datetime.now(timezone.utc)
        for isin in sorted(collection_isins):
            try:
                jobs = _schedule_due_company_updates(
                    db, isin, settings=get_settings(), now=scheduled_at, request_time=scheduled_at, evidence_date=latest_session,
                )
                if jobs:
                    collection_jobs[isin] = jobs
                db.commit()
            except Exception as exc:
                db.rollback()
                collection_schedule_errors[isin] = type(exc).__name__
        db.commit()

    summary = {
        "needs_review_companies": sorted(needs_review),
        "policy_version": AUTONOMOUS_RESEARCH_POLICY_VERSION,
        "engine_version": ENGINE_VERSION,
        "rulebooks": {name: {"version": load_rulebook(name)[0]["version"], "sha256": load_rulebook(name)[1]}
                      for name in ("VCP", "BULL_FLAG")},
        "source_report_date": report.get("source_report_date"),
        "latest_completed_session": latest_session.isoformat() if latest_session else None,
        "eligible_companies": len(companies), "companies_processed": totals["companies_processed"],
        "eligible_listed_rows": report.get("eligible_listed_rows", len(companies)),
        "unique_technical_candidates": len(candidate_isins),
        "unique_candidates_evaluated": len(evaluated),
        "unique_candidates_with_due_collection_jobs": sum(
            1 for jobs in collection_jobs.values() if any(item.get("status") == "queued" for item in jobs)
        ),
        "candidate_collection_jobs": collection_jobs,
        "collection_schedule_errors": collection_schedule_errors,
        "unique_candidates_review_blocked": len(failed_evaluations),
        "evaluation_errors": failed_evaluations,
        "financial_normalization_issues": normalization_issues,
        "counts": dict(sorted(totals.items())),
        "watchlist_status": "unavailable_stale_market_data"
        if totals["companies_with_stale_or_missing_session_candle"] else "requires_strong_fundamentals",
        "watchlist_blockers": (["latest_completed_session_not_available_in_some_company_series"]
                               if totals["companies_with_stale_or_missing_session_candle"] else []),
    }

    if company_isins is None and latest_session:
        from app.services.fundamental_evaluation import publish_watchlist
        snapshot = publish_watchlist(db, summary)
        if snapshot:
            summary["watchlist_status"] = snapshot["watchlist_status"]
            summary["watchlist_blockers"] = snapshot["blocked_by"]
        db.commit()
    return summary


def _variant(result):
    evidence = result.evidence if hasattr(result, "evidence") else result.get("evidence", {})
    geometry = evidence.get("geometry") or {}
    depths = [leg.get("depth") for leg in geometry.get("contractions", [])]
    if (geometry.get("shelf") or {}).get("depth") is not None:
        depths.append(geometry["shelf"]["depth"])
    return {
        "pattern": result.pattern if hasattr(result, "pattern") else result.get("pattern"),
        "variant": result.variant if hasattr(result, "variant") else result.get("variant"),
        "state": result.state if hasattr(result, "state") else result.get("state"),
        "identity_sha256": result.identity_sha256 if hasattr(result, "identity_sha256") else None,
        "input_series_sha256": result.input_series_sha256 if hasattr(result, "input_series_sha256")
        else result.get("input_series_sha256"),
        "pivot": geometry.get("pivot"),
        "support": geometry.get("support"),
        "contraction_depths": depths,
        "dry_up_ratio": (geometry.get("dry_up") or {}).get("ratio"),
        "as_of": (result.as_of.isoformat() if hasattr(result, "as_of")
                  else result.get("as_of").isoformat() if hasattr(result.get("as_of"), "isoformat")
                  else result.get("as_of")),
        "evidence": evidence,
    }


def _matches_adjusted_input(db, result):
    expected = (result.evidence or {}).get("input_bars")
    if not isinstance(expected, int) or expected < 1:
        return False
    rows = db.scalars(select(MarketCandleAdjusted).where(
        MarketCandleAdjusted.company_isin == result.company_isin,
        MarketCandleAdjusted.timeframe == result.timeframe,
        MarketCandleAdjusted.candle_date <= result.as_of,
    ).order_by(MarketCandleAdjusted.candle_date.desc(), MarketCandleAdjusted.candle_timestamp.desc())
      .limit(expected)).all()
    rows.reverse()
    return (len(rows) == expected and all(row.verification_state == "verified" for row in rows)
            and detection_input_series_matches(
                rows, expected_count=expected, expected_sha256=result.input_series_sha256,
            )[0])


def _blocked(code, message):
    return {"code": code, "message": message}


def _screen_pattern(db, *, company_isin, pattern, mode, ready, adjusted, current_adjusted,
                    raw, stored, actions, latest_session, latest_candle_date=None):
    spec, rulebook_hash = load_rulebook(pattern)
    expected_results = len(spec["variants"]) if pattern == "VCP" else 1
    blockers = []
    warnings = list(PREVIEW_BLOCKERS) if mode == "research_preview" else []
    if mode == "research_preview" and (actions is None or actions.state != "ready"):
        warnings.append("Corporate-action coverage is incomplete or under review.")
    if mode == "research_preview" and raw and latest_session and raw[-1].candle_date < latest_session:
        warnings.append("The latest completed NSE session is missing from this series.")

    if mode == "autonomous_research":
        current = [item for item in stored if item.evidence.get("autonomous_research", {}).get("policy_version")
                   == AUTONOMOUS_RESEARCH_POLICY_VERSION]
        latest_candle_date = latest_candle_date or (raw[-1].candle_date if raw else None)
        if latest_candle_date is None:
            return {"pattern": pattern, "screening_status": "DATA_BLOCKED", "variants": [],
                    "blocked_reasons": [_blocked("no_historical_data", "No provider-supplied daily prices are stored.")],
                    "verification_warnings": []}
        current = [item for item in current if item.as_of == latest_candle_date]
        if current:
            variants = [_variant(item) for item in current]
            detections = [item for item in variants if item["state"] in AUTONOMOUS_ACTIVE_STATES
                          and item["evidence"].get("geometry")]
            if any(item["evidence"].get("autonomous_research", {}).get("pattern_quality") == "review_required"
                   for item in detections):
                status = "REVIEW_REQUIRED_PATTERN"
            elif detections:
                status = "RESEARCH_PATTERN"
            elif len(current) >= expected_results and all(item["state"] in {"NO_PATTERN", "FAILED"}
                                                          for item in variants):
                status = "NO_VALID_PATTERN"
            elif any(item["state"] == "DATA_BLOCKED" for item in variants):
                status = "DATA_BLOCKED"
            else:
                status = "DATA_BLOCKED"
            return {"pattern": pattern, "screening_status": status, "variants": variants,
                    "blocked_reasons": [], "verification_warnings": []}
        return {"pattern": pattern, "screening_status": "NOT_SCREENED", "variants": [],
                "blocked_reasons": [_blocked("research_result_stale", "Stored detector output does not match the latest stored candle date.")],
                "verification_warnings": []}

    if mode == "verified":
        if not ready:
            if adjusted is None or adjusted.state != "ready":
                blockers.append(_blocked("adjusted_series_not_ready", "No verified analytical price series is ready."))
            if actions is None or actions.state != "ready":
                blockers.append(_blocked("corporate_action_coverage_not_ready", "Corporate-action coverage is not independently verified."))
            if not raw:
                blockers.append(_blocked("no_historical_data", "No historical daily prices are stored."))
            return {"pattern": pattern, "screening_status": "DATA_BLOCKED", "variants": [],
                    "blocked_reasons": blockers, "verification_warnings": []}
        if not current_adjusted:
            return {"pattern": pattern, "screening_status": "DATA_BLOCKED", "variants": [],
                    "blocked_reasons": [_blocked(
                        "latest_session_missing", "Verified analytical prices do not include the latest completed NSE session.",
                    )], "verification_warnings": []}
        current = [row for row in stored if _matches_adjusted_input(db, row)
                   and row.rulebook_sha256 == rulebook_hash and row.rulebook_version == spec["version"]]
        variants = [_variant(row) for row in current]
        detected = [item for item in variants if item["state"] in ACTIVE_VCP_STATES
                    and item["evidence"].get("geometry")]
        if detected:
            status = "VERIFIED_PATTERN"
        elif len(current) >= expected_results and all(item["state"] in {"NO_PATTERN", "FAILED"} for item in current):
            status = "NO_VALID_PATTERN"
        elif not stored:
            status = "NOT_SCREENED"
        else:
            status = "DATA_BLOCKED"
            blockers.append(_blocked(
                "detector_input_not_current", "No current verified detector result matches the approved price series and rulebook.",
            ))
        return {"pattern": pattern, "screening_status": status, "variants": variants,
                "blocked_reasons": blockers, "verification_warnings": []}

    if not raw:
        return {"pattern": pattern, "screening_status": "DATA_BLOCKED", "variants": [],
                "blocked_reasons": [_blocked("no_historical_data", "No historical daily prices are stored.")],
                "verification_warnings": warnings}
    _, invalid = _normalise_bars(raw)
    if invalid:
        return {"pattern": pattern, "screening_status": "DATA_BLOCKED", "variants": [],
                "blocked_reasons": [_blocked(reason, reason.replace("_", " ")) for reason in invalid],
                "verification_warnings": warnings}
    output = evaluate_daily_patterns(
        raw, readiness_approved=False, research_preview=True, patterns={pattern},
        block_reasons=warnings, as_of=raw[-1].candle_date,
    )
    variants = [_variant(item) for item in output]
    detected = [item for item in variants if item["state"] in ACTIVE_VCP_STATES
                and item["evidence"].get("geometry")]
    insufficient = any("insufficient_history" in reason for item in variants
                       for reason in item["evidence"].get("rejection_reasons", []))
    if detected:
        status = "PROVISIONAL_RESEARCH_PATTERN"
    elif insufficient:
        status = "DATA_BLOCKED"
        blockers.append(_blocked(
            "insufficient_detector_history", "The stored series is shorter than the approved detector requires.",
        ))
    else:
        status = "NO_VALID_PATTERN"
    return {"pattern": pattern, "screening_status": status, "variants": variants,
            "blocked_reasons": blockers, "verification_warnings": warnings}


def vcp_screening_snapshot(db, *, mode="verified", limit=50, offset=0, search="", category=None):
    if mode not in {"verified", "research_preview", "autonomous_research"}:
        raise ValueError("mode must be verified, research_preview, or autonomous_research")
    report, companies = _eligible_companies(db)
    isins = [item["company_isin"] for item in companies]
    instruments = db.scalars(select(Instrument).where(
        Instrument.company_isin.in_(isins), Instrument.exchange == "NSE",
        Instrument.segment == "NSE_EQ", Instrument.instrument_type == "EQ",
        Instrument.active_in_latest_master.is_(True),
    )).all() if isins else []
    keys_by_isin = defaultdict(list)
    for instrument in instruments:
        keys_by_isin[instrument.company_isin].append(instrument.instrument_key)
    keys = [key for values in keys_by_isin.values() for key in values]
    raw_by_isin = defaultdict(list)
    history_by_isin = defaultdict(list)
    history_counts, raw_counts = Counter(), Counter()
    history_latest_dates, raw_latest_dates = {}, {}
    if mode == "autonomous_research" and isins:
        for isin, count, latest_date in db.execute(select(
            MarketCandleRaw.company_isin, func.count(), func.max(MarketCandleRaw.candle_date),
        ).where(
            MarketCandleRaw.company_isin.in_(isins), MarketCandleRaw.timeframe == "1D",
        ).group_by(MarketCandleRaw.company_isin)).all():
            history_counts[isin] = count
            history_latest_dates[isin] = latest_date
        for isin, count, latest_date in db.execute(select(
            MarketCandleRaw.company_isin, func.count(func.distinct(MarketCandleRaw.candle_date)),
            func.max(MarketCandleRaw.candle_date),
        ).where(
            MarketCandleRaw.company_isin.in_(isins), MarketCandleRaw.instrument_key.in_(keys),
            MarketCandleRaw.timeframe == "1D", MarketCandleRaw.source == "upstox",
        ).group_by(MarketCandleRaw.company_isin)).all():
            raw_counts[isin] = count
            raw_latest_dates[isin] = latest_date
        # Check provenance only for supplemental rows, rather than across provider history.
        provider = aliased(MarketCandleRaw)
        for isin, count, latest_date in db.execute(select(
            MarketCandleRaw.company_isin, func.count(func.distinct(MarketCandleRaw.candle_date)),
            func.max(MarketCandleRaw.candle_date),
        ).where(
            MarketCandleRaw.company_isin.in_(isins), MarketCandleRaw.instrument_key.in_(keys),
            MarketCandleRaw.timeframe == "1D", MarketCandleRaw.source.in_(SUPPLEMENT_SOURCES),
            _research_candle_admitted(), ~select(provider.id).where(
                provider.instrument_key == MarketCandleRaw.instrument_key,
                provider.timeframe == MarketCandleRaw.timeframe,
                provider.candle_date == MarketCandleRaw.candle_date,
                provider.source == "upstox",
            ).exists(),
        ).group_by(MarketCandleRaw.company_isin)).all():
            raw_counts[isin] += count
            raw_latest_dates[isin] = max(raw_latest_dates.get(isin, latest_date), latest_date)
    elif keys:
        for row in db.scalars(select(MarketCandleRaw).where(
            MarketCandleRaw.company_isin.in_(isins), MarketCandleRaw.instrument_key.in_(keys),
            MarketCandleRaw.timeframe == "1D",
        ).order_by(MarketCandleRaw.company_isin, MarketCandleRaw.candle_date,
                   MarketCandleRaw.candle_timestamp)).all():
            history_by_isin[row.company_isin].append(row)
            if row.source == "upstox":
                raw_by_isin[row.company_isin].append(row)

    collection_state_counts = Counter()
    if isins:
        for status, count in db.execute(select(
            CollectionJob.status, func.count(func.distinct(CollectionJob.company_isin)),
        ).where(
            CollectionJob.company_isin.in_(isins), CollectionJob.source == "upstox",
            CollectionJob.operation == "collect_daily_candles",
            CollectionJob.status.in_(("queued", "running", "waiting_retry", "failed")),
        ).group_by(CollectionJob.status)).all():
            collection_state_counts[status] = count

    readiness = {}
    if isins:
        for row in db.scalars(select(CompanyDatasetReadiness).where(
            CompanyDatasetReadiness.company_isin.in_(isins),
            CompanyDatasetReadiness.dataset_family.in_(("market_candles_adjusted", "corporate_actions")),
        )).all():
            readiness[(row.company_isin, row.dataset_family)] = row

    adjusted_latest = {}
    if isins:
        adjusted_latest = dict(db.execute(select(
            MarketCandleAdjusted.company_isin, func.max(MarketCandleAdjusted.candle_date),
        ).where(
            MarketCandleAdjusted.company_isin.in_(isins),
            MarketCandleAdjusted.timeframe == "1D",
            MarketCandleAdjusted.verification_state == "verified",
        ).group_by(MarketCandleAdjusted.company_isin)).all())

    stored_by_isin = defaultdict(list)
    if isins:
        stored = db.scalars(select(TechnicalPatternResult).where(
            TechnicalPatternResult.company_isin.in_(isins),
            TechnicalPatternResult.pattern.in_(("VCP", "BULL_FLAG")),
            TechnicalPatternResult.timeframe == "1D",
        ).order_by(TechnicalPatternResult.as_of.desc(), TechnicalPatternResult.detected_at.desc(),
                   TechnicalPatternResult.identity_sha256.desc())).all()
        seen = set()
        for row in stored:
            if mode == "autonomous_research" and (
                row.evidence or {}
            ).get("autonomous_research", {}).get("policy_version") != AUTONOMOUS_RESEARCH_POLICY_VERSION:
                continue
            variant = None if mode == "autonomous_research" and row.pattern == "BULL_FLAG" else row.variant
            key = (row.company_isin, row.pattern, variant)
            if key not in seen:
                stored_by_isin[row.company_isin].append(row)
                seen.add(key)

    evaluations = {}
    if isins:
        for row in db.scalars(select(FundamentalEvaluation).where(
            FundamentalEvaluation.company_isin.in_(isins),
        ).order_by(FundamentalEvaluation.created_at.desc())).all():
            evaluations.setdefault(row.company_isin, row)

    calendar = latest_completed_session(db, exchange="NSE", segment="NSE_EQ")
    latest_session = date.fromisoformat(calendar["session_date"]) if calendar["session_date"] else None
    attempt_companies = set(stored_by_isin)
    page_rows = []
    pattern_counts = {pattern: Counter() for pattern in ("VCP", "BULL_FLAG")}
    reason_counts = Counter()
    history_company_count = ready_company_count = 0
    companies_screened = set()
    verification_warnings = []

    changes = session_returns(db, isins, latest_session)
    for company in companies:
        isin = company["company_isin"]
        raw = raw_by_isin.get(isin, [])
        history = history_by_isin.get(isin, [])
        history_count = history_counts.get(isin, len(history))
        raw_count = raw_counts.get(isin, len(raw))
        history_latest_date = history_latest_dates.get(isin) or (
            max((item.candle_date for item in history), default=None)
        )
        latest_raw_date = raw_latest_dates.get(isin) or (raw[-1].candle_date if raw else None)
        adjusted = readiness.get((isin, "market_candles_adjusted"))
        actions = readiness.get((isin, "corporate_actions"))
        ready = bool(adjusted and adjusted.state == "ready" and actions and actions.state == "ready")
        current_adjusted = bool(adjusted_latest.get(isin) and
                                (not latest_session or adjusted_latest[isin] >= latest_session))
        history_company_count += bool(history_count)
        ready_company_count += ready and current_adjusted
        as_of = latest_raw_date.isoformat() if latest_raw_date else None
        pattern_results = {}
        candidate_categories = []
        evaluation = evaluations.get(isin)
        fundamental_status = evaluation.status if evaluation else "not_evaluated"
        company_block_codes = set()
        for pattern in ("VCP", "BULL_FLAG"):
            current_stored = [item for item in stored_by_isin.get(isin, []) if item.pattern == pattern]
            result = _screen_pattern(
                db, company_isin=isin, pattern=pattern, mode=mode, ready=ready,
                adjusted=adjusted, current_adjusted=current_adjusted, raw=raw, stored=current_stored,
                actions=actions, latest_session=latest_session, latest_candle_date=latest_raw_date,
            )
            pattern_results[pattern] = result
            counts = pattern_counts[pattern]
            status = result["screening_status"]
            counts[status] += 1
            company_block_codes.update(item["code"] for item in result["blocked_reasons"])
            if status in {"VERIFIED_PATTERN", "PROVISIONAL_RESEARCH_PATTERN", "RESEARCH_PATTERN",
                          "REVIEW_REQUIRED_PATTERN", "NO_VALID_PATTERN"}:
                counts["companies_screened"] += 1
                companies_screened.add(isin)
            detections = [item for item in result["variants"]
                          if item["state"] in ACTIVE_VCP_STATES and item["evidence"].get("geometry")]
            counts["verified_detections" if status == "VERIFIED_PATTERN" else
                   "provisional_detections" if status == "PROVISIONAL_RESEARCH_PATTERN" else
                   "research_detections" if status in {"RESEARCH_PATTERN", "REVIEW_REQUIRED_PATTERN"}
                   else "other_detections"] += len(detections)
            if status == "VERIFIED_PATTERN":
                counts["verified_companies"] += 1
            elif status == "PROVISIONAL_RESEARCH_PATTERN":
                counts["provisional_companies"] += 1
            elif status in {"RESEARCH_PATTERN", "REVIEW_REQUIRED_PATTERN"}:
                counts["research_companies"] += 1
            verification_warnings.extend(result["verification_warnings"])
            if mode == "autonomous_research" and status == "REVIEW_REQUIRED_PATTERN":
                candidate_categories.append("technical_review")
            elif status in {"VERIFIED_PATTERN", "RESEARCH_PATTERN"}:
                prefix = "pole_flag" if pattern == "BULL_FLAG" else "vcp"
                qualification = "good" if fundamental_status == "strong_fundamentals" else (
                    "bad" if fundamental_status == "weak_fundamentals" else "review"
                )
                candidate_categories.append(f"{prefix}_{qualification}_fundamentals")
            elif status == "PROVISIONAL_RESEARCH_PATTERN":
                candidate_categories.append("provisional_patterns")
        evaluation = evaluations.get(isin)
        if any(result["screening_status"] in {"VERIFIED_PATTERN", "RESEARCH_PATTERN", "REVIEW_REQUIRED_PATTERN"}
               for result in pattern_results.values()) and fundamental_status not in {"strong_fundamentals", "weak_fundamentals"}:
            candidate_categories.append("fundamental_review")
        if all(result["screening_status"] == "NO_VALID_PATTERN" for result in pattern_results.values()):
            candidate_categories.append("no_valid_patterns")
        if any(result["screening_status"] == "DATA_BLOCKED" for result in pattern_results.values()):
            candidate_categories.append("data_blocked")
        reason_counts.update(company_block_codes)
        evaluation_result = evaluation.result_json if evaluation and isinstance(evaluation.result_json, dict) else {}
        research_policy = evaluation_result.get("research_policy", {})
        vcp_status = pattern_results["VCP"]["screening_status"]
        page_rows.append({
            "company_isin": isin, "company_name": company["company_name"], "symbol": company["symbol"],
            "market_cap_inr": company["market_cap_inr"], "market_cap_report_date": company["market_cap_report_date"],
            "daily_change_percent": changes.get(isin),
            "historical_candle_count": history_count, "screening_candle_count": raw_count,
            "latest_candle_date": history_latest_date.isoformat() if history_latest_date else None,
            "screening_status": vcp_status, "as_of": as_of,
            "variants": pattern_results["VCP"]["variants"], "patterns": pattern_results,
            "candidate_categories": candidate_categories,
            "blocked_reasons": [reason for result in pattern_results.values() for reason in result["blocked_reasons"]],
            "fundamental_assessment": fundamental_status,
            "fundamental_rejection_reasons": research_policy.get("rejection_reasons", []),
            "fundamental_review_reasons": research_policy.get("review_reasons", []),
            "qualification_status": {
                "strong_fundamentals": "Strong fundamentals Â· research only",
                "weak_fundamentals": "Weak fundamentals Â· disqualified",
                "needs_review": "Further fundamental review required",
                "not_evaluated": "Pending fundamental review" if candidate_categories else "Not evaluated",
            }.get(fundamental_status, "Further fundamental review required"),
            "production_qualification_enabled": False,
            "data_freshness": {
                "latest_completed_session": latest_session.isoformat() if latest_session else None,
                "latest_candle_is_current": bool(latest_raw_date and latest_session and latest_raw_date == latest_session),
            },
        })

    needle = search.strip().casefold()
    matching = [row for row in page_rows if not needle or needle in " ".join((
        row["company_name"], row["symbol"], row["company_isin"],
    )).casefold()]
    if category:
        if category == "fundamental_review":
            matching = [row for row in matching if "fundamental_review" in row["candidate_categories"]]
        else:
            matching = [row for row in matching if category in row["candidate_categories"]]
    eligible_isins = set(isins)
    fundamental_count = len(eligible_isins.intersection(evaluations))
    total = len(matching)
    category_counts = Counter(category for row in page_rows for category in row["candidate_categories"])
    vcp = pattern_counts["VCP"]
    flag = pattern_counts["BULL_FLAG"]
    return {
        "mode": mode, "source_report_date": report.get("source_report_date"),
        "eligible_company_count": len(companies), "total": total, "limit": limit, "offset": offset,
        "items": matching[offset:offset + limit],
        "summary": {
            "eligible_companies": len(companies), "companies_with_historical_data": history_company_count,
            "companies_collection_queued": collection_state_counts["queued"] + collection_state_counts["waiting_retry"],
            "companies_collection_running": collection_state_counts["running"],
            "companies_collection_failed": collection_state_counts["failed"],
            "technically_verified_companies": ready_company_count,
            "companies_screened": len(companies_screened),
            "companies_with_stored_detector_attempts": len(attempt_companies),
            "verified_vcp_detections": vcp["verified_detections"],
            "verified_pole_flag_detections": flag["verified_detections"],
            "provisional_vcp_detections": vcp["provisional_detections"],
            "provisional_pole_flag_detections": flag["provisional_detections"],
            "provisional_research_detections": vcp["provisional_detections"] + flag["provisional_detections"],
            "fundamentally_evaluated_companies": fundamental_count,
            "strong_fundamentals_companies": sum(row.status == "strong_fundamentals" for row in evaluations.values()),
            "weak_fundamentals_companies": sum(row.status == "weak_fundamentals" for row in evaluations.values()),
            "fundamental_review_companies": sum(row.status == "needs_review" for row in evaluations.values()),
            "fully_qualified_companies": 0,
            "research_vcp_detections": vcp["research_detections"],
            "research_pole_flag_detections": flag["research_detections"],
            "research_vcp_companies": vcp["research_companies"],
            "research_pole_flag_companies": flag["research_companies"],
            "technical_review_companies": sum("technical_review" in row["candidate_categories"] for row in page_rows),
            "research_strong_vcp_companies": sum("vcp_good_fundamentals" in row["candidate_categories"] for row in page_rows),
            "research_weak_vcp_companies": sum("vcp_bad_fundamentals" in row["candidate_categories"] for row in page_rows),
            "research_strong_pole_flag_companies": sum("pole_flag_good_fundamentals" in row["candidate_categories"] for row in page_rows),
            "research_weak_pole_flag_companies": sum("pole_flag_bad_fundamentals" in row["candidate_categories"] for row in page_rows),
            "stale_price_companies": sum(not row["data_freshness"]["latest_candle_is_current"] for row in page_rows),
            "vcp_companies_screened": vcp["companies_screened"],
            "pole_flag_companies_screened": flag["companies_screened"],
            "verified_vcp_companies": vcp["verified_companies"],
            "verified_pole_flag_companies": flag["verified_companies"],
            "provisional_vcp_companies": vcp["provisional_companies"],
            "provisional_pole_flag_companies": flag["provisional_companies"],
            "no_valid_vcp_companies": vcp["NO_VALID_PATTERN"],
            "no_valid_pole_flag_companies": flag["NO_VALID_PATTERN"],
            "data_blocked_vcp_companies": vcp["DATA_BLOCKED"],
            "data_blocked_pole_flag_companies": flag["DATA_BLOCKED"],
            "not_screened_vcp_companies": vcp["NOT_SCREENED"],
            "not_screened_pole_flag_companies": flag["NOT_SCREENED"],
            "data_blocked_companies": sum(
                pattern_results["VCP"]["screening_status"] == "DATA_BLOCKED"
                and pattern_results["BULL_FLAG"]["screening_status"] == "DATA_BLOCKED"
                for row in page_rows for pattern_results in [row["patterns"]]
            ),
            "no_valid_pattern_companies": sum(
                row["patterns"]["VCP"]["screening_status"] == "NO_VALID_PATTERN"
                and row["patterns"]["BULL_FLAG"]["screening_status"] == "NO_VALID_PATTERN"
                for row in page_rows
            ),
            "provisional_pattern_companies": len({row["company_isin"] for row in page_rows
                if "PROVISIONAL_RESEARCH_PATTERN" in {p["screening_status"] for p in row["patterns"].values()}}),
            "research_pattern_companies": len({row["company_isin"] for row in page_rows
                if {"RESEARCH_PATTERN", "REVIEW_REQUIRED_PATTERN"} &
                {p["screening_status"] for p in row["patterns"].values()}}),
            "verified_pattern_companies": len({row["company_isin"] for row in page_rows
                if "VERIFIED_PATTERN" in {p["screening_status"] for p in row["patterns"].values()}}),
            "not_screened_companies": sum(
                row["patterns"]["VCP"]["screening_status"] == "NOT_SCREENED"
                and row["patterns"]["BULL_FLAG"]["screening_status"] == "NOT_SCREENED"
                for row in page_rows
            ),
            "pattern_summary": {
                pattern: {
                    "companies_screened": counts["companies_screened"],
                    "verified_companies": counts["verified_companies"],
                    "verified_detections": counts["verified_detections"],
                    "provisional_companies": counts["provisional_companies"],
                    "provisional_detections": counts["provisional_detections"],
                    "no_valid_pattern_companies": counts["NO_VALID_PATTERN"],
                    "data_blocked_companies": counts["DATA_BLOCKED"],
                    "not_screened_companies": counts["NOT_SCREENED"],
                } for pattern, counts in pattern_counts.items()
            },
            "candidate_category_counts": dict(category_counts),
            "blocked_reason_counts": dict(reason_counts),
        },
        "verification_warnings": sorted(set(verification_warnings)),
    }


def vcp_preview_chart(db, *, company_isin, expected_input_hash, variant, pattern="VCP"):
    company_isin = company_isin.strip().upper()
    if pattern not in {"VCP", "BULL_FLAG"}:
        return {"company_isin": company_isin, "matched": False, "reason": "unsupported_pattern"}
    company = db.scalar(select(Instrument).where(
        Instrument.company_isin == company_isin, Instrument.exchange == "NSE",
        Instrument.segment == "NSE_EQ", Instrument.instrument_type == "EQ",
        Instrument.active_in_latest_master.is_(True),
    ))
    base = {"company_isin": company_isin, "matched": False, "price_basis": "unverified_provider_history",
            "verification_state": "research_preview_only", "candles": []}
    if company is None:
        return {**base, "reason": "eligible_nse_instrument_not_found"}
    rows = db.scalars(select(MarketCandleRaw).where(
        MarketCandleRaw.company_isin == company_isin, MarketCandleRaw.instrument_key == company.instrument_key,
        MarketCandleRaw.timeframe == "1D", MarketCandleRaw.source == "upstox",
    ).order_by(MarketCandleRaw.candle_date, MarketCandleRaw.candle_timestamp)).all()
    bars, invalid = _normalise_bars(rows)
    if not bars or invalid:
        return {**base, "reason": "raw_series_missing_or_invalid", "blockers": invalid}
    outputs = evaluate_daily_patterns(
        rows, readiness_approved=False, research_preview=True, patterns={pattern},
        block_reasons=PREVIEW_BLOCKERS, as_of=bars[-1]["date"],
    )
    result = next((item for item in outputs if item["variant"] == variant), None)
    if result is None or result["input_series_sha256"] != expected_input_hash:
        return {**base, "reason": "preview_series_changed_or_variant_missing"}
    return {
        **base, "matched": True, "as_of": result["as_of"], "variant": variant,
        "input_series_sha256": result["input_series_sha256"], "state": result["state"],
        "evidence": result["evidence"],
        "rulebook_version": result["rulebook_version"],
        "candles": [{key: (value.isoformat() if hasattr(value, "isoformat") else value)
                     for key, value in bar.items() if key in {"date", "open", "high", "low", "close", "volume"}}
                    for bar in bars],
    }
