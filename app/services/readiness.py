import hashlib
import json
import re
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select

from app.models import (
    CollectionJob, Company, CompanyDatasetReadiness, CorporateAction, FinancialFact,
    ExchangeTradingCalendar, Instrument, MarketCandleAdjusted, MarketCandleRaw, SourceDocument,
)
from app.services.exchange_calendar import expected_sessions, latest_completed_session
from app.services.corporate_actions import effective_action_verification_state


READINESS_STATES = {"not_started", "collecting", "ready", "partial", "needs_review", "failed"}
REQUIREMENT_POLICY_VERSION = "weekday_candidates_v1"
IST = ZoneInfo("Asia/Kolkata")


def candidate_weekdays(from_date: date, to_date: date) -> list[date]:
    days = []
    current = from_date
    while current <= to_date:
        if current.weekday() < 5:
            days.append(current)
        current += timedelta(days=1)
    return days


def derive_missing_periods(from_date: date, to_date: date, observed_dates: set[date]) -> list[dict]:
    return [
        {
            "date": candidate.isoformat(),
            "status": "calendar_unverified",
            "reason": "No verified NSE session calendar; this weekday omission may be an exchange holiday.",
        }
        for candidate in candidate_weekdays(from_date, to_date)
        if candidate not in observed_dates
    ]


def upsert_readiness(
    db,
    *,
    company_isin: str,
    dataset_family: str,
    state: str,
    missing_periods: list[dict],
    policy_version: str,
    observed_coverage: dict,
) -> dict:
    if state not in READINESS_STATES:
        raise ValueError(f"invalid readiness state: {state}")
    row = db.scalar(select(CompanyDatasetReadiness).where(
        CompanyDatasetReadiness.company_isin == company_isin,
        CompanyDatasetReadiness.dataset_family == dataset_family,
    ))
    if row is None:
        row = CompanyDatasetReadiness(company_isin=company_isin, dataset_family=dataset_family,
                                      state=state, missing_periods=missing_periods,
                                      requirement_policy_version=policy_version,
                                      observed_coverage=observed_coverage)
        db.add(row)
    else:
        row.state = state
        row.missing_periods = missing_periods
        row.requirement_policy_version = policy_version
        row.observed_coverage = observed_coverage
        row.calculated_at = datetime.now(timezone.utc)
    db.flush()
    return {
        "dataset_family": row.dataset_family,
        "state": row.state,
        "missing_periods": row.missing_periods,
        "requirement_policy_version": row.requirement_policy_version,
        "observed_coverage": row.observed_coverage,
        "calculated_at": row.calculated_at.isoformat() if row.calculated_at else None,
    }


def derive_readiness_rows(
    db,
    *,
    company_isin: str,
    from_date: date,
    to_date: date,
    candle_dates: set[date],
    raw_state: str,
    actions_state: str,
    adjusted_state: str,
    action_count: int,
    adjusted_candle_dates: set[date] | None = None,
) -> list[dict]:
    missing = derive_missing_periods(from_date, to_date, candle_dates)
    coverage = {
        "requested_from_date": from_date.isoformat(),
        "requested_to_date": to_date.isoformat(),
        "latest_returned_candle_date": max(candle_dates).isoformat() if candle_dates else None,
        "validated_candle_dates": len(candle_dates),
        "weekday_candidates": len(candidate_weekdays(from_date, to_date)),
        "calendar_unverified": bool(missing),
    }
    adjusted_dates = candle_dates if adjusted_candle_dates is None else adjusted_candle_dates
    adjusted_missing = derive_missing_periods(from_date, to_date, adjusted_dates)
    adjusted_coverage = {
        **coverage,
        "latest_returned_candle_date": max(adjusted_dates).isoformat() if adjusted_dates else None,
        "validated_candle_dates": len(adjusted_dates),
        "calendar_unverified": bool(adjusted_missing),
        "basis": "split_bonus_adjusted",
    }
    rows = [
        upsert_readiness(db, company_isin=company_isin, dataset_family="market_candles_raw",
                         state=raw_state, missing_periods=missing,
                         policy_version=REQUIREMENT_POLICY_VERSION, observed_coverage=coverage),
        upsert_readiness(db, company_isin=company_isin, dataset_family="corporate_actions",
                         state=actions_state, missing_periods=[],
                         policy_version="provider_snapshot_v1",
                         observed_coverage={"source_events": action_count, "complete_response_received": actions_state != "failed"}),
        upsert_readiness(db, company_isin=company_isin, dataset_family="market_candles_adjusted",
                         state=adjusted_state, missing_periods=adjusted_missing,
                         policy_version=REQUIREMENT_POLICY_VERSION,
                         observed_coverage=adjusted_coverage),
    ]
    db.flush()
    return rows


READINESS_POLICY_VERSION = "readiness_v2"
LOOKBACK_POLICY_VERSION = "technical_lookback_v2"

STATEMENT_FAMILIES = {
    "financial_income_quarterly_standalone": ("collect_quarterly_income_statement", "standalone"),
    "financial_income_quarterly_consolidated": ("collect_quarterly_income_statement", "consolidated"),
    "financial_income_annual_standalone": ("collect_annual_income_statement", "standalone"),
    "financial_income_annual_consolidated": ("collect_annual_income_statement", "consolidated"),
    "financial_balance_sheet_standalone": ("collect_balance_sheet", "standalone"),
    "financial_balance_sheet_consolidated": ("collect_balance_sheet", "consolidated"),
    "financial_cash_flow_standalone": ("collect_cash_flow", "standalone"),
    "financial_cash_flow_consolidated": ("collect_cash_flow", "consolidated"),
}
READINESS_FAMILIES = set(STATEMENT_FAMILIES) | {
    "market_candles_raw", "market_candles_adjusted", "corporate_actions",
    "ownership_shareholdings", "company_profile", "documents",
}


def calculate_company_readiness(
    db, *, company_isin: str, exchange: str | None = None, timeframe: str = "1D",
    lookback_bars: int | None = None, max_age_days: int | None = None,
    profile_max_age_days: int | None = None,
    expected_periods: dict[str, list[str]] | None = None,
    policy_version: str = READINESS_POLICY_VERSION, now: datetime | None = None,
) -> dict:
    company_isin = company_isin.strip().upper()
    if db.get(Company, company_isin) is None:
        raise ValueError("company not found")
    if policy_version != READINESS_POLICY_VERSION:
        raise ValueError(f"unsupported readiness policy: {policy_version}")
    if exchange is not None and exchange not in {"NSE", "BSE"}:
        raise ValueError("exchange must be NSE or BSE")
    if timeframe not in {"1D", "1W"}:
        raise ValueError("timeframe must be 1D or 1W")
    if lookback_bars is not None and not 1 <= lookback_bars <= 300:
        raise ValueError("lookback_bars must be between 1 and 300")
    if max_age_days is not None and max_age_days < 0:
        raise ValueError("max_age_days cannot be negative")
    if profile_max_age_days is not None and profile_max_age_days < 0:
        raise ValueError("profile_max_age_days cannot be negative")
    expected_periods = expected_periods or {}
    if not isinstance(expected_periods, dict) or set(expected_periods) - READINESS_FAMILIES:
        raise ValueError("expected_periods contains an unsupported dataset family")
    if any(not isinstance(periods, list) or any(not isinstance(period, str) or not period.strip()
                                                for period in periods)
           for periods in expected_periods.values()):
        raise ValueError("expected period labels must be non-empty strings")
    expected_periods = {family: sorted({period.strip() for period in periods})
                        for family, periods in expected_periods.items()}
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("readiness timestamp must be timezone-aware")
    now = now.astimezone(timezone.utc)
    policy = {
        "version": policy_version,
        "lookback_policy_version": LOOKBACK_POLICY_VERSION,
        "exchange": exchange,
        "timeframe": timeframe,
        "lookback_bars": lookback_bars,
        "max_age_days": max_age_days,
        "profile_max_age_days": profile_max_age_days,
        "expected_periods": expected_periods,
    }
    policy_hash = hashlib.sha256(json.dumps(policy, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    raw_readiness = _market_readiness(
        db, company_isin, "market_candles_raw", exchange, timeframe,
        lookback_bars, max_age_days, policy, policy_hash, now,
    )
    action_readiness = _action_readiness(db, company_isin, policy, policy_hash, now)
    adjusted_readiness = _market_readiness(
        db, company_isin, "market_candles_adjusted", exchange, timeframe,
        lookback_bars, max_age_days, policy, policy_hash, now,
    )
    results = [raw_readiness, adjusted_readiness, action_readiness]
    for family, (operation, basis) in STATEMENT_FAMILIES.items():
        results.append(_job_period_readiness(
            db, company_isin, family, operation, basis,
            expected_periods.get(family, []), policy, policy_hash, now,
        ))
    results.append(_job_period_readiness(
        db, company_isin, "ownership_shareholdings", "collect_share_holdings", None,
        expected_periods.get("ownership_shareholdings", []), policy, policy_hash, now,
    ))
    results.append(_company_profile_readiness(
        db, company_isin, policy, policy_hash, now, profile_max_age_days,
    ))
    results.append(_document_readiness(
        db, company_isin, expected_periods.get("documents", []), policy, policy_hash, now,
    ))
    db.flush()
    return {
        "company_isin": company_isin,
        "requirement_policy_version": policy_version,
        "requirement_policy_sha256": policy_hash,
        "calculated_at": now.isoformat(),
        "datasets": results,
        "company_projection": _company_projection(results),
    }


def _exchange_candle_coverage(db, company_isin, rows, observed_dates, sources, exchange,
                              lookback_bars, now):
    keys = {row.instrument_key for row in rows}
    mappings = db.scalars(select(Instrument).where(Instrument.instrument_key.in_(keys))).all() if keys else []
    by_key = {row.instrument_key: row for row in mappings}
    exchanges = {row.exchange for row in mappings}
    segments = {row.segment for row in mappings}
    selected_exchange = exchange or (next(iter(exchanges)) if len(exchanges) == 1 else None)
    segment = next(iter(segments)) if len(segments) == 1 else None
    reasons, missing, invalid = [], [], []
    for candle in rows:
        instrument = by_key.get(candle.instrument_key)
        if instrument is None or instrument.company_isin != company_isin:
            invalid.append({"date": candle.candle_date.isoformat(), "reason": "instrument_company_identity_mismatch"})
        prices = (candle.open, candle.high, candle.low, candle.close)
        if any(not value.is_finite() for value in prices):
            invalid.append({"date": candle.candle_date.isoformat(), "reason": "nonfinite_price"})
        elif candle.low > candle.high or candle.low > min(candle.open, candle.close) \
                or candle.high < max(candle.open, candle.close):
            invalid.append({"date": candle.candle_date.isoformat(), "reason": "ohlc_inconsistent"})
        elif min(prices) <= 0:
            invalid.append({"date": candle.candle_date.isoformat(), "reason": "nonpositive_price"})
        if not candle.volume.is_finite():
            invalid.append({"date": candle.candle_date.isoformat(), "reason": "nonfinite_volume"})
        elif candle.volume < 0:
            invalid.append({"date": candle.candle_date.isoformat(), "reason": "negative_volume"})
        stamp_date = candle.candle_timestamp.astimezone(IST).date() if candle.candle_timestamp.tzinfo else candle.candle_timestamp.date()
        if stamp_date != candle.candle_date:
            invalid.append({"date": candle.candle_date.isoformat(), "reason": "timestamp_candle_date_mismatch"})
    if invalid:
        reasons.append("candle_rows_failed_identity_or_value_validation")
    if not observed_dates:
        return {"status": "unavailable", "exchange": selected_exchange, "exchanges": sorted(exchanges), "segment": segment,
                "versions": [], "expected": [], "missing": [], "unexpected": [], "duplicates": [], "duplicate_timestamps": [],
                "latest": {"status": "unavailable", "session_date": None}, "special_volume": {},
                "invalid": invalid, "lookback_missing": [], "reasons": reasons}
    if selected_exchange is None or segment is None:
        reasons.append("exchange_segment_mapping_not_unique")
        return {"status": "unavailable", "exchange": selected_exchange, "exchanges": sorted(exchanges), "segment": segment,
                "versions": [], "expected": [], "missing": [], "unexpected": [], "duplicates": [], "duplicate_timestamps": [],
                "latest": {"status": "unavailable", "session_date": None}, "special_volume": {},
                "invalid": invalid, "lookback_missing": [], "reasons": reasons}
    latest = latest_completed_session(db, exchange=selected_exchange, segment=segment, now=now)
    latest_date = date.fromisoformat(latest["session_date"]) if latest["session_date"] else observed_dates[-1]
    end_date = max(observed_dates[-1], latest_date)
    calendar = expected_sessions(db, exchange=selected_exchange, segment=segment,
                                 from_date=observed_dates[0], to_date=end_date)
    expected = [date.fromisoformat(value) for value in calendar["session_dates"]]
    if calendar["status"] == "unavailable":
        missing_dates = []
        unexpected = []
        reasons.append("exchange_trading_calendar_unavailable_for_observed_range")
        missing_periods = derive_missing_periods(observed_dates[0], end_date, set(observed_dates))
    else:
        missing_dates = sorted(set(expected) - set(observed_dates))
        unexpected = sorted(set(observed_dates) - set(expected))
        missing_periods = [
            {"date": day.isoformat(), "status": "missing", "reason": "expected_trading_session_not_observed"}
            for day in missing_dates
        ]
        if missing_dates:
            reasons.append("expected_trading_sessions_missing")
    if unexpected:
        reasons.append("candle_dates_not_in_exchange_trading_calendar")
    counts = Counter(row.candle_date for row in rows) if len(sources) == 1 and not (exchange is None and len(exchanges) > 1) else {}
    duplicates = sorted(day.isoformat() for day, count in counts.items() if count > 1)
    if duplicates:
        reasons.append("duplicate_candles_on_trading_date")
    timestamp_counts = Counter((row.source, row.candle_timestamp) for row in rows) \
        if len(sources) == 1 and not (exchange is None and len(exchanges) > 1) else {}
    duplicate_timestamps = sorted(timestamp.isoformat() for (_, timestamp), count in timestamp_counts.items()
                                  if count > 1)
    if duplicate_timestamps:
        reasons.append("duplicate_candle_timestamps")
    snapshots = db.scalars(select(ExchangeTradingCalendar).where(
        ExchangeTradingCalendar.exchange == selected_exchange,
        ExchangeTradingCalendar.segment == segment,
        ExchangeTradingCalendar.calendar_year >= observed_dates[0].year,
        ExchangeTradingCalendar.calendar_year <= end_date.year,
    ).order_by(ExchangeTradingCalendar.calendar_year, ExchangeTradingCalendar.revision)).all()
    latest_by_year = {row.calendar_year: row for row in snapshots}
    special_volume = {
        day: details["volume_comparable"]
        for snapshot in latest_by_year.values()
        for day, details in snapshot.special_sessions.items()
        if details.get("volume_comparable") is False
        and observed_dates[0].isoformat() <= day <= end_date.isoformat()
    }
    lookback_missing = []
    if lookback_bars and calendar["status"] == "verified" and latest["session_date"]:
        required = [day for day in expected if day <= latest_date][-lookback_bars:]
        absent = [day for day in required if day not in set(observed_dates)]
        if len(required) < lookback_bars or absent:
            lookback_missing = [{
                "required_bars": lookback_bars,
                "observed_required_sessions": len(required) - len(absent),
                "missing_sessions": [day.isoformat() for day in absent],
                "status": "missing", "reason": "technical_lookback_sessions_incomplete",
            }]
            reasons.append("required_technical_lookback_sessions_missing")
    if latest["status"] != "verified":
        reasons.append("latest_completed_session_unavailable")
    elif observed_dates[-1] != latest_date:
        reasons.append("latest_completed_trading_session_candle_missing")
    if calendar["status"] == "unavailable" and len(observed_dates) >= 2:
        reasons.append("weekday_gaps_are_unverified_exchange_holidays_or_missing_sessions")
    return {"status": calendar["status"], "exchange": selected_exchange, "exchanges": sorted(exchanges), "segment": segment,
            "versions": calendar["calendar_versions"], "expected": expected,
            "missing": missing_periods, "unexpected": unexpected, "duplicates": duplicates,
            "duplicate_timestamps": duplicate_timestamps,
            "latest": latest, "special_volume": special_volume, "invalid": invalid,
            "lookback_missing": lookback_missing, "reasons": reasons}


def _market_readiness(db, company_isin, family, exchange, timeframe, lookback_bars,
                      max_age_days, policy, policy_hash, now):
    adjusted = family == "market_candles_adjusted"
    model = MarketCandleAdjusted if adjusted else MarketCandleRaw
    stored_timeframe = "1D" if timeframe == "1W" else timeframe
    statement = select(model).where(model.company_isin == company_isin, model.timeframe == stored_timeframe)
    if exchange:
        statement = statement.join(Instrument, Instrument.instrument_key == model.instrument_key).where(
            Instrument.exchange == exchange,
        )
    rows = db.scalars(statement.order_by(model.candle_date, model.candle_timestamp)).all()
    observed_dates = sorted({row.candle_date for row in rows})
    observed_bars = observed_dates
    if timeframe == "1W":
        observed_bars = sorted({day - timedelta(days=day.weekday()) for day in observed_dates})
    selected_bars = observed_bars[-lookback_bars:] if lookback_bars else observed_bars
    latest = observed_dates[-1] if observed_dates else None
    failure_reasons = []
    missing = []
    states = sorted({row.verification_state for row in rows}) if adjusted else []
    sources = sorted({row.source for row in rows})
    if len(sources) > 1:
        failure_reasons.append("multiple_provider_series_require_explicit_selection")
    instrument_keys = {row.instrument_key for row in rows}
    calendar = _exchange_candle_coverage(db, company_isin, rows, observed_dates, sources, exchange,
                                         lookback_bars, now)
    exchanges = set(calendar["exchanges"])
    failure_reasons.extend(calendar["reasons"])
    missing.extend(calendar["missing"])
    missing.extend(calendar["lookback_missing"])
    if exchange is None and len(exchanges) > 1:
        failure_reasons.append("exchange_not_selected_for_multiple_listings")
    if not rows:
        state = "not_started"
        failure_reasons.append("no_candle_rows")
    else:
        if lookback_bars and len(selected_bars) < lookback_bars:
            missing.append({"required_bars": lookback_bars, "observed_bars": len(selected_bars),
                            "status": "missing", "reason": "insufficient_historical_coverage"})
            failure_reasons.append("insufficient_historical_coverage")
        if latest:
            if max_age_days is None:
                failure_reasons.append("freshness_policy_not_configured")
            elif (now.astimezone(IST).date() - latest).days > max_age_days:
                failure_reasons.append("latest_observation_exceeds_freshness_limit")
        if timeframe == "1W":
            failure_reasons.append("weekly_coverage_derived_from_daily_observations")
        if adjusted and lookback_bars is None:
            failure_reasons.append("technical_lookback_not_configured")
        if adjusted:
            if states != ["verified"]:
                failure_reasons.append("adjusted_price_series_not_verified")
            action_readiness = db.scalar(select(CompanyDatasetReadiness).where(
                CompanyDatasetReadiness.company_isin == company_isin,
                CompanyDatasetReadiness.dataset_family == "corporate_actions",
            ))
            if action_readiness is None or action_readiness.state != "ready":
                failure_reasons.append("corporate_action_coverage_not_ready")
            material_actions = db.scalars(select(CorporateAction).where(
                CorporateAction.company_isin == company_isin,
                CorporateAction.event_type.in_(("bonus", "split", "rights", "demerger", "other")),
                or_(CorporateAction.ex_date.is_(None), CorporateAction.ex_date.between(
                    observed_dates[0], observed_dates[-1],
                )),
            )).all()
            material_actions = [row for row in material_actions
                                if effective_action_verification_state(row) == "needs_review"]
            if material_actions:
                failure_reasons.append("material_corporate_action_needs_review")
        else:
            failure_reasons.append("provider_adjustment_basis_unavailable_for_raw_series")
        state = "partial" if lookback_bars and len(selected_bars) < lookback_bars else "needs_review"
        if latest and max_age_days is not None and (now.astimezone(IST).date() - latest).days > max_age_days:
            state = "partial"
    if calendar["missing"] or calendar["unexpected"] or calendar["duplicates"] or calendar["duplicate_timestamps"]:
        if state != "not_started":
            state = "partial"
    if calendar["invalid"]:
        if state != "not_started":
            state = "needs_review"
    if adjusted and calendar["status"] == "verified" and not failure_reasons:
        state = "ready"
    rows_count = len(rows)
    coverage = {
        "policy": policy,
        "policy_sha256": policy_hash,
        "exchange": calendar["exchange"],
        "segment": calendar["segment"],
        "source": sources,
        "instrument_keys": sorted(instrument_keys),
        "exchange_mappings": sorted(exchanges),
        "series_selection_status": "ambiguous" if len(sources) > 1 or (exchange is None and len(exchanges) > 1) else "single_series",
        "timeframe": timeframe,
        "stored_timeframe": "1D" if timeframe == "1W" else timeframe,
        "weekly_coverage_method": "ISO week buckets of daily bars" if timeframe == "1W" else None,
        "lookback_bars_required": lookback_bars,
        "lookback_bars_observed": len(selected_bars),
        "candle_rows_observed": rows_count,
        "latest_observed_date": latest.isoformat() if latest else None,
        "age_calendar_days": (now.astimezone(IST).date() - latest).days if latest else None,
        "freshness_limit_days": max_age_days,
        "freshness_status": "unverified" if max_age_days is None else "within_limit" if latest and (now.astimezone(IST).date() - latest).days <= max_age_days else "stale_or_unavailable",
        "exchange_calendar_status": calendar["status"],
        "calendar_versions": calendar["versions"],
        "expected_session_dates": [day.isoformat() for day in calendar["expected"]],
        "expected_session_count": len(calendar["expected"]),
        "missing_session_dates": [row["date"] for row in calendar["missing"] if row.get("date")],
        "unexpected_session_dates": [day.isoformat() for day in calendar["unexpected"]],
        "duplicate_candle_dates": calendar["duplicates"],
        "duplicate_candle_timestamps": calendar["duplicate_timestamps"],
        "invalid_candles": calendar["invalid"],
        "latest_completed_session": calendar["latest"],
        "special_session_volume_comparability": calendar["special_volume"],
        "price_basis_status": "verified" if adjusted and states == ["verified"] else "unverified",
        "verification_states": states,
        "failure_reasons": sorted(set(failure_reasons)),
    }
    return upsert_readiness(db, company_isin=company_isin, dataset_family=family, state=state,
                            missing_periods=missing,
                            policy_version=policy_version_for(family, policy),
                            observed_coverage=coverage)


def _action_readiness(db, company_isin, policy, policy_hash, now):
    rows = db.scalars(select(CorporateAction).where(CorporateAction.company_isin == company_isin)
                      .order_by(CorporateAction.ex_date, CorporateAction.id)).all()
    jobs = db.scalars(select(CollectionJob).where(
        CollectionJob.company_isin == company_isin,
        CollectionJob.operation == "collect_corporate_actions",
    ).order_by(CollectionJob.created_at, CollectionJob.id)).all()
    if any(job.status in {"queued", "running"} for job in jobs):
        state = "collecting"
    elif not jobs:
        state = "not_started"
    elif all(job.status == "failed" for job in jobs):
        state = "failed"
    else:
        state = "needs_review"
    reasons = []
    if state == "needs_review":
        reasons.append("provider_snapshot_has_no_independent_event_verification_policy")
    unresolved = [row for row in rows
                  if row.event_type in {"bonus", "split", "rights", "demerger", "other"}
                  and effective_action_verification_state(row) == "needs_review"]
    if unresolved:
        reasons.append("material_corporate_action_needs_review")
    result = upsert_readiness(db, company_isin=company_isin, dataset_family="corporate_actions",
        state=state, missing_periods=[], policy_version=policy_version_for("corporate_actions", policy),
        observed_coverage={
            "policy": policy, "policy_sha256": policy_hash,
            "event_count": len(rows), "unresolved_material_event_count": len(unresolved),
            "event_types": sorted({row.event_type for row in rows}),
            "latest_collection_job_status": jobs[-1].status if jobs else None,
            "failure_reasons": reasons,
        })
    return result


def _job_period_readiness(db, company_isin, family, operation, basis, expected, policy, policy_hash, now):
    jobs = db.scalars(select(CollectionJob).where(
        CollectionJob.company_isin == company_isin,
        CollectionJob.operation == operation,
    ).order_by(CollectionJob.created_at, CollectionJob.id)).all()
    if basis is not None:
        jobs = [job for job in jobs if (job.scope or {}).get("accounting_basis") == basis]
    observed = set()
    issues = []
    sources = set()
    successes = []
    if operation == "collect_quarterly_income_statement":
        jobs = [job for job in jobs if (job.scope or {}).get("time_period") == "quarterly"]
    elif operation == "collect_annual_income_statement":
        jobs = [job for job in jobs if (job.scope or {}).get("time_period") == "yearly"]
    for job in jobs:
        sources.add(job.source)
        if job.status in {"completed", "completed_with_issues"} and isinstance(job.result_json, dict):
            successes.append(job)
            observed.update(_result_periods(job.result_json))
            issues.extend(job.result_json.get("response_validation_issues") or [])
    missing = [{"period": period, "status": "missing", "reason": "expected_period_not_observed"}
               for period in expected if period not in observed]
    conflicts = _financial_fact_conflicts(db, company_isin, basis)
    reasons = []
    active = any(job.status in {"queued", "running"} for job in jobs)
    if active:
        state = "collecting"
    elif not jobs:
        state = "not_started"
        reasons.append("no_collection_job")
    elif not successes and all(job.status == "failed" for job in jobs):
        state = "failed"
        reasons.append("all_collection_jobs_failed")
    elif issues:
        state = "needs_review"
        reasons.append("provider_response_validation_issues")
    elif conflicts:
        state = "needs_review"
        reasons.append("material_source_conflict")
    elif not expected:
        state = "needs_review"
        reasons.append("expected_reporting_periods_not_configured")
    elif missing:
        state = "partial"
        reasons.append("expected_reporting_periods_missing")
    else:
        state = "ready"
    if conflicts:
        reasons.append("material_source_conflict")
    return upsert_readiness(db, company_isin=company_isin, dataset_family=family, state=state,
        missing_periods=missing, policy_version=policy_version_for(family, policy),
        observed_coverage={
            "policy": policy, "policy_sha256": policy_hash,
            "expected_periods": expected, "observed_periods": sorted(observed),
            "sources": sorted(sources), "collection_job_count": len(jobs),
            "successful_job_count": len(successes), "latest_job_status": jobs[-1].status if jobs else None,
            "response_validation_issues": sorted(set(issues)),
            "source_reconciliation_status": "conflict" if conflicts else "no_material_conflict_found",
            "source_reconciliation_issues": conflicts,
            "failure_reasons": sorted(set(reasons)),
        })


def _company_profile_readiness(db, company_isin, policy, policy_hash, now, max_age_days):
    jobs = db.scalars(select(CollectionJob).where(
        CollectionJob.company_isin == company_isin,
        CollectionJob.operation == "collect_company_profile",
    ).order_by(CollectionJob.updated_at.desc(), CollectionJob.id.desc())).all()
    latest_success = next((job for job in jobs
                           if job.status in {"completed", "completed_with_issues"}
                           and isinstance(job.result_json, dict)), None)
    active_count = sum(job.status in {"queued", "running"} for job in jobs)
    result = latest_success.result_json if latest_success else {}
    output_hash = (latest_success.output_refs or {}).get("company_profile_raw") if latest_success else None
    description = result.get("company_profile")
    sector = result.get("sector")
    collected_at_text = result.get("collected_at")
    collected_at = None
    if isinstance(collected_at_text, str):
        try:
            parsed = datetime.fromisoformat(collected_at_text.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                collected_at = parsed.astimezone(timezone.utc)
        except ValueError:
            pass

    reasons = []
    if active_count:
        state = "collecting"
    elif not jobs:
        state = "not_started"
        reasons.append("no_profile_collection_job")
    elif latest_success is None:
        state = "failed" if all(job.status == "failed" for job in jobs) else "needs_review"
        reasons.append("no_successful_profile_collection")
    else:
        valid_hash = isinstance(output_hash, str) and re.fullmatch(r"[0-9a-f]{64}", output_hash) is not None
        if (latest_success.source != "upstox" or result.get("company_isin") != company_isin
                or not isinstance(description, str) or not description.strip()
                or not isinstance(sector, str) or not sector.strip()
                or not valid_hash or result.get("raw_response_sha256") != output_hash
                or result.get("response_validation_status") != "passed" or collected_at is None):
            state = "needs_review"
            reasons.append("profile_identity_provenance_or_content_unverified")
        elif jobs[0].status != "completed":
            state = "needs_review"
            reasons.append("latest_profile_collection_attempt_needs_review")
        elif max_age_days is None:
            state = "needs_review"
            reasons.append("profile_freshness_policy_not_configured")
        else:
            age = (now - collected_at).total_seconds() / 86400
            if age < 0:
                state = "needs_review"
                reasons.append("profile_collection_timestamp_is_in_the_future")
            elif age > max_age_days:
                state = "needs_review"
                reasons.append("profile_exceeds_configured_freshness_window")
            else:
                state = "ready"

    observed = {
        "policy": policy, "policy_sha256": policy_hash,
        "profile_available": bool(latest_success and description and sector),
        "company_isin": result.get("company_isin"),
        "description": description, "sector": sector,
        "source": latest_success.source if latest_success else None,
        "source_evidence_sha256": output_hash,
        "collected_at": collected_at.isoformat() if collected_at else collected_at_text,
        "age_days": (now - collected_at).total_seconds() / 86400 if collected_at else None,
        "max_age_days": max_age_days,
        "successful_job_id": latest_success.id if latest_success else None,
        "latest_job_status": jobs[0].status if jobs else None,
        "active_job_count": active_count,
        "response_validation_status": result.get("response_validation_status"),
        "response_validation_issues": result.get("response_validation_issues", []),
        "failure_reasons": reasons,
    }
    return upsert_readiness(
        db, company_isin=company_isin, dataset_family="company_profile", state=state,
        missing_periods=[], policy_version=policy_version_for("company_profile", policy),
        observed_coverage=observed,
    )


def _document_readiness(db, company_isin, expected, policy, policy_hash, now):
    documents = db.scalars(select(SourceDocument).where(
        SourceDocument.company_isin == company_isin,
    ).order_by(SourceDocument.period_end, SourceDocument.filing_date, SourceDocument.id)).all()
    observed = {doc.period_end.isoformat() for doc in documents if doc.parse_status == "parsed"}
    missing = [{"period": period, "status": "missing", "reason": "expected_document_period_not_parsed"}
               for period in expected if period not in observed]
    parse_failed = sum(doc.parse_status == "failed" for doc in documents)
    pending = sum(doc.parse_status in {"pending", "parsing"} for doc in documents)
    reasons = []
    if not documents:
        state = "not_started"
        reasons.append("no_source_documents")
    elif parse_failed:
        state = "needs_review"
        reasons.append("document_parse_failure")
    elif not expected:
        state = "needs_review"
        reasons.append("expected_document_periods_not_configured")
    elif missing:
        state = "partial"
        reasons.append("expected_document_periods_missing")
    elif pending:
        state = "collecting"
    else:
        state = "ready"
    revisions = [{"period_end": doc.period_end.isoformat(), "filing_date": doc.filing_date.isoformat(),
                  "source": doc.source, "source_document_id": doc.source_document_id,
                  "document_type": doc.document_type, "accounting_basis": doc.accounting_basis,
                  "revision_identity": doc.revision_identity, "content_sha256": doc.content_sha256,
                  "parse_status": doc.parse_status} for doc in documents]
    return upsert_readiness(db, company_isin=company_isin, dataset_family="documents", state=state,
        missing_periods=missing, policy_version=policy_version_for("documents", policy),
        observed_coverage={
            "policy": policy, "policy_sha256": policy_hash,
            "expected_periods": expected, "observed_periods": sorted(observed),
            "document_count": len(documents), "parsed_count": len(observed),
            "parse_failed_count": parse_failed, "pending_count": pending,
            "revisions": revisions, "availability_status": "available" if documents else "unavailable",
            "failure_reasons": reasons,
        })


def _result_periods(result):
    periods = set()
    for key in ("quarterly_periods", "annual_periods", "category_periods", "summary_periods",
                "annual_full_statement_periods"):
        values = result.get(key)
        if isinstance(values, list):
            for item in values:
                if isinstance(item, dict):
                    periods.update(value for value in item.get("periods", []) if isinstance(value, str))
    return periods


def _financial_fact_conflicts(db, company_isin, basis):
    statement = select(FinancialFact, SourceDocument.source).join(
        SourceDocument, SourceDocument.id == FinancialFact.source_document_id,
    ).where(FinancialFact.company_isin == company_isin)
    if basis:
        statement = statement.where(FinancialFact.accounting_basis == basis)
    groups = {}
    for fact, source in db.execute(statement):
        key = (fact.normalized_metric_name, fact.period_end, fact.accounting_basis, fact.unit)
        groups.setdefault(key, {}).setdefault(source, set()).add(
            str(fact.numeric_value) if fact.numeric_value is not None else fact.text_value
        )
    conflicts = []
    for (metric, period, accounting_basis, unit), sources in groups.items():
        values = {value for per_source in sources.values() for value in per_source}
        if len(sources) > 1 and len(values) > 1:
            conflicts.append({"metric": metric, "period_end": period.isoformat(),
                              "accounting_basis": accounting_basis, "unit": unit,
                              "source_values": {key: sorted(value for value in vals if value is not None)
                                                for key, vals in sorted(sources.items())}})
    return conflicts


def policy_version_for(family, policy):
    if family in {"market_candles_raw", "market_candles_adjusted"}:
        return f"{LOOKBACK_POLICY_VERSION}:{policy['timeframe']}"
    return READINESS_POLICY_VERSION


def _company_projection(results):
    by_family = {row["dataset_family"]: row["state"] for row in results}
    adjusted_state = by_family.get("market_candles_adjusted", "not_started")
    action_state = by_family.get("corporate_actions", "not_started")
    adjusted = next((row for row in results if row["dataset_family"] == "market_candles_adjusted"), {})
    failure_reasons = (adjusted.get("observed_coverage") or {}).get("failure_reasons", [])
    phase3_policy = str(adjusted.get("requirement_policy_version", "")).startswith(LOOKBACK_POLICY_VERSION + ":")
    technically_ready = adjusted_state == "ready" and action_state == "ready" and phase3_policy
    if adjusted_state == "ready" and not phase3_policy:
        failure_reasons = [*failure_reasons, "adjusted_readiness_policy_not_phase3_versioned"]
    if action_state != "ready":
        failure_reasons = [*failure_reasons, "corporate_action_coverage_not_ready"]
    statement_families = [name for name in by_family if name.startswith("financial_")]
    return {
        "technical_screening_eligible": technically_ready,
        "technical_block_reasons": [] if technically_ready else failure_reasons or ["market_candles_adjusted_not_ready"],
        "fundamentals_requirements_independent_of_technical": True,
        "fundamental_data_ready_families": [name for name in statement_families if by_family[name] == "ready"],
        "ownership_state": by_family.get("ownership_shareholdings", "not_started"),
        "document_state": by_family.get("documents", "not_started"),
        "family_states": by_family,
    }
