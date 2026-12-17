import gzip
import json

import pytest

from app.core.errors import DataValidationError
from app.adapters.upstox import UpstoxMarketDataAdapter
from app.schemas import Candle, InstrumentRecord


ISIN = "INE002A01018"
RELIANCE = {
    "isin": ISIN,
    "exchange": "NSE",
    "segment": "NSE_EQ",
    "instrument_type": "EQ",
    "instrument_key": "NSE_EQ|INE002A01018",
    "trading_symbol": "RELIANCE",
    "name": "RELIANCE INDUSTRIES LTD",
}


def test_instrument_master_parses_gzip_and_resolves_by_isin_first():
    body = gzip.compress(json.dumps([{"isin": "OTHER", "exchange": "NSE"}, RELIANCE]).encode())
    matches = UpstoxMarketDataAdapter.parse_instrument_master(body, ISIN)
    assert len(matches) == 1
    assert UpstoxMarketDataAdapter.resolve_equity_listing(
        matches, target_isin=ISIN, exchange="NSE", segment="NSE_EQ",
    ).instrument_key == RELIANCE["instrument_key"]


def test_instrument_resolution_rejects_ambiguous_isin():
    records = UpstoxMarketDataAdapter.parse_instrument_master(
        json.dumps([RELIANCE, RELIANCE]).encode(), ISIN
    )
    with pytest.raises(DataValidationError, match="exactly one"):
        UpstoxMarketDataAdapter.resolve_equity_listing(
            records, target_isin=ISIN, exchange="NSE", segment="NSE_EQ",
        )


def test_instrument_resolution_supports_target_isin_and_exchange_mapping():
    from app.adapters.upstox import UpstoxMarketDataAdapter

    bse = {
        **RELIANCE, "exchange": "BSE", "segment": "BSE_EQ", "instrument_type": "A",
        "instrument_key": "BSE_EQ|INE002A01018",
    }
    wrong_isin = {**bse, "isin": "INE999A01010", "instrument_key": "BSE_EQ|INE999A01010"}
    other_segment = {**bse, "segment": "BSE_FO", "instrument_key": "BSE_FO|INE002A01018"}
    resolved = UpstoxMarketDataAdapter.resolve_equity_listing(
        [InstrumentRecord.model_validate(row) for row in (wrong_isin, other_segment, bse)],
        target_isin="ine002a01018", exchange="bse", segment="bse_eq",
    )

    assert resolved.instrument_key == bse["instrument_key"]


def test_candles_are_typed_sorted_and_validated():
    body = json.dumps({"status": "success", "data": {"candles": [
        ["2024-10-28T00:00:00+05:30", 100, 102, 99, 101, 1000, 0],
        ["2024-10-25T00:00:00+05:30", 200, 202, 198, 200, 500, 0],
    ]}}).encode()
    candles = UpstoxMarketDataAdapter.parse_candles(body)
    assert [c.candle_date.isoformat() for c in candles] == ["2024-10-25", "2024-10-28"]
    assert isinstance(candles[0], Candle)


@pytest.mark.parametrize("row", [
    ["2024-10-25T00:00:00+05:30", 200, 198, 199, 200, 5, 0],
    ["2024-10-25T00:00:00+05:30", 200, 202, 198, 200, -1, 0],
])
def test_candle_invalid_ohlc_or_volume_is_rejected(row):
    body = json.dumps({"status": "success", "data": {"candles": [row]}}).encode()
    with pytest.raises(DataValidationError):
        UpstoxMarketDataAdapter.parse_candles(body)


def test_403_market_data_classification_requires_explicit_ip_or_asn_evidence():
    from app.adapters.upstox import classify_http_error

    assert classify_http_error(403, b"") == "403-unclassified"
    assert classify_http_error(403, b"IP reputation denied") == "403-IP-reputation"
    assert classify_http_error(403, b"blocked by ASN policy") == "403-ASN"
    assert classify_http_error(403, b"CAPTCHA challenge") == "403-unclassified"


def test_bounded_pilot_rate_windows_are_below_upstox_standard_limits():
    from app.core.rate_limit import PersistentPilotRateLimiter

    assert PersistentPilotRateLimiter.per_second <= 50
    assert PersistentPilotRateLimiter.per_minute <= 500
    assert PersistentPilotRateLimiter.per_30_minutes <= 2000
