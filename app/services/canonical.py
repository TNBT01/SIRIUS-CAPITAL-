import json
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from typing import Any


def _json_default(value: Any):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    raise TypeError(f"Cannot encode {type(value).__name__} as canonical JSON")


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False, default=_json_default).encode("utf-8")


def stable_json_value(value: Any) -> Any:
    """Return a JSON value with recursively sorted object keys.

    PostgreSQL JSONB does not preserve insertion order. Sorting response keys
    makes first-run and persisted idempotent API responses serialize identically.
    """
    if isinstance(value, dict):
        return {key: stable_json_value(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [stable_json_value(item) for item in value]
    return value


def digest_bytes(value: bytes) -> str:
    return sha256(value).hexdigest()
