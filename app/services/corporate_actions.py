import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from typing import Any

from app.core.errors import DataValidationError
from app.schemas import CorporateActionEvent
from app.services.canonical import canonical_json_bytes


_RATIO = re.compile(r"^\s*(\d+)\s*:\s*(\d+)\s*$")
_BONUS_DIRECTION = re.compile(
    r"(\d+)\s*(?:new\s+)?(?:bonus\s+)?shares?\s+(?:for\s+(?:every|each)|per)\s+"
    r"(\d+)\s*(?:existing\s+)?shares?",
    re.IGNORECASE,
)
_FACE_VALUES = re.compile(
    r"face\s*value.{0,80}?(?:from|of)?\s*(?:rs\.?|₹)?\s*(\d+(?:\.\d+)?)"
    r".{0,40}?(?:to|into)\s*(?:rs\.?|₹)?\s*(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)


def _parse_date(value: Any) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    for pattern in ("%d %b %Y", "%d %B %Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    return None


def normalize_action(raw: dict[str, Any]) -> CorporateActionEvent:
    name = str(raw.get("name") or raw.get("event_type") or "unknown").strip()
    lowered = name.casefold()
    if "dividend" in lowered or "div" == lowered:
        event_type = "cash_dividend"
    elif "bonus" in lowered:
        event_type = "bonus"
    elif "split" in lowered:
        event_type = "split"
    elif "right" in lowered:
        event_type = "rights"
    elif "demerger" in lowered or "spin-off" in lowered or "spin off" in lowered:
        event_type = "demerger"
    else:
        event_type = "other"

    details = raw.get("event_details") or []
    detail_map = {
        str(item.get("name", "")).casefold(): str(item.get("value", ""))
        for item in details if isinstance(item, dict)
    }
    announcement_date = next(
        (_parse_date(v) for k, v in detail_map.items() if "announcement date" in k and _parse_date(v)),
        None,
    )
    ex_date = next(
        (_parse_date(v) for k, v in detail_map.items() if "ex" in k and "date" in k and _parse_date(v)),
        None,
    ) or _parse_date(raw.get("expiry_date"))
    record_date = next(
        (_parse_date(v) for k, v in detail_map.items() if "record date" in k and _parse_date(v)),
        None,
    )

    ratio_raw = None if raw.get("ratio") is None else str(raw.get("ratio"))
    multiplier = None
    convention = None
    verification = "not_applicable" if event_type == "cash_dividend" else "needs_review"
    if event_type == "bonus" and ratio_raw:
        ratio_match = _RATIO.match(ratio_raw)
        if ratio_match:
            new_shares, existing_shares = map(Decimal, ratio_match.groups())
            direction_match = _BONUS_DIRECTION.search(" ".join(detail_map.values()))
            direction_matches = direction_match and tuple(map(Decimal, direction_match.groups())) == (new_shares, existing_shares)
            if new_shares == existing_shares == Decimal("1"):
                multiplier = Decimal("2")
                convention = "1 bonus share for each 1 existing share; share multiplier = 2"
            elif direction_matches and new_shares > 0 and existing_shares > 0:
                multiplier = Decimal("1") + new_shares / existing_shares
                convention = f"{new_shares} bonus shares for every {existing_shares} existing shares; share multiplier = {multiplier}"
    elif event_type == "split":
        text = " ".join(detail_map.values())
        face_match = _FACE_VALUES.search(text)
        if face_match:
            old_value, new_value = map(Decimal, face_match.groups())
            if new_value > 0 and old_value > 0:
                multiplier = old_value / new_value
                convention = "share multiplier = old face value / new face value"

    fingerprint = sha256(canonical_json_bytes(raw)).hexdigest()
    return CorporateActionEvent(
        event_fingerprint=fingerprint,
        raw_event_type=name,
        event_type=event_type,
        ratio_raw=ratio_raw,
        share_multiplier=multiplier,
        ratio_convention=convention,
        announcement_date=announcement_date,
        ex_date=ex_date,
        record_date=record_date,
        verification_state=verification,
        raw_event=raw,
    )


def normalize_action_response(payload: dict[str, Any]) -> list[CorporateActionEvent]:
    data = payload.get("data")
    if payload.get("status") != "success" or not isinstance(data, list):
        raise DataValidationError("Upstox corporate-actions response has an invalid shape")
    if any(not isinstance(item, dict) for item in data):
        raise DataValidationError("Upstox corporate-actions response contains a malformed event")
    return [normalize_action(item) for item in data]


def corporate_action_identity_fingerprint(company_isin: str, source: str, raw_event: dict[str, Any]) -> str:
    return sha256(canonical_json_bytes({
        "company_isin": company_isin,
        "source": source,
        "raw_event": raw_event,
    })).hexdigest()


def action_scope(event: CorporateActionEvent | dict, from_date: date, to_date: date, first_candle_date: date | None) -> str:
    get = event.get if isinstance(event, dict) else lambda key, default=None: getattr(event, key, default)
    kind = get("event_type")
    ex_date = get("ex_date")
    if kind == "cash_dividend":
        return "recorded_non_adjusting"
    if ex_date is None:
        return "unknown"
    if from_date < ex_date <= to_date and first_candle_date is not None and first_candle_date < ex_date:
        return "in_window"
    return "outside_window"


def effective_action_verification_state(event: CorporateActionEvent | dict) -> str:
    get = event.get if isinstance(event, dict) else lambda key, default=None: getattr(event, key, default)
    kind = get("event_type")
    state = get("verification_state", get("adjustment_status"))
    if kind == "cash_dividend":
        return "not_applicable"
    independent_hash = get("independent_evidence_object_hash")
    if (get("source") == "upstox" and state in {"verified", "recognized"}
            and (not isinstance(independent_hash, str)
                 or re.fullmatch(r"[0-9a-f]{64}", independent_hash) is None)):
        return "needs_review"
    return state


def verified_action_multiplier(event: CorporateActionEvent | dict) -> Decimal | None:
    get = event.get if isinstance(event, dict) else lambda key, default=None: getattr(event, key, default)
    if effective_action_verification_state(event) not in {"verified", "recognized"}:
        return None
    if not str(get("ratio_convention") or "").strip():
        return None
    value = get("normalized_share_multiplier", get("share_multiplier"))
    try:
        multiplier = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return multiplier if multiplier.is_finite() and multiplier > 0 else None


def action_blocks_adjustment(event: CorporateActionEvent | dict, scope: str) -> bool:
    get = event.get if isinstance(event, dict) else lambda key, default=None: getattr(event, key, default)
    kind = get("event_type")
    if scope == "unknown":
        return kind in {"bonus", "split", "rights", "demerger", "other"}
    if scope != "in_window":
        return False
    if kind in {"rights", "demerger", "other"}:
        return True
    return kind in {"bonus", "split"} and verified_action_multiplier(event) is None


