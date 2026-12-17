from datetime import date
from decimal import Decimal, ROUND_HALF_EVEN
from hashlib import sha256
import re
from typing import Any

from app.core.errors import AdjustmentBlocked, DataValidationError
from app.schemas import Candle
from app.services.canonical import canonical_json_bytes, digest_bytes
from app.services.corporate_actions import verified_action_multiplier


POLICY_VERSION = "split_bonus_adjusted_v2"
PRICE_QUANT = Decimal("0.00000001")
VOLUME_QUANT = Decimal("0.00000001")
POLICY = {
    "version": POLICY_VERSION,
    "price_transform": "historical_price / cumulative_share_multiplier",
    "volume_transform": "historical_volume * cumulative_share_multiplier",
    "rounding": "ROUND_HALF_EVEN",
    "precision": "0.00000001",
}
POLICY_HASH = sha256(canonical_json_bytes(POLICY)).hexdigest()


def _decimal(value: Any) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _round(value: Decimal, quantum: Decimal) -> str:
    return format(value.quantize(quantum, rounding=ROUND_HALF_EVEN), "f")


def derive_series_input_hash(raw_response_hash: str, actions: list[dict]) -> str:
    if not isinstance(raw_response_hash, str) or re.fullmatch(r"[0-9a-f]{64}", raw_response_hash) is None:
        raise DataValidationError("Raw candle response hash must be a lowercase SHA-256 digest")
    action_inputs = [{
        "event_fingerprint": action["event_fingerprint"],
        "evidence_object_hash": action["evidence_object_hash"],
        "event_type": action["event_type"],
        "ex_date": action["ex_date"].isoformat(),
        "share_multiplier": format(verified_action_multiplier(action), "f"),
        "ratio_convention": action["ratio_convention"],
    } for action in sorted(actions, key=lambda item: item["event_fingerprint"])]
    return digest_bytes(canonical_json_bytes({
        "raw_candle_response_hash": raw_response_hash,
        "corporate_actions": action_inputs,
    }))


def build_adjusted_series(
    candles: list[Candle],
    actions: list[dict],
    *,
    from_date: date,
    to_date: date,
    source: str,
    instrument_key: str,
    raw_series_input_hash: str,
) -> dict:
    if not isinstance(raw_series_input_hash, str) or re.fullmatch(r"[0-9a-f]{64}", raw_series_input_hash) is None:
        raise DataValidationError("Raw series input hash must be a lowercase SHA-256 digest")
    ordered = sorted(candles, key=lambda row: row.timestamp)
    first_date = ordered[0].candle_date if ordered else None
    applicable = []
    unresolved = []
    for action in actions:
        ex_date = action.get("ex_date")
        event_type = action.get("event_type")
        in_window = (
            ex_date is None and event_type in {"bonus", "split", "rights", "demerger", "other"}
        ) or (
            ex_date is not None and from_date < ex_date <= to_date
            and first_date is not None and first_date < ex_date
        )
        if not in_window:
            continue
        if event_type in {"rights", "demerger", "other"}:
            unresolved.append(action)
        elif event_type in {"bonus", "split"}:
            if verified_action_multiplier(action) is None:
                unresolved.append(action)
            else:
                applicable.append(action)
    if unresolved:
        fingerprints = [item.get("event_fingerprint") for item in unresolved]
        raise AdjustmentBlocked(f"Unresolved in-window corporate action(s): {', '.join(fingerprints)}")

    output = []
    for candle in ordered:
        multiplier = Decimal("1")
        links = []
        for action in sorted(applicable, key=lambda item: (item["ex_date"], item["event_fingerprint"])):
            if candle.candle_date < action["ex_date"]:
                multiplier *= verified_action_multiplier(action)
                links.append({
                    "corporate_action_id": action.get("id"),
                    "event_fingerprint": action["event_fingerprint"],
                    "event_type": action["event_type"],
                    "ex_date": action["ex_date"].isoformat(),
                    "evidence_object_hash": action["evidence_object_hash"],
                })
        price_factor = Decimal("1") / multiplier
        output.append({
            "timestamp": candle.timestamp.isoformat(),
            "candle_date": candle.candle_date.isoformat(),
            "open": _round(candle.open * price_factor, PRICE_QUANT),
            "high": _round(candle.high * price_factor, PRICE_QUANT),
            "low": _round(candle.low * price_factor, PRICE_QUANT),
            "close": _round(candle.close * price_factor, PRICE_QUANT),
            "volume": _round(candle.volume * multiplier, VOLUME_QUANT),
            "open_interest": None if candle.open_interest is None else _round(candle.open_interest, PRICE_QUANT),
            "corporate_actions_applied": links,
            "price_adjustment_factor": _round(price_factor, PRICE_QUANT),
            "volume_adjustment_factor": _round(multiplier, VOLUME_QUANT),
        })
    series_input_hash = derive_series_input_hash(raw_series_input_hash, applicable)
    payload = {
        "series_kind": "split_bonus_adjusted",
        "policy_version": POLICY_VERSION,
        "policy_hash": POLICY_HASH,
        "raw_series_input_hash": series_input_hash,
        "raw_candle_response_hash": raw_series_input_hash,
        "source": source,
        "instrument_key": instrument_key,
        "requested_from_date": from_date.isoformat(),
        "requested_to_date": to_date.isoformat(),
        "corporate_actions_applied": [{
            "corporate_action_id": item.get("id"),
            "event_fingerprint": item["event_fingerprint"],
            "evidence_object_hash": item["evidence_object_hash"],
        } for item in applicable],
        "candles": output,
    }
    body = canonical_json_bytes(payload)
    return {"payload": payload, "bytes": body, "sha256": sha256(body).hexdigest()}

