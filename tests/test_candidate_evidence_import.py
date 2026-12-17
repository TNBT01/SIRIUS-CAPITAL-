from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from scripts.import_candidate_financials import _period
from scripts.import_candidate_sessions import import_session


def test_march_stock_and_flow_periods_are_distinct():
    annual = {"concept": "net_profit", "period_end": "2026-03-31", "period_type": "annual"}
    balance = {"concept": "shareholders_equity", "period_end": "2026-03-31", "period_type": "point_in_time"}
    assert _period(annual) == (date(2025, 4, 1), date(2026, 3, 31), "annual")
    assert _period(balance) == (None, date(2026, 3, 31), "point_in_time")
    with pytest.raises(ValueError):
        _period({**annual, "period_type": "point_in_time"})


def test_overlap_volume_mismatch_blocks_any_write():
    overlap = SimpleNamespace(
        candle_date=date(2026, 11, 26), candle_timestamp=datetime(2026, 11, 25, 18, 30, tzinfo=timezone.utc),
        open=Decimal("10"), high=Decimal("12"), low=Decimal("9"), close=Decimal("11"), volume=Decimal("100"),
    )
    prices = {"open": "10", "high": "12", "low": "9", "close": "11"}
    pair = [{**prices, "date": "2026-11-26", "volume": "101"},
            {**prices, "date": "2026-11-27", "volume": "120"}]
    with pytest.raises(ValueError, match="overlap differs in volume"):
        import_session(None, None, target=date(2026, 11, 27), overlap=overlap, pair=pair,
                       source="yahoo", evidence="test", source_url="https://finance.yahoo.com")
