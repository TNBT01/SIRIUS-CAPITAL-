import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.config import get_settings
from app.core.errors import ProviderError
from app.models import FetchEvent, SourceRateLock


TRANSIENT_FAILURES = {"429", "transient_5xx", "transient_timeout", "transient_transport_error"}
BREAKER_VERSION = "internal_v1"


class PersistentPilotRateLimiter:
    # Conservative single-user budget below Upstox standard API limits.
    per_second = 1
    per_minute = 30
    per_30_minutes = 90

    def __init__(self):
        settings = get_settings()
        self.failure_threshold = settings.circuit_breaker_failure_threshold
        self.failure_window = timedelta(seconds=settings.circuit_breaker_window_seconds)
        self.cooldown = timedelta(seconds=settings.circuit_breaker_cooldown_seconds)
        self.probe_lease = timedelta(seconds=settings.circuit_breaker_probe_seconds)
        self.nse_request_lease = timedelta(seconds=settings.nse_request_lease_seconds)
        self._lock = asyncio.Lock()

    async def reserve(self, db, **event_fields) -> FetchEvent:
        source = event_fields.get("source")
        if source != "upstox":
            raise ValueError(f"No rate-limit policy is configured for source {source!r}")
        async with self._lock:
            while True:
                now = datetime.now(timezone.utc)
                state = _locked_source_state(db, source)
                rows = db.scalars(
                    select(FetchEvent.attempted_at).where(
                        FetchEvent.source == source,
                        FetchEvent.attempted_at >= now - timedelta(minutes=30),
                    )
                ).all()
                timestamps = [_aware(x) for x in rows]
                waits = []
                for window, limit in ((timedelta(seconds=1), self.per_second),
                                      (timedelta(minutes=1), self.per_minute),
                                      (timedelta(minutes=30), self.per_30_minutes)):
                    recent = [x for x in timestamps if x >= now - window]
                    if len(recent) >= limit:
                        waits.append((min(recent) + window - now).total_seconds() + 0.01)
                wait = max(waits, default=0)
                if wait <= 0:
                    blocked_until = _blocked_until(state, now)
                    if blocked_until:
                        _record_blocked(db, event_fields, now, blocked_until)
                        raise ProviderError("circuit_open", "Source circuit breaker is cooling down", retryable=True)
                    half_open_probe = state.breaker_open_until is not None
                    if half_open_probe:
                        state.breaker_probe_until = now + self.probe_lease
                    fields = dict(event_fields)
                    fields["classification_evidence"] = {
                        **(event_fields.get("classification_evidence") or {}),
                        "circuit_breaker_version": BREAKER_VERSION,
                        "half_open_probe": half_open_probe,
                    }
                    event = FetchEvent(**fields, outcome="started", attempted_at=now)
                    db.add(event)
                    db.commit()
                    db.refresh(event)
                    return event
                db.rollback()
                await asyncio.sleep(wait)

    def check_allowed(self, db, *, source: str, event_fields: dict) -> bool:
        """Reserve a source request with no provider-specific rate budget."""
        now = datetime.now(timezone.utc)
        state = _locked_source_state(db, source)
        blocked_until = _blocked_until(state, now)
        if blocked_until:
            _record_blocked(db, event_fields, now, blocked_until)
            raise ProviderError("circuit_open", "Source circuit breaker is cooling down", retryable=True)
        request_until = _aware(state.request_lease_until) if state.request_lease_until else None
        if source == "nse" and request_until and request_until > now:
            _record_blocked(db, event_fields, now, request_until, code="source_busy")
            raise ProviderError("source_busy", "Another bounded NSE request is in progress", retryable=True)
        half_open_probe = state.breaker_open_until is not None
        if half_open_probe:
            state.breaker_probe_until = now + self.probe_lease
        if source == "nse":
            state.request_lease_owner = event_fields["job_id"]
            state.request_lease_until = now + self.nse_request_lease
        db.commit()
        return half_open_probe

    def record_result(self, db, event: FetchEvent, *, success: bool, error_class: str | None = None) -> None:
        state = _locked_source_state(db, event.source)
        now = datetime.now(timezone.utc)
        if state.request_lease_owner == event.job_id:
            state.request_lease_owner = None
            state.request_lease_until = None
        is_probe = bool((event.classification_evidence or {}).get("half_open_probe"))
        if state.breaker_open_until is not None:
            if is_probe:
                if success:
                    _reset(state)
                else:
                    state.transient_failure_count = self.failure_threshold
                    state.failure_window_started_at = now
                    state.breaker_open_until = now + max(self.cooldown, _provider_wait(event, now))
                    state.breaker_probe_until = None
        elif success:
            _reset(state)
        elif error_class in TRANSIENT_FAILURES:
            started = _aware(state.failure_window_started_at) if state.failure_window_started_at else None
            if started is None or now - started > self.failure_window:
                state.transient_failure_count = 0
                state.failure_window_started_at = now
            state.transient_failure_count += 1
            if state.transient_failure_count >= self.failure_threshold:
                state.breaker_open_until = now + max(self.cooldown, _provider_wait(event, now))
                state.breaker_probe_until = None
        else:
            state.transient_failure_count = 0
            state.failure_window_started_at = None
        db.commit()


def _record_blocked(db, event_fields, now, blocked_until, *, code="circuit_open"):
    retry_after = max(0.0, (_aware(blocked_until) - now).total_seconds())
    evidence = {
        "circuit_breaker_version": BREAKER_VERSION,
        "retry_after_seconds": retry_after,
        "classification": code,
    }
    if code == "circuit_open":
        evidence["circuit_open_until"] = _aware(blocked_until).isoformat()
    fields = dict(event_fields)
    fields["classification_evidence"] = evidence
    db.add(FetchEvent(**fields, outcome="blocked", error_class=code,
                      attempted_at=now))
    db.commit()


def _blocked_until(state, now):
    opened_until = _aware(state.breaker_open_until) if state.breaker_open_until else None
    if opened_until is None:
        return None
    if opened_until > now:
        return opened_until
    probe_until = _aware(state.breaker_probe_until) if state.breaker_probe_until else None
    return probe_until if probe_until and probe_until > now else None


def _provider_wait(event, now):
    evidence = event.classification_evidence or {}
    headers = evidence.get("response_headers") or evidence.get("redacted_response_headers") or {}
    value = headers.get("retry-after")
    if not value:
        return timedelta(0)
    try:
        return timedelta(seconds=max(0.0, float(value)))
    except (TypeError, ValueError):
        try:
            parsed = parsedate_to_datetime(str(value))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return max(timedelta(0), parsed.astimezone(timezone.utc) - now)
        except (TypeError, ValueError, OverflowError):
            return timedelta(0)


def _reset(state):
    state.transient_failure_count = 0
    state.failure_window_started_at = None
    state.breaker_open_until = None
    state.breaker_probe_until = None


def _aware(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _locked_source_state(db, source):
    insert = postgresql_insert if db.bind.dialect.name == "postgresql" else sqlite_insert
    db.execute(insert(SourceRateLock).values(source=source, lock_version=0).on_conflict_do_update(
        index_elements=[SourceRateLock.source],
        set_={"lock_version": SourceRateLock.lock_version + 1},
    ))
    return db.scalar(select(SourceRateLock).where(SourceRateLock.source == source)
                     .with_for_update().execution_options(populate_existing=True))


def _lock_source_rate_window(db, source):
    _locked_source_state(db, source)
