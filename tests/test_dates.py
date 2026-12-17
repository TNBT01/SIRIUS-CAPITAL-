from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app.core.dates import PHASE0_FROM_DATE, last_weekday_before


def test_phase0_from_date_is_fixed():
    assert PHASE0_FROM_DATE.isoformat() == "2023-07-21"


@pytest.mark.parametrize(("now", "expected"), [
    ("2026-11-17T12:00:00+05:30", "2026-11-16"),  # Tuesday -> Monday
    ("2026-11-16T12:00:00+05:30", "2026-11-13"),  # Monday -> Friday
    ("2026-11-15T12:00:00+05:30", "2026-11-13"),  # Sunday -> Friday
    ("2026-11-14T12:00:00+05:30", "2026-11-13"),  # Saturday -> Friday
    ("2026-11-17T18:50:00+00:00", "2026-11-17"),  # UTC date is Tuesday; IST date is Wednesday
])
def test_last_weekday_before_uses_ist(now, expected):
    assert last_weekday_before(datetime.fromisoformat(now)).isoformat() == expected


def test_naive_run_time_is_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        last_weekday_before(datetime(2026, 11, 17))

