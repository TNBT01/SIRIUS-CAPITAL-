from datetime import date
from decimal import Decimal, InvalidOperation
import re
from typing import Any

from app.schemas import Candle, ValidationCheck, ValidationOutput
from app.services.adjustment import POLICY_HASH, derive_series_input_hash
from app.services.canonical import canonical_json_bytes, digest_bytes
from app.services.corporate_actions import verified_action_multiplier
from app.core.errors import DataValidationError


RETURN_LIMIT = Decimal("0.35")
TOLERANCE = Decimal("0.00000001")


def validate_adjusted_series(
    raw_candles: list[Candle],
    adjusted_payload: dict[str, Any],
    actions: list[dict],
    *,
    replay_identical: bool,
    known_bonus_ok: bool,
) -> ValidationOutput:
    raw_by_key = {row.timestamp.isoformat(): row for row in raw_candles}
    adjusted = adjusted_payload["candles"]
    from_date = date.fromisoformat(adjusted_payload.get("requested_from_date", min(c.candle_date for c in raw_candles).isoformat()))
    to_date = date.fromisoformat(adjusted_payload.get("requested_to_date", max(c.candle_date for c in raw_candles).isoformat()))
    first_date = min(c.candle_date for c in raw_candles)
    in_window_actions = [
        action for action in actions
        if action.get("ex_date") is not None
        and from_date < action["ex_date"] <= to_date
        and first_date < action["ex_date"]
    ]
    event_dates = {action["ex_date"] for action in in_window_actions}
    applicable = [
        action for action in in_window_actions
        if action.get("event_type") in {"bonus", "split"}
        and verified_action_multiplier(action) is not None
    ]
    anomalies = []
    previous = None
    for row in adjusted:
        current_date = date.fromisoformat(row["candle_date"])
        close = Decimal(row["close"])
        if previous is not None:
            previous_date, previous_close = previous
            crossed_event = any(previous_date < event_date <= current_date for event_date in event_dates)
            if not crossed_event and abs(close / previous_close - Decimal("1")) > RETURN_LIMIT:
                anomalies.append({
                    "from": previous_date.isoformat(),
                    "to": current_date.isoformat(),
                    "return": str(close / previous_close - Decimal("1")),
                })
        previous = (current_date, close)
    checks = [ValidationCheck(
        name="non_event_daily_return_within_35_percent",
        status="failed" if anomalies else "passed",
        blocking=True,
        details={"limit": str(RETURN_LIMIT), "breaches": anomalies},
    )]

    volume_errors = []
    price_errors = []
    linkage_errors = []
    provenance_errors = []
    for action in applicable:
        raw_event = action.get("raw_event")
        fingerprint = action.get("event_fingerprint")
        evidence_hash = action.get("evidence_object_hash")
        if not isinstance(raw_event, dict) or digest_bytes(canonical_json_bytes(raw_event)) != fingerprint:
            provenance_errors.append({"event_fingerprint": fingerprint, "error": "raw event fingerprint mismatch"})
        if not isinstance(evidence_hash, str) or re.fullmatch(r"[0-9a-f]{64}", evidence_hash) is None:
            provenance_errors.append({"event_fingerprint": fingerprint, "error": "invalid evidence object hash"})
    checks.append(ValidationCheck(
        name="corporate_action_source_provenance",
        status="failed" if provenance_errors else "passed",
        blocking=True,
        details={"errors": provenance_errors},
    ))
    for row in adjusted:
        raw = raw_by_key.get(row["timestamp"])
        if raw is None:
            linkage_errors.append({"date": row["candle_date"], "error": "no raw candle with matching timestamp"})
            continue
        expected_multiplier = Decimal("1")
        expected_price_factor = Decimal("1")
        expected_links = {}
        for action in applicable:
            if raw.candle_date < action["ex_date"]:
                multiplier = verified_action_multiplier(action)
                expected_multiplier *= multiplier
                expected_links[action["event_fingerprint"]] = {
                    "corporate_action_id": action.get("id"),
                    "evidence_object_hash": action.get("evidence_object_hash"),
                }
        expected_price_factor = Decimal("1") / expected_multiplier
        try:
            actual_price_factor = Decimal(row["price_adjustment_factor"])
            if abs(actual_price_factor - expected_price_factor) > TOLERANCE:
                price_errors.append({
                    "date": row["candle_date"], "expected_factor": str(expected_price_factor),
                    "actual_factor": str(actual_price_factor),
                })
            for field in ("open", "high", "low", "close"):
                expected_price = getattr(raw, field) * expected_price_factor
                actual_price = Decimal(row[field])
                if abs(actual_price - expected_price) > TOLERANCE:
                    price_errors.append({
                        "date": row["candle_date"], "field": field,
                        "expected": str(expected_price), "actual": str(actual_price),
                    })
        except (InvalidOperation, KeyError, TypeError, ValueError):
            price_errors.append({"date": row.get("candle_date"), "error": "invalid adjusted OHLC or price factor"})
        actual_factor = Decimal(row["volume_adjustment_factor"])
        if raw.volume and abs(Decimal(row["volume"]) / raw.volume - expected_multiplier) > TOLERANCE:
            volume_errors.append({
                "date": row["candle_date"], "expected": str(expected_multiplier),
                "actual": str(Decimal(row["volume"]) / raw.volume),
            })
        if abs(actual_factor - expected_multiplier) > TOLERANCE:
            volume_errors.append({
                "date": row["candle_date"], "expected_factor": str(expected_multiplier),
                "actual_factor": str(actual_factor),
            })
        linked = {item["event_fingerprint"]: {
            "corporate_action_id": item.get("corporate_action_id"),
            "evidence_object_hash": item.get("evidence_object_hash"),
        } for item in row["corporate_actions_applied"]}
        if linked != expected_links:
            linkage_errors.append({
                "date": row["candle_date"], "expected": expected_links,
                "linked": linked,
            })

    checks.append(ValidationCheck(
        name="adjusted_prices_match_split_bonus_multiplier",
        status="failed" if price_errors else "passed",
        blocking=True,
        details={"errors": price_errors},
    ))
    checks.append(ValidationCheck(
        name="adjusted_volume_matches_share_multiplier",
        status="failed" if volume_errors else "passed",
        blocking=True,
        details={"errors": volume_errors},
    ))
    raw_hash = adjusted_payload.get("raw_series_input_hash")
    raw_response_hash = adjusted_payload.get("raw_candle_response_hash")
    try:
        input_hash_matches = raw_hash == derive_series_input_hash(raw_response_hash, applicable)
    except (DataValidationError, KeyError, TypeError, AttributeError):
        input_hash_matches = False
    raw_hash_ok = (
        isinstance(raw_hash, str)
        and re.fullmatch(r"[0-9a-f]{64}", raw_hash) is not None
        and input_hash_matches
    )
    expected_series_events = {
        (action.get("id"), action["event_fingerprint"], action.get("evidence_object_hash"))
        for action in applicable
    }
    actual_series_events = {
        (item.get("corporate_action_id"), item.get("event_fingerprint"), item.get("evidence_object_hash"))
        for item in adjusted_payload.get("corporate_actions_applied", [])
    }
    series_linkage_ok = (
        raw_hash_ok
        and adjusted_payload.get("policy_hash") == POLICY_HASH
        and actual_series_events == expected_series_events
    )
    if not series_linkage_ok:
        linkage_errors.append({
            "error": "series raw-input, policy hash, or corporate-action IDs/fingerprints are missing/mismatched",
            "expected_events": sorted([list(item) for item in expected_series_events]),
            "linked_events": sorted([list(item) for item in actual_series_events]),
        })
    checks.append(ValidationCheck(
        name="raw_series_and_policy_event_linkage",
        status="failed" if linkage_errors else "passed",
        blocking=True,
        details={
            "errors": linkage_errors,
            "raw_series_input_hash": raw_hash,
            "raw_candle_response_hash": raw_response_hash,
            "policy_hash": adjusted_payload.get("policy_hash"),
        },
    ))
    checks.extend([
        ValidationCheck(
            name="byte_identical_recomputation",
            status="passed" if replay_identical else "failed",
            blocking=True,
            details={"same_bytes_and_sha256": replay_identical},
        ),
        ValidationCheck(
            name="known_reliance_1_to_1_bonus_from_source_response",
            status="passed" if known_bonus_ok else "not_verifiable",
            blocking=True,
            details={
                "expected_ex_date": "2024-10-28", "expected_ratio": "1:1",
                "expected_share_multiplier": "2", "source_event_confirmed": known_bonus_ok,
            },
        ),
        ValidationCheck(
            name="market_cap_continuity",
            status="not_verifiable",
            blocking=False,
            details={"reason": "Dated shares-outstanding inputs are out of Phase 0 scope; no market-cap continuity claim is made."},
        ),
    ])

    blocking_statuses = {check.status for check in checks if check.blocking}
    overall = (
        "failed" if "failed" in blocking_statuses
        else "needs_review" if blocking_statuses & {"needs_review", "not_verifiable"}
        else "passed"
    )
    return ValidationOutput(status=overall, checks=checks)


