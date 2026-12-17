import asyncio
import gzip
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote, urlencode

import httpx
from pydantic import ValidationError

from app.config import Settings, get_settings
from app.core.dates import IST
from app.core.errors import CredentialMissing, DataValidationError, ProviderError
from app.core.rate_limit import PersistentPilotRateLimiter
from app.schemas import Candle, CandleRequest, InstrumentRecord
from app.storage.object_store import LocalObjectStore, ObjectRef


INSTRUMENTS_URLS = {
    "NSE": "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz",
    "BSE": "https://assets.upstox.com/market-quote/instruments/exchange/BSE.json.gz",
}
INSTRUMENTS_URL = INSTRUMENTS_URLS["NSE"]
API_ROOT = "https://api.upstox.com"
CLASSIFIER_VERSION = "market-data-upstox-v1"
_ALLOWED_HEADERS = {
    "date", "retry-after", "content-type", "content-length",
    "x-request-id", "x-correlation-id", "x-reference-id", "x-trace-id",
    "x-upstox-request-id",
}


@dataclass(frozen=True)
class ProviderPayload:
    body: bytes
    object_ref: ObjectRef
    endpoint: str
    response_sha256: str


class UpstoxMarketDataAdapter:
    source = "upstox"
    adapter_family = "market_data"
    requires_token = True
    is_live = True

    def __init__(self, store: LocalObjectStore, settings: Settings | None = None, limiter=None, client_factory=None):
        self.store = store
        self.settings = settings or get_settings()
        self.limiter = limiter or _PILOT_LIMITER
        self.client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=30, follow_redirects=False))

    async def fetch_instrument_master(self, db, job_id: str, *, exchange="NSE") -> ProviderPayload:
        endpoint = INSTRUMENTS_URLS.get(exchange.strip().upper())
        if endpoint is None:
            raise DataValidationError("Upstox instrument master supports only NSE and BSE")
        return await self._get(db, job_id, "instrument_master", endpoint, authenticated=False)

    async def fetch_daily_candles(self, db, job_id: str, request: CandleRequest) -> ProviderPayload:
        encoded_key = quote(request.instrument_key, safe="")
        endpoint = (
            f"{API_ROOT}/v3/historical-candle/{encoded_key}/days/1/"
            f"{request.to_date.isoformat()}/{request.from_date.isoformat()}"
        )
        return await self._get(
            db, job_id, "historical_candles", endpoint, authenticated=True,
            requested_from=request.from_date, requested_to=request.to_date,
        )

    async def fetch_corporate_actions(self, db, job_id: str, isin: str) -> ProviderPayload:
        endpoint = f"{API_ROOT}/v2/fundamentals/{quote(isin, safe='')}/corporate-actions"
        return await self._get(db, job_id, "corporate_actions", endpoint, authenticated=True)

    async def fetch_income_statement(self, db, job_id: str, isin: str, *, accounting_basis: str,
                                     time_period: str = "quarterly") -> ProviderPayload:
        if accounting_basis not in {"standalone", "consolidated"}:
            raise DataValidationError("Income statement basis must be standalone or consolidated")
        if time_period not in {"quarterly", "yearly"}:
            raise DataValidationError("Income statement period must be quarterly or yearly")
        query = urlencode({"type": accounting_basis, "time_period": time_period, "fs": "true"})
        endpoint = f"{API_ROOT}/v2/fundamentals/{quote(isin, safe='')}/income-statement?{query}"
        return await self._get(db, job_id, "income_statement", endpoint, authenticated=True)

    async def fetch_company_profile(self, db, job_id: str, isin: str) -> ProviderPayload:
        endpoint = f"{API_ROOT}/v2/fundamentals/{quote(isin, safe='')}/profile"
        return await self._get(db, job_id, "company_profile", endpoint, authenticated=True)

    async def fetch_cash_flow(self, db, job_id: str, isin: str, *, accounting_basis: str) -> ProviderPayload:
        if accounting_basis not in {"standalone", "consolidated"}:
            raise DataValidationError("Cash flow basis must be standalone or consolidated")
        query = urlencode({"type": accounting_basis, "fs": "true"})
        endpoint = f"{API_ROOT}/v2/fundamentals/{quote(isin, safe='')}/cash-flow?{query}"
        return await self._get(db, job_id, "cash_flow", endpoint, authenticated=True)

    async def fetch_balance_sheet(self, db, job_id: str, isin: str, *, accounting_basis: str) -> ProviderPayload:
        if accounting_basis not in {"standalone", "consolidated"}:
            raise DataValidationError("Balance sheet basis must be standalone or consolidated")
        query = urlencode({"type": accounting_basis, "fs": "true"})
        endpoint = f"{API_ROOT}/v2/fundamentals/{quote(isin, safe='')}/balance-sheet?{query}"
        return await self._get(db, job_id, "balance_sheet", endpoint, authenticated=True)

    async def fetch_share_holdings(self, db, job_id: str, isin: str) -> ProviderPayload:
        endpoint = f"{API_ROOT}/v2/fundamentals/{quote(isin, safe='')}/share-holdings"
        return await self._get(db, job_id, "share_holdings", endpoint, authenticated=True)

    async def _get(self, db, job_id, operation, endpoint, *, authenticated, requested_from=None, requested_to=None):
        token = self.settings.upstox_access_token.get_secret_value() if self.settings.upstox_access_token else None
        if authenticated and not token:
            raise CredentialMissing("UPSTOX_ACCESS_TOKEN is not configured")
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            event = await self.limiter.reserve(
                db,
                job_id=job_id,
                source=self.source,
                adapter_family=self.adapter_family,
                operation=operation,
                endpoint=endpoint,
                requested_from_date=requested_from,
                requested_to_date=requested_to,
                attempt_no=attempt,
                egress_profile_id=self.settings.egress_profile_id,
                classification_evidence={},
            )
            started = datetime.now(timezone.utc)
            try:
                headers = {"Accept": "application/json"}
                if authenticated:
                    headers["Authorization"] = f"Bearer {token}"
                async with self.client_factory() as client:
                    response = await client.get(endpoint, headers=headers)
                body = response.content
                response_hash = hashlib.sha256(body).hexdigest()
                snippet_hash = hashlib.sha256(body[:2048]).hexdigest()
                safe_headers = redacted_response_headers(response.headers, token)
                reference_id = next((safe_headers[k] for k in ("x-reference-id", "x-request-id", "x-correlation-id", "x-upstox-request-id") if safe_headers.get(k)), None)
                evidence = {
                    "response_headers": safe_headers,
                    "response_sha256": response_hash,
                    "body_snippet_sha256": snippet_hash,
                    "reference_id": reference_id,
                    "egress_profile_id": self.settings.egress_profile_id,
                    "classifier_version": CLASSIFIER_VERSION,
                }
                event.http_status = response.status_code
                event.duration_ms = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
                event.response_sha256 = response_hash
                event.body_snippet_sha256 = snippet_hash
                event.classification_evidence = {**(event.classification_evidence or {}), **evidence}
                if token and token.encode("utf-8") in body:
                    event.error_class = "secret_echo_detected"
                    event.outcome = "failed"
                    self._record_result(db, event, success=False, error_class="secret_echo_detected")
                    raise ProviderError("secret_echo_detected", "Upstox response appeared to echo a credential and was not stored.")
                if 200 <= response.status_code < 300:
                    obj = self.store.put_bytes(body)
                    event.response_object_hash = obj.sha256
                    event.outcome = "success"
                    self._record_result(db, event, success=True)
                    return ProviderPayload(body, obj, endpoint, response_hash)

                error_class = classify_http_error(response.status_code, body)
                event.error_class = error_class
                event.outcome = "failed"
                self._record_result(db, event, success=False, error_class=error_class)

                if response.status_code == 429 and attempt < max_attempts:
                    delay = retry_after_seconds(safe_headers.get("retry-after"))
                    if delay is None:
                        delay = min(2 ** (attempt - 1), 5)
                    if delay <= 120:
                        await asyncio.sleep(delay)
                        continue
                    raise ProviderError("429", "Upstox rate limit requires a wait longer than the bounded retry window", retryable=True)
                if response.status_code >= 500 and attempt < max_attempts:
                    await asyncio.sleep(min(0.5 * (2 ** (attempt - 1)), 5))
                    continue
                raise ProviderError(error_class, f"Upstox request failed with HTTP {response.status_code}", retryable=error_class in {"429", "transient_5xx"})
            except httpx.TimeoutException as exc:
                event.outcome = "failed"
                event.error_class = "transient_timeout"
                event.duration_ms = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
                event.classification_evidence = {
                    **(event.classification_evidence or {}),
                    "egress_profile_id": self.settings.egress_profile_id,
                    "classifier_version": CLASSIFIER_VERSION,
                    "transport_error": "timeout",
                }
                self._record_result(db, event, success=False, error_class=event.error_class)
                if attempt < max_attempts:
                    await asyncio.sleep(min(0.5 * (2 ** (attempt - 1)), 5))
                    continue
                raise ProviderError("transient_timeout", "Upstox request timed out after bounded retries", retryable=True) from exc
            except httpx.RequestError as exc:
                event.outcome = "failed"
                event.error_class = "transient_transport_error"
                event.duration_ms = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
                event.classification_evidence = {
                    **(event.classification_evidence or {}),
                    "egress_profile_id": self.settings.egress_profile_id,
                    "classifier_version": CLASSIFIER_VERSION,
                    "transport_error": type(exc).__name__,
                }
                self._record_result(db, event, success=False, error_class=event.error_class)
                raise ProviderError("transient_transport_error", "Upstox connection failed", retryable=True) from exc
        raise ProviderError("retry_exhausted", "Upstox request retries exhausted", retryable=True)

    def _record_result(self, db, event, *, success: bool, error_class: str | None = None):
        record = getattr(self.limiter, "record_result", None)
        if record is None:
            db.commit()
        else:
            record(db, event, success=success, error_class=error_class)

    @staticmethod
    def parse_instrument_master(body: bytes, target_isin: str) -> list[InstrumentRecord]:
        try:
            decoded = gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body
            rows = json.loads(decoded)
        except (OSError, json.JSONDecodeError) as exc:
            raise DataValidationError("Upstox instrument master is not valid JSON/GZIP") from exc
        if not isinstance(rows, list):
            raise DataValidationError("Upstox instrument master is not a JSON list")
        return [InstrumentRecord.model_validate(row) for row in rows
                if isinstance(row, dict) and str(row.get("isin", "")).upper() == target_isin.upper()]

    @staticmethod
    def resolve_equity_listing(
        rows: list[InstrumentRecord], *, target_isin: str, exchange: str, segment: str,
        instrument_type: str | None = None,
    ) -> InstrumentRecord:
        target_isin = target_isin.strip().upper()
        exchange = exchange.strip().upper()
        segment = segment.strip().upper()
        if (exchange, segment) not in {("NSE", "NSE_EQ"), ("BSE", "BSE_EQ")}:
            raise DataValidationError("Upstox equity mapping requires the matching NSE_EQ or BSE_EQ segment")
        if instrument_type is not None:
            instrument_type = instrument_type.strip().upper()
        candidates = [
            row for row in rows
            if row.isin.upper() == target_isin
            and row.exchange.upper() == exchange
            and row.segment.upper() == segment
            and (instrument_type is None or row.instrument_type.upper() == instrument_type)
        ]
        if len(candidates) != 1:
            raise DataValidationError(
                f"ISIN/exchange/segment resolution found {len(candidates)} equity listings; expected exactly one"
            )
        return candidates[0]

    @staticmethod
    def parse_candles(body: bytes) -> list[Candle]:
        try:
            payload = json.loads(body)
            if payload.get("status") != "success":
                raise ValueError("response status is not success")
            raw_rows = payload["data"]["candles"]
            if not isinstance(raw_rows, list):
                raise ValueError("candles is not a list")
            candles = []
            for row in raw_rows:
                if not isinstance(row, list) or len(row) not in {6, 7}:
                    raise ValueError("candle tuple must contain 6 or 7 values")
                timestamp = datetime.fromisoformat(str(row[0]))
                if timestamp.tzinfo is None:
                    raise ValueError("candle timestamp has no timezone")
                candles.append(Candle(
                    timestamp=timestamp,
                    candle_date=timestamp.astimezone(IST).date(),
                    open=row[1], high=row[2], low=row[3], close=row[4],
                    volume=row[5], open_interest=row[6] if len(row) == 7 else None,
                ))
        except (KeyError, TypeError, ValueError, json.JSONDecodeError, ValidationError) as exc:
            raise DataValidationError("Upstox candle response has invalid shape or OHLCV data") from exc
        candles.sort(key=lambda item: item.timestamp)
        if len({item.timestamp for item in candles}) != len(candles):
            raise DataValidationError("Upstox returned duplicate candle timestamps")
        return candles


def redacted_response_headers(headers, token: str | None = None) -> dict[str, str]:
    safe = {}
    for key, value in headers.items():
        lowered = key.lower()
        if lowered not in _ALLOWED_HEADERS:
            continue
        clean = str(value).strip()[:256]
        if token:
            clean = clean.replace(token, "[REDACTED]")
        safe[lowered] = clean
    return safe

def classify_http_error(status: int, body: bytes) -> str:
    if status == 401:
        return "401"
    if status == 403:
        text = body[:2048].decode("utf-8", errors="ignore").casefold()
        if re.search(r"\b(ip reputation|ip address reputation)\b", text):
            return "403-IP-reputation"
        if re.search(r"\b(asn|autonomous system number)\b", text):
            return "403-ASN"
        return "403-unclassified"
    if status == 429:
        return "429"
    if status >= 500:
        return "transient_5xx"
    return f"http_{status}"


def retry_after_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return max(0.0, (parsed - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


_PILOT_LIMITER = PersistentPilotRateLimiter()






