from datetime import date
from decimal import Decimal

from app.schemas import Candle
from app.services.adjustment import build_adjusted_series
from app.services.corporate_actions import normalize_action
from app.services.validation import validate_adjusted_series


def test_non_event_return_breach_fails_and_market_cap_is_not_verifiable():
    raw = [
        Candle(timestamp="2024-01-01T00:00:00+05:30", candle_date=date(2024, 1, 1),
               open=100, high=100, low=100, close=100, volume=1),
        Candle(timestamp="2024-01-02T00:00:00+05:30", candle_date=date(2024, 1, 2),
               open=140, high=140, low=140, close=140, volume=1),
    ]
    adjusted = {
        "raw_series_input_hash": "a" * 64,
        "policy_hash": __import__("app.services.adjustment", fromlist=["POLICY_HASH"]).POLICY_HASH,
        "candles": [
            {"timestamp": row.timestamp.isoformat(), "candle_date": row.candle_date.isoformat(),
             "close": str(row.close), "volume": str(row.volume), "volume_adjustment_factor": "1",
             "corporate_actions_applied": []}
            for row in raw
        ],
    }
    result = validate_adjusted_series(raw, adjusted, [], replay_identical=True, known_bonus_ok=True)
    assert result.status == "failed"
    checks = {item.name: item for item in result.checks}
    assert checks["non_event_daily_return_within_35_percent"].status == "failed"
    assert checks["market_cap_continuity"].status == "not_verifiable"
    assert checks["market_cap_continuity"].blocking is False


def test_raw_input_hash_and_corporate_action_provenance_are_validated():
    event = normalize_action({
        "name": "Bonus", "expiry_date": "28 Oct 2024", "ratio": "1:1",
        "event_details": [{"name": "Ex date", "value": "28 Oct 2024"}],
    })
    event = event.model_copy(update={"verification_state": "verified"})
    action = {
        "id": 7, "event_fingerprint": event.event_fingerprint, "event_type": event.event_type,
        "ex_date": event.ex_date, "verification_state": event.verification_state,
        "normalized_share_multiplier": event.share_multiplier, "ratio_convention": event.ratio_convention,
        "raw_event": event.raw_event, "evidence_object_hash": "e" * 64,
    }
    raw = [
        Candle(timestamp="2024-10-25T00:00:00+05:30", candle_date=date(2024, 10, 25),
               open=200, high=200, low=200, close=200, volume=500),
        Candle(timestamp="2024-10-28T00:00:00+05:30", candle_date=date(2024, 10, 28),
               open=100, high=100, low=100, close=100, volume=1000),
    ]
    adjusted = build_adjusted_series(
        raw, [action], from_date=date(2023, 7, 21), to_date=date(2024, 10, 29),
        source="upstox", instrument_key="NSE_EQ|INE002A01018", raw_series_input_hash="a" * 64,
    )["payload"]
    result = validate_adjusted_series(raw, adjusted, [action], replay_identical=True, known_bonus_ok=True)
    checks = {item.name: item for item in result.checks}
    assert result.status == "passed"
    assert checks["corporate_action_source_provenance"].status == "passed"
    assert checks["raw_series_and_policy_event_linkage"].status == "passed"
    assert checks["adjusted_prices_match_split_bonus_multiplier"].status == "passed"

    adjusted["candles"][0]["close"] = "101"
    tampered_price = validate_adjusted_series(raw, adjusted, [action], replay_identical=True, known_bonus_ok=True)
    assert {item.name: item for item in tampered_price.checks}["adjusted_prices_match_split_bonus_multiplier"].status == "failed"
    adjusted["candles"][0]["close"] = "100.00000000"

    action["raw_event"] = {**event.raw_event, "ratio": "2:1"}
    tampered = validate_adjusted_series(raw, adjusted, [action], replay_identical=True, known_bonus_ok=True)
    assert {item.name: item for item in tampered.checks}["corporate_action_source_provenance"].status == "failed"

    adjusted["raw_series_input_hash"] = "invalid"
    bad_hash = validate_adjusted_series(raw, adjusted, [action], replay_identical=True, known_bonus_ok=True)
    assert {item.name: item for item in bad_hash.checks}["raw_series_and_policy_event_linkage"].status == "failed"


def test_unconfirmed_expected_bonus_blocks_adjusted_readiness():
    raw = [Candle(
        timestamp="2024-01-01T00:00:00+05:30", candle_date=date(2024, 1, 1),
        open=100, high=100, low=100, close=100, volume=10,
    )]
    adjusted = build_adjusted_series(
        raw, [], from_date=date(2023, 7, 21), to_date=date(2024, 1, 1),
        source="upstox", instrument_key="NSE_EQ|INE002A01018", raw_series_input_hash="a" * 64,
    )["payload"]
    result = validate_adjusted_series(raw, adjusted, [], replay_identical=True, known_bonus_ok=False)
    checks = {item.name: item for item in result.checks}
    assert result.status == "needs_review"
    assert checks["known_reliance_1_to_1_bonus_from_source_response"].status == "not_verifiable"
    assert checks["known_reliance_1_to_1_bonus_from_source_response"].blocking is True
