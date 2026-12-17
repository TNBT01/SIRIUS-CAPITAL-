"""Versioned, evidence-linked exchange trading calendars."""

import hashlib
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select, func

from app.models import ExchangeTradingCalendar


INDIA = ZoneInfo("Asia/Kolkata")


def import_trading_calendar(
    db, *, exchange: str, segment: str, calendar_year: int, coverage_start: date,
    coverage_end: date, session_dates: list[date], source_ref: str,
    source_published_on: date | None = None, special_sessions: dict | None = None,
):
    """Persist an immutable snapshot; changed schedules become a new revision."""
    if exchange not in {"NSE", "BSE"} or not segment.strip():
        raise ValueError("calendar requires a supported exchange and non-empty segment")
    if coverage_start > coverage_end or coverage_start.year != calendar_year or coverage_end.year != calendar_year:
        raise ValueError("calendar coverage must be an ordered range within its calendar year")
    if not source_ref.strip():
        raise ValueError("calendar source reference is required")
    dates = [item if isinstance(item, date) else date.fromisoformat(item) for item in session_dates]
    if not dates or dates != sorted(set(dates)):
        raise ValueError("trading sessions must be non-empty, unique and chronologically ordered")
    if any(day < coverage_start or day > coverage_end for day in dates):
        raise ValueError("trading session falls outside declared calendar coverage")
    specials = special_sessions or {}
    for day_text, details in specials.items():
        day = date.fromisoformat(day_text)
        if day not in dates or not isinstance(details, dict):
            raise ValueError("special-session details must identify a trading date")
        if details.get("volume_comparable") not in {True, False}:
            raise ValueError("special-session volume comparability must be explicit")
        close = details.get("session_close_time")
        if close is not None:
            time.fromisoformat(close)
    payload = {
        "calendar_type": "trading", "exchange": exchange, "segment": segment,
        "calendar_year": calendar_year, "coverage_start": coverage_start.isoformat(),
        "coverage_end": coverage_end.isoformat(), "session_dates": [d.isoformat() for d in dates],
        "special_sessions": specials, "source_ref": source_ref,
        "source_published_on": source_published_on.isoformat() if source_published_on else None,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    existing = db.scalar(select(ExchangeTradingCalendar).where(
        ExchangeTradingCalendar.exchange == exchange,
        ExchangeTradingCalendar.segment == segment,
        ExchangeTradingCalendar.calendar_year == calendar_year,
        ExchangeTradingCalendar.schedule_sha256 == digest,
    ))
    if existing:
        return existing, False
    revision = (db.scalar(select(func.max(ExchangeTradingCalendar.revision)).where(
        ExchangeTradingCalendar.exchange == exchange,
        ExchangeTradingCalendar.segment == segment,
        ExchangeTradingCalendar.calendar_year == calendar_year,
    )) or 0) + 1
    row = ExchangeTradingCalendar(
        exchange=exchange, segment=segment, calendar_year=calendar_year, revision=revision,
        calendar_type="trading", coverage_start=coverage_start, coverage_end=coverage_end,
        session_dates=payload["session_dates"], special_sessions=specials,
        source_ref=source_ref, source_published_on=source_published_on, schedule_sha256=digest,
    )
    db.add(row)
    db.flush()
    return row, True


def seed_nse_2026_calendar(db, path: Path | None = None):
    path = path or Path(__file__).resolve().parents[2] / "data/imports/nse/calendars/NSE_CM_2026_v1.json"
    return _seed_calendar_manifest(db, path)


def seed_nse_calendars(db):
    directory = Path(__file__).resolve().parents[2] / "data/imports/nse/calendars"
    _seed_calendar_manifest(db, directory / "NSE_CM_2025_Nov_Dec.json")
    seed_nse_2026_calendar(db)


def _seed_calendar_manifest(db, path):
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("calendar_type") != "trading":
        raise ValueError("only exchange trading calendars are accepted; settlement calendars are separate")
    start = date.fromisoformat(manifest["coverage_start"])
    end = date.fromisoformat(manifest["coverage_end"])
    closed = {date.fromisoformat(day) for day in manifest["closed_trading_dates"]}
    sessions = []
    cursor = start
    weekdays = set(manifest["weekdays"])
    while cursor <= end:
        if cursor.weekday() in weekdays and cursor not in closed:
            sessions.append(cursor)
        cursor += timedelta(days=1)
    specials = manifest.get("special_sessions", {})
    for day in specials:
        sessions.append(date.fromisoformat(day))
    sessions.sort()
    return import_trading_calendar(
        db, exchange=manifest["exchange"], segment=manifest["segment"],
        calendar_year=manifest["calendar_year"], coverage_start=start, coverage_end=end,
        session_dates=sessions, source_ref=manifest["source_ref"],
        source_published_on=date.fromisoformat(manifest["source_published_on"]),
        special_sessions=specials,
    )


def expected_sessions(db, *, exchange: str, segment: str, from_date: date, to_date: date):
    if from_date > to_date:
        raise ValueError("from_date must not be after to_date")
    rows = []
    for year in range(from_date.year, to_date.year + 1):
        row = db.scalar(select(ExchangeTradingCalendar).where(
            ExchangeTradingCalendar.exchange == exchange,
            ExchangeTradingCalendar.segment == segment,
            ExchangeTradingCalendar.calendar_year == year,
        ).order_by(ExchangeTradingCalendar.revision.desc()).limit(1))
        if row is None or row.coverage_start > max(from_date, date(year, 1, 1)) \
                or row.coverage_end < min(to_date, date(year, 12, 31)):
            return {"status": "unavailable", "session_dates": [], "calendar_versions": []}
        rows.append(row)
    sessions = sorted({day for row in rows for day in row.session_dates
                       if from_date.isoformat() <= day <= to_date.isoformat()})
    return {
        "status": "verified", "session_dates": sessions,
        "calendar_versions": [{"year": row.calendar_year, "revision": row.revision,
                               "sha256": row.schedule_sha256} for row in rows],
    }


def latest_sessions(db, *, exchange: str, segment: str, to_date: date, count: int):
    rows = db.scalars(select(ExchangeTradingCalendar).where(
        ExchangeTradingCalendar.exchange == exchange,
        ExchangeTradingCalendar.segment == segment,
        ExchangeTradingCalendar.calendar_year <= to_date.year,
    ).order_by(ExchangeTradingCalendar.calendar_year, ExchangeTradingCalendar.revision)).all()
    latest_by_year = {}
    for row in rows:
        latest_by_year[row.calendar_year] = row
    dates = sorted({day for row in latest_by_year.values() for day in row.session_dates
                    if day <= to_date.isoformat()})
    return dates[-count:]


def latest_completed_session(db, *, exchange: str, segment: str, now: datetime | None = None):
    now = now or datetime.now(INDIA)
    if now.tzinfo is None:
        raise ValueError("latest-session timestamp must be timezone-aware")
    local_now = now.astimezone(INDIA)
    rows = db.scalars(select(ExchangeTradingCalendar).where(
        ExchangeTradingCalendar.exchange == exchange,
        ExchangeTradingCalendar.segment == segment,
        ExchangeTradingCalendar.calendar_year <= local_now.date().year,
    ).order_by(ExchangeTradingCalendar.calendar_year, ExchangeTradingCalendar.revision)).all()
    latest_by_year = {}
    for row in rows:
        latest_by_year[row.calendar_year] = row
    candidates = []
    for row in latest_by_year.values():
        for day_text in row.session_dates:
            day = date.fromisoformat(day_text)
            if day > local_now.date():
                continue
            special = row.special_sessions.get(day_text)
            if day == local_now.date():
                close_text = special.get("session_close_time") if special else "15:30"
                if close_text is None or local_now.timetz().replace(tzinfo=None) < time.fromisoformat(close_text):
                    continue
            candidates.append((day, row))
    if not candidates:
        return {"status": "unavailable", "session_date": None, "calendar_revision": None}
    day, row = max(candidates, key=lambda item: item[0])
    return {"status": "verified", "session_date": day.isoformat(),
            "calendar_revision": row.revision, "calendar_sha256": row.schedule_sha256}


def next_trading_session(db, *, exchange: str, segment: str, after: date):
    rows = db.scalars(select(ExchangeTradingCalendar).where(
        ExchangeTradingCalendar.exchange == exchange,
        ExchangeTradingCalendar.segment == segment,
        ExchangeTradingCalendar.calendar_year >= after.year,
    ).order_by(ExchangeTradingCalendar.calendar_year, ExchangeTradingCalendar.revision)).all()
    latest_by_year = {}
    for row in rows:
        latest_by_year[row.calendar_year] = row
    candidates = [date.fromisoformat(value) for row in latest_by_year.values()
                  for value in row.session_dates if value > after.isoformat()]
    return min(candidates).isoformat() if candidates else None
