from collections import defaultdict
from datetime import date, datetime, time, timezone
from decimal import Decimal
from math import sqrt
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    CompanyDatasetReadiness, ExchangeTradingCalendar, Instrument, MarketCandleRaw,
    OutcomeObservation, OutcomeResearchRun, TechnicalPatternResult,
)
from app.services.approvals import ACTIVE_STATES
from app.services.canonical import canonical_json_bytes, digest_bytes
from app.services.exchange_calendar import INDIA


OUTCOME_POLICY_VERSION = "daily_outcome_observation_v1"
HORIZONS = (1, 2, 3)
TARGETS_PCT = (Decimal("8"), Decimal("10"))
SUPPORTED_PATTERNS = {"VCP", "BULL_FLAG"}
REGULAR_SESSION_OPEN = time(9, 15)
REGULAR_SESSION_CLOSE = time(15, 30)


class OutcomeNotFound(LookupError):
    pass


class OutcomeInvalid(ValueError):
    pass


def create_outcome_observation(
    db: Session, *, detection_identity: str,
    round_trip_cost_bps: Decimal, round_trip_slippage_bps: Decimal,
):
    if (not round_trip_cost_bps.is_finite() or round_trip_cost_bps < 0
            or not round_trip_slippage_bps.is_finite() or round_trip_slippage_bps < 0):
        raise OutcomeInvalid("Round-trip cost and slippage must be finite non-negative basis points")
    detection = db.scalar(select(TechnicalPatternResult).where(
        TechnicalPatternResult.identity_sha256 == detection_identity,
    ))
    if detection is None:
        raise OutcomeNotFound("Technical detection not found")
    costs = {"round_trip_cost_bps": _decimal_text(round_trip_cost_bps),
             "round_trip_slippage_bps": _decimal_text(round_trip_slippage_bps)}
    policy = {
        "version": OUTCOME_POLICY_VERSION, "entry": "next_exchange_session_open",
        "horizons": list(HORIZONS), "targets_pct": [str(value) for value in TARGETS_PCT],
        "costs": costs, "daily_path_ordering": "target_before_stop_not_evaluated",
    }
    policy_hash = digest_bytes(canonical_json_bytes(policy))
    reasons = []
    if detection.pattern not in SUPPORTED_PATTERNS or detection.timeframe != "1D":
        reasons.append("unsupported_pattern_or_timeframe")
    if detection.state not in ACTIVE_STATES:
        reasons.append("detection_state_not_eligible_for_outcome_research")

    readiness = _latest_readiness(db, detection.company_isin)
    raw = readiness.get("market_candles_raw")
    actions = readiness.get("corporate_actions")
    if raw is None or raw.state != "ready":
        reasons.append("raw_tradable_candle_readiness_not_ready")
    else:
        coverage = raw.observed_coverage or {}
        if coverage.get("price_basis_status") != "raw_tradable_verified":
            reasons.append("raw_price_basis_not_verified_as_tradable")
        if coverage.get("freshness_status") != "within_limit":
            reasons.append("raw_candle_freshness_not_verified")
        if coverage.get("series_selection_status") != "single_series":
            reasons.append("raw_candle_series_selection_not_verified")
        if coverage.get("exchange_calendar_status") != "verified":
            reasons.append("raw_candle_exchange_calendar_not_verified")
    if actions is None or actions.state != "ready":
        reasons.append("corporate_action_readiness_not_ready")
    elif ((actions.observed_coverage or {}).get("independent_verification_status") != "verified"
          or (actions.observed_coverage or {}).get("unresolved_material_event_count", 1) != 0):
        reasons.append("independent_corporate_action_coverage_not_verified")

    raw_rows = db.scalars(select(MarketCandleRaw).where(
        MarketCandleRaw.company_isin == detection.company_isin,
        MarketCandleRaw.timeframe == "1D",
    ).order_by(MarketCandleRaw.candle_date, MarketCandleRaw.id)).all()
    instrument_keys = sorted({row.instrument_key for row in raw_rows})
    sources = sorted({row.source for row in raw_rows})
    instrument = None
    if len(instrument_keys) != 1 or len(sources) != 1:
        reasons.append("raw_series_selection_ambiguous_or_unavailable")
    else:
        instrument = db.get(Instrument, instrument_keys[0])
        if instrument is None:
            reasons.append("raw_series_instrument_mapping_missing")
    input_candles = []
    session_calendar = []
    calendar_evidence = []
    special_session_dates = set()
    pattern_rows = []
    anchor_date = detection.as_of
    episode_key = digest_bytes(canonical_json_bytes({
        "company_isin": detection.company_isin, "decision_date": anchor_date.isoformat(),
        "timeframe": detection.timeframe,
    }))
    if instrument is not None:
        session_calendar, calendar_evidence, special_session_dates, calendar_reason = _exchange_sessions(db, instrument)
        if calendar_reason:
            reasons.append(calendar_reason)
        if detection.as_of not in session_calendar:
            reasons.append("decision_date_not_in_verified_exchange_calendar")
        else:
            anchor_date, pattern_rows = _episode_anchor(db, detection, session_calendar)
            episode_key = digest_bytes(canonical_json_bytes({
                "company_isin": detection.company_isin, "decision_date": anchor_date.isoformat(),
                "timeframe": detection.timeframe,
            }))
            index = session_calendar.index(anchor_date)
            required_sessions = session_calendar[index + 1:index + 1 + max(HORIZONS)]
            if len(required_sessions) != max(HORIZONS):
                reasons.append("exchange_calendar_lacks_three_future_sessions")
            covered_dates = [(date.fromisoformat(item["coverage_start"]),
                              date.fromisoformat(item["coverage_end"])) for item in calendar_evidence]
            if any(not any(start <= day <= end for start, end in covered_dates)
                   for day in [anchor_date, *required_sessions]):
                reasons.append("exchange_calendar_coverage_incomplete_for_outcome_window")
            special = [day for day in required_sessions if day.isoformat() in special_session_dates]
            if special:
                reasons.append("special_session_timing_not_verified")
            anchor_close = _session_time(anchor_date, REGULAR_SESSION_CLOSE)
            if any(_as_utc(row.detected_at).astimezone(INDIA) < anchor_close for row in pattern_rows):
                reasons.append("detection_was_not_recorded_after_session_close")
            if any(_as_utc(row.detected_at).astimezone(INDIA) >= _session_time(required_sessions[0], REGULAR_SESSION_OPEN)
                   for row in pattern_rows) if required_sessions else True:
                reasons.append("detection_was_not_available_before_entry_session")
            by_date = defaultdict(list)
            for row in raw_rows:
                if row.instrument_key == instrument.instrument_key and row.source == sources[0]:
                    by_date[row.candle_date].append(row)
            prior = by_date.get(anchor_date, [])
            if len(prior) != 1:
                reasons.append("decision_session_raw_candle_missing_or_duplicated")
            expected_dates = required_sessions
            for session_day in expected_dates:
                matches = by_date.get(session_day, [])
                if len(matches) != 1:
                    reasons.append("future_raw_candle_missing_or_duplicated")
                    continue
                candle = matches[0]
                if _as_utc(candle.fetched_at).astimezone(INDIA) < _session_time(session_day, REGULAR_SESSION_CLOSE):
                    reasons.append("daily_candle_not_observed_after_session_close")
                input_candles.append(candle)
            if prior and len(prior) == 1:
                input_candles.insert(0, prior[0])

    pattern_ids = sorted(row.identity_sha256 for row in pattern_rows)
    anchor_detection_identity = pattern_ids[0] if pattern_ids else detection.identity_sha256
    pattern_tags = sorted({f"{row.pattern}:{row.variant or 'default'}" for row in pattern_rows})
    candle_snapshot = [{
        "id": row.id, "date": row.candle_date.isoformat(), "open": str(row.open),
        "high": str(row.high), "low": str(row.low), "close": str(row.close),
        "volume": str(row.volume), "source": row.source, "instrument_key": row.instrument_key,
        "payload_hash": row.payload_hash, "raw_response_hash": row.raw_response_hash,
        "fetched_at": _as_utc(row.fetched_at).isoformat(),
    } for row in input_candles]
    readiness_snapshot = {
        family: {"state": row.state, "policy_version": row.requirement_policy_version,
                 "coverage": row.observed_coverage}
        for family, row in readiness.items()
    }
    input_snapshot = {
        "episode_key": episode_key, "anchor_detection_ids": pattern_ids,
        "anchor_rulebooks": sorted({(row.rulebook_version, row.rulebook_sha256) for row in pattern_rows}),
        "readiness": readiness_snapshot, "instrument": instrument.instrument_key if instrument else None,
        "exchange": instrument.exchange if instrument else None, "source": sources,
        "calendar": calendar_evidence, "candles": candle_snapshot,
    }
    input_hash = digest_bytes(canonical_json_bytes(input_snapshot))
    observation_key = digest_bytes(canonical_json_bytes({
        "episode_key": episode_key, "policy_sha256": policy_hash,
        "input_snapshot_sha256": input_hash,
    }))
    existing = db.scalar(select(OutcomeObservation).where(
        OutcomeObservation.observation_key == observation_key,
    ))
    if existing:
        return outcome_payload(existing)

    result = _blocked_result(reasons, policy_hash, input_hash)
    status = "blocked"
    entry_date = None
    if not reasons and len(input_candles) == max(HORIZONS) + 1:
        entry_date = input_candles[1].candle_date
        result = _calculate_outcomes(
            input_candles, policy=policy,
            round_trip_cost_bps=round_trip_cost_bps,
            round_trip_slippage_bps=round_trip_slippage_bps,
            policy_hash=policy_hash, input_hash=input_hash,
        )
        status = "completed"
    elif not reasons:
        result = _blocked_result(["required_raw_outcome_candles_unavailable"], policy_hash, input_hash)

    row = OutcomeObservation(
        id=str(uuid4()), observation_key=observation_key, episode_key=episode_key,
        company_isin=detection.company_isin, anchor_detection_identity=anchor_detection_identity,
        decision_date=anchor_date, entry_date=entry_date,
        status=status, policy_version=OUTCOME_POLICY_VERSION, policy_sha256=policy_hash,
        round_trip_cost_bps=round_trip_cost_bps, round_trip_slippage_bps=round_trip_slippage_bps,
        input_snapshot_sha256=input_hash, input_candle_ids=[item["id"] for item in candle_snapshot],
        detection_identities=pattern_ids, pattern_tags=pattern_tags,
        result_json=result, computed_at=datetime.now(timezone.utc),
    )
    db.add(row)
    db.flush()
    return outcome_payload(row)


def list_outcome_observations(db: Session, *, limit: int = 100):
    rows = db.scalars(select(OutcomeObservation).order_by(
        OutcomeObservation.computed_at.desc(), OutcomeObservation.id.desc(),
    ).limit(limit)).all()
    return {"total": len(rows), "items": [outcome_payload(row) for row in rows]}


def outcome_cohort_summary(
    db: Session, *, round_trip_cost_bps: Decimal, round_trip_slippage_bps: Decimal,
):
    if (not round_trip_cost_bps.is_finite() or round_trip_cost_bps < 0
            or not round_trip_slippage_bps.is_finite() or round_trip_slippage_bps < 0):
        raise OutcomeInvalid("Round-trip cost and slippage must be finite non-negative basis points")
    policy_hash = _policy_hash(round_trip_cost_bps, round_trip_slippage_bps)
    rows = db.scalars(select(OutcomeObservation).where(
        OutcomeObservation.policy_sha256 == policy_hash,
    ).order_by(OutcomeObservation.computed_at.desc(), OutcomeObservation.id.desc())).all()
    latest_by_episode = {}
    for row in rows:
        latest_by_episode.setdefault(row.episode_key, row)
    complete = [row for row in latest_by_episode.values() if row.status == "completed"]
    complete.sort(key=lambda row: (row.decision_date, row.episode_key))
    return _cohort_metrics(
        complete, policy_hash=policy_hash,
        round_trip_cost_bps=round_trip_cost_bps,
        round_trip_slippage_bps=round_trip_slippage_bps,
    )


def create_outcome_research_run(
    db: Session, *, round_trip_cost_bps: Decimal, round_trip_slippage_bps: Decimal,
    development_end: date, calibration_end: date, test_end: date,
):
    if (not round_trip_cost_bps.is_finite() or round_trip_cost_bps < 0
            or not round_trip_slippage_bps.is_finite() or round_trip_slippage_bps < 0):
        raise OutcomeInvalid("Round-trip cost and slippage must be finite non-negative basis points")
    if not development_end < calibration_end < test_end or test_end > date.today():
        raise OutcomeInvalid("Research cutoffs must be strictly chronological and no later than today")
    policy_hash = _policy_hash(round_trip_cost_bps, round_trip_slippage_bps)
    rows = db.scalars(select(OutcomeObservation).where(
        OutcomeObservation.policy_sha256 == policy_hash,
    ).order_by(OutcomeObservation.computed_at.desc(), OutcomeObservation.id.desc())).all()
    latest_by_episode = {}
    for row in rows:
        latest_by_episode.setdefault(row.episode_key, row)
    complete = sorted((row for row in latest_by_episode.values()
                       if row.status == "completed" and row.decision_date <= test_end),
                      key=lambda row: (row.decision_date, row.episode_key))
    partitions = {
        "development": [row for row in complete if row.decision_date <= development_end],
        "calibration": [row for row in complete if development_end < row.decision_date <= calibration_end],
        "test": [row for row in complete if calibration_end < row.decision_date <= test_end],
    }
    partition_keys = {name: [row.observation_key for row in group] for name, group in partitions.items()}
    input_keys = sorted(key for values in partition_keys.values() for key in values)
    snapshot = {
        "policy_sha256": policy_hash,
        "cutoffs": {"development_end": development_end.isoformat(),
                    "calibration_end": calibration_end.isoformat(), "test_end": test_end.isoformat()},
        "input_observation_keys": input_keys,
    }
    run_key = digest_bytes(canonical_json_bytes(snapshot))
    existing = db.scalar(select(OutcomeResearchRun).where(OutcomeResearchRun.run_key == run_key))
    if existing:
        return outcome_run_payload(existing)
    result = {
        "policy_version": OUTCOME_POLICY_VERSION, "policy_sha256": policy_hash,
        "round_trip_cost_bps": _decimal_text(round_trip_cost_bps),
        "round_trip_slippage_bps": _decimal_text(round_trip_slippage_bps),
        "cutoffs": snapshot["cutoffs"],
        "partitions": {
            name: {"unique_episode_count": len(group), "horizons": _cohort_horizons(group)}
            for name, group in partitions.items()
        },
        "evaluation_type": "chronological_descriptive_holdout_no_model",
        "walk_forward_status": "single_holdout_only_not_walk_forward",
        "baseline_comparison_status": "not_configured",
        "survivorship_bias_status": "not_mitigated_point_in_time_listing_history_unavailable",
        "probability_estimates_enabled": False,
        "production_qualification_enabled": False,
    }
    row = OutcomeResearchRun(
        id=str(uuid4()), run_key=run_key, policy_sha256=policy_hash,
        development_end=development_end, calibration_end=calibration_end, test_end=test_end,
        status="completed" if complete else "insufficient_data",
        input_observation_keys=input_keys, partition_observation_keys=partition_keys,
        result_json=result, created_at=datetime.now(timezone.utc),
    )
    db.add(row)
    db.flush()
    return outcome_run_payload(row)


def list_outcome_research_runs(db: Session, *, limit: int = 50):
    rows = db.scalars(select(OutcomeResearchRun).order_by(
        OutcomeResearchRun.created_at.desc(), OutcomeResearchRun.id.desc(),
    ).limit(limit)).all()
    return {"total": len(rows), "items": [outcome_run_payload(row) for row in rows]}


def outcome_run_payload(row: OutcomeResearchRun):
    return {
        "run_id": row.id, "run_key": row.run_key, "policy_sha256": row.policy_sha256,
        "development_end": row.development_end.isoformat(),
        "calibration_end": row.calibration_end.isoformat(), "test_end": row.test_end.isoformat(),
        "status": row.status, "input_observation_keys": row.input_observation_keys,
        "partition_observation_keys": row.partition_observation_keys,
        "result": row.result_json, "created_at": row.created_at.isoformat(),
    }


def _cohort_metrics(complete, *, policy_hash, round_trip_cost_bps, round_trip_slippage_bps):
    summary = _cohort_horizons(complete)
    return {
        "policy_version": OUTCOME_POLICY_VERSION, "policy_sha256": policy_hash,
        "round_trip_cost_bps": _decimal_text(round_trip_cost_bps),
        "round_trip_slippage_bps": _decimal_text(round_trip_slippage_bps),
        "unique_episode_count": len(complete), "horizons": summary,
        "evidence_label": "descriptive_observed_frequency_not_prediction",
        "out_of_sample_status": "not_configured",
        "survivorship_bias_status": "not_mitigated_point_in_time_listing_history_unavailable",
        "probability_estimates_enabled": False,
        "production_qualification_enabled": False,
    }


def _cohort_horizons(complete):
    summary = {}
    for horizon in HORIZONS:
        values = [Decimal(row.result_json["horizons"][str(horizon)]["net_close_return_pct"]) for row in complete]
        targets = {}
        for target in TARGETS_PCT:
            touched = sum(bool(row.result_json["horizons"][str(horizon)]["target_touches"][str(target)]["touched"])
                          for row in complete)
            targets[str(target)] = {
                "touch_count": touched, "sample_count": len(complete),
                "empirical_frequency_pct": round(100 * touched / len(complete), 4) if complete else None,
                "wilson_95_interval_pct": _wilson(touched, len(complete)),
            }
        ordered = sorted(values)
        summary[str(horizon)] = {
            "sample_count": len(values),
            "mean_net_close_return_pct": str(sum(values) / len(values)) if values else None,
            "median_net_close_return_pct": str(_median(ordered)) if values else None,
            "minimum_net_close_return_pct": str(ordered[0]) if values else None,
            "maximum_net_close_return_pct": str(ordered[-1]) if values else None,
            "target_touches": targets,
        }
    return summary


def outcome_payload(row: OutcomeObservation):
    return {
        "observation_id": row.id, "episode_key": row.episode_key,
        "company_isin": row.company_isin, "decision_date": row.decision_date.isoformat(),
        "anchor_detection_identity": row.anchor_detection_identity,
        "entry_date": row.entry_date.isoformat() if row.entry_date else None,
        "status": row.status, "policy_version": row.policy_version,
        "policy_sha256": row.policy_sha256, "input_snapshot_sha256": row.input_snapshot_sha256,
        "input_candle_ids": row.input_candle_ids, "detection_identities": row.detection_identities,
        "pattern_tags": row.pattern_tags, "result": row.result_json,
        "computed_at": row.computed_at.isoformat(),
    }


def _latest_readiness(db, company_isin):
    rows = db.scalars(select(CompanyDatasetReadiness).where(
        CompanyDatasetReadiness.company_isin == company_isin,
        CompanyDatasetReadiness.dataset_family.in_(("market_candles_raw", "corporate_actions")),
    ).order_by(CompanyDatasetReadiness.dataset_family, CompanyDatasetReadiness.calculated_at.desc())).all()
    result = {}
    for row in rows:
        result.setdefault(row.dataset_family, row)
    return result


def _exchange_sessions(db, instrument):
    rows = db.scalars(select(ExchangeTradingCalendar).where(
        ExchangeTradingCalendar.exchange == instrument.exchange,
        ExchangeTradingCalendar.segment == instrument.segment,
        ExchangeTradingCalendar.calendar_type == "trading",
    ).order_by(ExchangeTradingCalendar.calendar_year, ExchangeTradingCalendar.revision.desc(),
               ExchangeTradingCalendar.imported_at.desc())).all()
    latest = {}
    for row in rows:
        latest.setdefault(row.calendar_year, row)
    if not latest:
        return [], [], set(), "verified_exchange_calendar_unavailable"
    sessions = sorted({date.fromisoformat(item) if isinstance(item, str) else item
                       for row in latest.values() for item in row.session_dates})
    if not sessions:
        return [], [], set(), "verified_exchange_calendar_has_no_sessions"
    evidence = [{"calendar_year": row.calendar_year, "revision": row.revision,
                 "schedule_sha256": row.schedule_sha256,
                 "coverage_start": row.coverage_start.isoformat(),
                 "coverage_end": row.coverage_end.isoformat()} for row in latest.values()]
    special_dates = {day for row in latest.values() for day in (row.special_sessions or {})}
    return sessions, evidence, special_dates, None


def _episode_anchor(db, detection, sessions):
    session_index = {day: index for index, day in enumerate(sessions)}
    selected_index = session_index[detection.as_of]
    candidates = db.scalars(select(TechnicalPatternResult).where(
        TechnicalPatternResult.company_isin == detection.company_isin,
        TechnicalPatternResult.timeframe == "1D",
        TechnicalPatternResult.pattern.in_(SUPPORTED_PATTERNS),
        TechnicalPatternResult.state.in_(ACTIVE_STATES),
        TechnicalPatternResult.as_of <= detection.as_of,
    ).order_by(TechnicalPatternResult.as_of, TechnicalPatternResult.detected_at,
               TechnicalPatternResult.identity_sha256)).all()
    signal_dates = sorted({row.as_of for row in candidates if row.as_of in session_index
                           and 0 <= selected_index - session_index[row.as_of] <= max(HORIZONS)})
    anchor = signal_dates[0] if signal_dates else detection.as_of
    rows = [row for row in candidates if row.as_of == anchor]
    if not any(row.identity_sha256 == detection.identity_sha256 for row in candidates):
        rows.append(detection)
    return anchor, rows


def _calculate_outcomes(candles, *, policy, round_trip_cost_bps, round_trip_slippage_bps,
                        policy_hash, input_hash):
    prior, future = candles[0], candles[1:]
    entry = Decimal(future[0].open)
    for candle in candles:
        prices = [Decimal(candle.open), Decimal(candle.high), Decimal(candle.low), Decimal(candle.close)]
        if (any(not value.is_finite() or value <= 0 for value in prices)
                or prices[1] < max(prices[0], prices[2], prices[3])
                or prices[2] > min(prices[0], prices[1], prices[3])
                or not Decimal(candle.volume).is_finite() or Decimal(candle.volume) < 0):
            return _blocked_result(["raw_candle_validation_failed"], policy_hash, input_hash)
    if entry <= 0 or Decimal(prior.close) <= 0:
        return _blocked_result(["entry_or_prior_close_not_positive"], policy_hash, input_hash)
    total_round_trip_cost_pct = (round_trip_cost_bps + round_trip_slippage_bps) / Decimal("100")
    horizons = {}
    for horizon in HORIZONS:
        path = future[:horizon]
        closes = Decimal(path[-1].close)
        highs = [Decimal(row.high) for row in path]
        lows = [Decimal(row.low) for row in path]
        touched = {}
        for target in TARGETS_PCT:
            level = entry * (Decimal(1) + target / Decimal(100))
            first = next((row for row in path if Decimal(row.high) >= level), None)
            touched[str(target)] = {
                "touched": first is not None,
                "first_touch_date": first.candle_date.isoformat() if first else None,
                "gap_through": bool(first and Decimal(first.open) >= level),
            }
        gross = (closes / entry - Decimal(1)) * Decimal(100)
        horizons[str(horizon)] = {
            "close_return_pct": str(gross),
            "net_close_return_pct": str(gross - total_round_trip_cost_pct),
            "maximum_favorable_excursion_pct": str((max(highs) / entry - Decimal(1)) * Decimal(100)),
            "maximum_adverse_excursion_pct": str((min(lows) / entry - Decimal(1)) * Decimal(100)),
            "target_touches": touched,
        }
    return {
        "status": "completed", "policy": policy, "policy_sha256": policy_hash,
        "input_snapshot_sha256": input_hash,
        "entry": {"date": future[0].candle_date.isoformat(), "price": str(entry),
                  "basis": "verified_raw_tradable_daily_open",
                  "gap_from_prior_close_pct": str((entry / Decimal(prior.close) - Decimal(1)) * Decimal(100)),
                  "entry_day_volume": str(future[0].volume),
                  "liquidity_evaluation_status": "volume_shown_not_screened"},
        "horizons": horizons,
        "target_before_stop": "not_evaluated_daily_bars_intraday_order_unknown",
        "out_of_sample_status": "not_established",
        "survivorship_bias_status": "not_mitigated_point_in_time_listing_history_unavailable",
        "market_regime_status": "not_implemented",
        "probability_estimates_enabled": False,
        "production_qualification_enabled": False,
    }


def _blocked_result(reasons, policy_hash, input_hash):
    return {
        "status": "blocked", "blockers": sorted(set(reasons)),
        "policy_sha256": policy_hash, "input_snapshot_sha256": input_hash,
        "target_before_stop": "not_evaluated_daily_bars_intraday_order_unknown",
        "probability_estimates_enabled": False, "production_qualification_enabled": False,
    }


def _policy_hash(cost, slippage):
    return digest_bytes(canonical_json_bytes({
        "version": OUTCOME_POLICY_VERSION, "entry": "next_exchange_session_open",
        "horizons": list(HORIZONS), "targets_pct": [str(value) for value in TARGETS_PCT],
        "costs": {"round_trip_cost_bps": _decimal_text(cost), "round_trip_slippage_bps": _decimal_text(slippage)},
        "daily_path_ordering": "target_before_stop_not_evaluated",
    }))


def _session_time(day, session_time):
    return datetime.combine(day, session_time, tzinfo=INDIA)


def _as_utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _decimal_text(value):
    value = Decimal(value)
    return "0" if value == 0 else format(value.normalize(), "f")


def _median(ordered):
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / Decimal(2)


def _wilson(successes, total):
    if not total:
        return None
    z = 1.959963984540054
    p = successes / total
    denominator = 1 + z * z / total
    center = (p + z * z / (2 * total)) / denominator
    margin = z * sqrt((p * (1 - p) + z * z / (4 * total)) / total) / denominator
    return [round(100 * max(0.0, center - margin), 4), round(100 * min(1.0, center + margin), 4)]
