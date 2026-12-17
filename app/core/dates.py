from datetime import date, datetime, timedelta, timezone


IST = timezone(timedelta(hours=5, minutes=30), "Asia/Kolkata")
PHASE0_FROM_DATE = date(2023, 7, 21)


def last_weekday_before(now: datetime) -> date:
    if now.tzinfo is None:
        raise ValueError("run time must be timezone-aware")
    candidate = now.astimezone(IST).date() - timedelta(days=1)
    while candidate.weekday() >= 5:
        candidate -= timedelta(days=1)
    return candidate
