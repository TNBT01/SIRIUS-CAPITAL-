from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.services.exchange_calendar import (
    expected_sessions, import_trading_calendar, latest_completed_session,
    seed_nse_2026_calendar,
)


IST = ZoneInfo("Asia/Kolkata")


def test_december_lookback_includes_previous_year_and_amended_sessions(db):
    from app.services.exchange_calendar import latest_sessions, seed_nse_calendars
    seed_nse_calendars(db)
    days = latest_sessions(db, exchange="NSE", segment="NSE_EQ", to_date=date(2026, 12, 1), count=250)
    assert len(days) == 250 and days[0].startswith("2025-")
    assert "2025-12-25" not in days and "2026-01-15" not in days
    assert "2026-02-01" in days and days[-1] == "2026-12-01"


def test_nse_2026_official_trading_calendar_matches_pilot_window_and_special_session(db):
    snapshot, created = seed_nse_2026_calendar(db)
    db.commit()
    assert created is True
    assert snapshot.calendar_type == "trading"
    assert snapshot.revision == 1

    result = expected_sessions(
        db, exchange="NSE", segment="NSE_EQ",
        from_date=date(2026, 5, 24), to_date=date(2026, 11, 23),
    )
    sessions = {date.fromisoformat(day) for day in result["session_dates"]}
    assert result["status"] == "verified"
    assert len(sessions) == 126
    assert date(2026, 11, 8) in sessions
    assert sessions.isdisjoint({
        date(2026, 5, 28), date(2026, 6, 26), date(2026, 9, 14),
        date(2026, 10, 2), date(2026, 10, 20), date(2026, 11, 10),
    })
    assert date(2026, 11, 24) not in snapshot.session_dates
    assert snapshot.special_sessions["2026-11-08"]["volume_comparable"] is False

    before_unknown_special_close = latest_completed_session(
        db, exchange="NSE", segment="NSE_EQ", now=datetime(2026, 11, 8, 23, 59, tzinfo=IST),
    )
    after_special_day = latest_completed_session(
        db, exchange="NSE", segment="NSE_EQ", now=datetime(2026, 11, 9, 9, 0, tzinfo=IST),
    )
    holiday_eve = latest_completed_session(
        db, exchange="NSE", segment="NSE_EQ", now=datetime(2026, 11, 24, 17, 30, tzinfo=IST),
    )
    assert before_unknown_special_close["session_date"] == "2026-11-06"
    assert after_special_day["session_date"] == "2026-11-08"
    assert holiday_eve["session_date"] == "2026-11-23"

    again, created_again = seed_nse_2026_calendar(db)
    assert (again.id, created_again) == (snapshot.id, False)


def test_calendar_import_is_immutable_revisioned_and_trading_only(db):
    original, created = import_trading_calendar(
        db, exchange="BSE", segment="BSE_EQ", calendar_year=2026,
        coverage_start=date(2026, 7, 1), coverage_end=date(2026, 7, 3),
        session_dates=[date(2026, 7, 1), date(2026, 7, 2)], source_ref="fixture:calendar-v1",
    )
    assert created and original.revision == 1
    duplicate, created_again = import_trading_calendar(
        db, exchange="BSE", segment="BSE_EQ", calendar_year=2026,
        coverage_start=date(2026, 7, 1), coverage_end=date(2026, 7, 3),
        session_dates=[date(2026, 7, 1), date(2026, 7, 2)], source_ref="fixture:calendar-v1",
    )
    assert duplicate.id == original.id and created_again is False
    amended, amended_created = import_trading_calendar(
        db, exchange="BSE", segment="BSE_EQ", calendar_year=2026,
        coverage_start=date(2026, 7, 1), coverage_end=date(2026, 7, 3),
        session_dates=[date(2026, 7, 1), date(2026, 7, 2), date(2026, 7, 3)],
        source_ref="fixture:calendar-v2",
    )
    assert amended_created and amended.revision == 2

    try:
        import_trading_calendar(
            db, exchange="NSE", segment="NSE_EQ", calendar_year=2026,
            coverage_start=date(2026, 7, 1), coverage_end=date(2026, 7, 3),
            session_dates=[date(2026, 7, 1)], source_ref="fixture:settlement",
            special_sessions={"2026-07-02": {"volume_comparable": False}},
        )
    except ValueError as exc:
        assert "special-session" in str(exc)
    else:
        raise AssertionError("special-session metadata without a trading session was accepted")
