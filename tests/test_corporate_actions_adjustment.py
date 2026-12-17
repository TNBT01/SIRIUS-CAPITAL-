from datetime import date
from decimal import Decimal

import pytest

from app.core.errors import AdjustmentBlocked, DataValidationError
from app.schemas import Candle
from app.services.adjustment import build_adjusted_series
from app.services.corporate_actions import (
    normalize_action, action_scope, action_blocks_adjustment, effective_action_verification_state,
    verified_action_multiplier,
)


def candle(day, close, volume):
    return Candle(
        timestamp=f"{day}T00:00:00+05:30", candle_date=day,
        open=close, high=close, low=close, close=close, volume=volume,
    )


def action(event_type, day, ratio="1:1", name=None, details=None):
    return normalize_action({
        "name": name or event_type,
        "expiry_date": day,
        "ratio": ratio,
        "event_details": details or [{"name": "Ex date", "value": day}],
    })


def independently_verified(event):
    return event.model_copy(update={"verification_state": "verified"})


def test_reliance_1_to_1_bonus_adjusts_pre_ex_price_and_volume_and_links_event():
    event = action("Bonus", "28 Oct 2024", "1:1")
    assert event.verification_state == "needs_review"
    assert event.share_multiplier == Decimal("2")
    verified = independently_verified(event)
    pre = candle(date(2024, 10, 25), Decimal("200"), Decimal("500"))
    ex = candle(date(2024, 10, 28), Decimal("100"), Decimal("1000"))
    result = build_adjusted_series(
        [pre, ex], [{
            "id": 7, "event_fingerprint": verified.event_fingerprint, "event_type": verified.event_type,
            "source": "upstox", "independent_evidence_object_hash": "f" * 64,
            "ex_date": verified.ex_date, "verification_state": verified.verification_state,
            "normalized_share_multiplier": verified.share_multiplier,
            "ratio_convention": verified.ratio_convention, "evidence_object_hash": "e" * 64,
        }],
        from_date=date(2023, 7, 21), to_date=date(2024, 10, 29),
        source="upstox", instrument_key="NSE_EQ|INE002A01018", raw_series_input_hash="a" * 64,
    )
    before, after = result["payload"]["candles"]
    assert before["close"] == "100.00000000"
    assert before["volume"] == "1000.00000000"
    assert before["corporate_actions_applied"][0]["corporate_action_id"] == 7
    assert after["close"] == "100.00000000"
    assert after["volume"] == "1000.00000000"
    assert after["corporate_actions_applied"] == []


def test_cash_dividend_is_recorded_but_non_adjusting():
    event = action("Dividend", "28 Oct 2024", ratio=None, name="Dividend")
    assert event.event_type == "cash_dividend"
    assert event.verification_state == "not_applicable"
    assert action_scope(event, date(2023, 7, 21), date(2024, 10, 29), date(2024, 10, 25)) == "recorded_non_adjusting"
    result = build_adjusted_series(
        [candle(date(2024, 10, 25), Decimal("100"), Decimal("500"))], [{
            "id": 4, "event_fingerprint": event.event_fingerprint, "event_type": event.event_type,
            "ex_date": event.ex_date, "verification_state": event.verification_state,
            "evidence_object_hash": "e" * 64,
        }],
        from_date=date(2023, 7, 21), to_date=date(2024, 10, 29),
        source="upstox", instrument_key="NSE_EQ|INE002A01018", raw_series_input_hash="c" * 64,
    )
    assert result["payload"]["candles"][0]["close"] == "100.00000000"
    assert result["payload"]["candles"][0]["corporate_actions_applied"] == []


def test_legacy_upstox_verified_event_is_not_trusted_without_independent_review():
    event = independently_verified(action("Bonus", "28 Oct 2024"))
    row = {
        "source": "upstox", "event_type": "bonus", "ex_date": event.ex_date,
        "verification_state": "verified", "normalized_share_multiplier": event.share_multiplier,
        "ratio_convention": event.ratio_convention,
    }
    assert effective_action_verification_state(row) == "needs_review"
    assert verified_action_multiplier(row) is None
    assert action_blocks_adjustment(row, "in_window")
    with pytest.raises(AdjustmentBlocked):
        build_adjusted_series(
            [candle(date(2024, 10, 25), Decimal("100"), Decimal("500"))], [{
                **row, "event_fingerprint": event.event_fingerprint, "evidence_object_hash": "e" * 64,
            }],
            from_date=date(2023, 7, 21), to_date=date(2024, 10, 29),
            source="upstox", instrument_key="NSE_EQ|INE002A01018", raw_series_input_hash="d" * 64,
        )


def test_upstox_verified_event_with_independent_evidence_is_usable():
    row = {
        "source": "upstox", "event_type": "bonus", "verification_state": "verified",
        "independent_evidence_object_hash": "f" * 64,
        "normalized_share_multiplier": Decimal("2"), "ratio_convention": "verified 1:1 bonus",
    }
    assert effective_action_verification_state(row) == "verified"
    assert verified_action_multiplier(row) == Decimal("2")
    assert effective_action_verification_state({**row, "independent_evidence_object_hash": "bad"}) == "needs_review"


@pytest.mark.parametrize("kind", ["Bonus", "Split", "Rights", "Demerger", "Merger"])
def test_unresolved_in_window_price_action_blocks(kind):
    event = action(kind, "28 Oct 2024", ratio="unknown")
    scope = action_scope(event, date(2023, 7, 21), date(2024, 10, 29), date(2024, 10, 25))
    row = {
        "event_type": event.event_type,
        "verification_state": event.verification_state,
        "ex_date": event.ex_date,
    }
    assert scope == "in_window"
    assert action_blocks_adjustment(row, scope)
    with pytest.raises(AdjustmentBlocked):
        build_adjusted_series(
            [candle(date(2024, 10, 25), Decimal("100"), Decimal("500"))], [{
                "id": 9, "event_fingerprint": event.event_fingerprint, "event_type": event.event_type,
                "ex_date": event.ex_date, "verification_state": event.verification_state,
                "normalized_share_multiplier": event.share_multiplier,
                "ratio_convention": event.ratio_convention, "evidence_object_hash": "e" * 64,
            }],
            from_date=date(2023, 7, 21), to_date=date(2024, 10, 29),
            source="upstox", instrument_key="NSE_EQ|INE002A01018", raw_series_input_hash="d" * 64,
        )


def test_out_of_window_bonus_is_not_applied():
    event = action("Bonus", "28 Oct 2024", "1:1")
    result = build_adjusted_series(
        [candle(date(2024, 10, 25), Decimal("200"), Decimal("500"))], [{
            "id": 1, "event_fingerprint": event.event_fingerprint, "event_type": event.event_type,
            "ex_date": event.ex_date, "verification_state": event.verification_state,
            "normalized_share_multiplier": event.share_multiplier,
            "ratio_convention": event.ratio_convention, "evidence_object_hash": "e" * 64,
        }],
        from_date=date(2024, 10, 29), to_date=date(2024, 11, 1),
        source="upstox", instrument_key="NSE_EQ|INE002A01018", raw_series_input_hash="b" * 64,
    )
    assert result["payload"]["candles"][0]["close"] == "200.00000000"
    assert result["payload"]["candles"][0]["corporate_actions_applied"] == []


def test_verified_in_window_split_adjusts_pre_ex_candles():
    event = normalize_action({
        "name": "Split", "expiry_date": "28 Oct 2024", "ratio": "10:1",
        "event_details": [
            {"name": "Ex date", "value": "28 Oct 2024"},
            {"name": "Details", "value": "Face value from Rs. 10 to Rs. 1"},
        ],
    })
    assert event.verification_state == "needs_review"
    assert event.share_multiplier == Decimal("10")
    verified = independently_verified(event)
    result = build_adjusted_series(
        [candle(date(2024, 10, 25), Decimal("1000"), Decimal("50"))], [{
            "id": 11, "event_fingerprint": verified.event_fingerprint, "event_type": verified.event_type,
            "ex_date": verified.ex_date, "verification_state": verified.verification_state,
            "normalized_share_multiplier": verified.share_multiplier,
            "ratio_convention": verified.ratio_convention, "evidence_object_hash": "f" * 64,
        }],
        from_date=date(2023, 7, 21), to_date=date(2024, 10, 29),
        source="upstox", instrument_key="NSE_EQ|INE002A01018", raw_series_input_hash="a" * 64,
    )
    adjusted = result["payload"]["candles"][0]
    assert adjusted["close"] == "100.00000000"
    assert adjusted["volume"] == "500.00000000"
    assert adjusted["corporate_actions_applied"][0]["evidence_object_hash"] == "f" * 64


def test_bonus_applies_only_when_ratio_direction_is_explicit():
    event = normalize_action({
        "name": "Bonus", "expiry_date": "28 Oct 2024", "ratio": "2:1",
        "event_details": [
            {"name": "Ex date", "value": "28 Oct 2024"},
            {"name": "Details", "value": "2 bonus shares for every 1 existing share"},
        ],
    })
    assert event.verification_state == "needs_review"
    assert event.share_multiplier == Decimal("3")
    verified = independently_verified(event)
    result = build_adjusted_series(
        [candle(date(2024, 10, 25), Decimal("300"), Decimal("100"))], [{
            "id": 12, "event_fingerprint": verified.event_fingerprint, "event_type": verified.event_type,
            "ex_date": verified.ex_date, "verification_state": verified.verification_state,
            "normalized_share_multiplier": verified.share_multiplier,
            "ratio_convention": verified.ratio_convention, "evidence_object_hash": "f" * 64,
        }],
        from_date=date(2023, 7, 21), to_date=date(2024, 10, 29),
        source="upstox", instrument_key="NSE_EQ|INE002A01018", raw_series_input_hash="a" * 64,
    )
    adjusted = result["payload"]["candles"][0]
    assert adjusted["close"] == "100.00000000"
    assert adjusted["volume"] == "300.00000000"


def test_corrected_action_creates_a_distinct_adjusted_input_identity():
    raw = [candle(date(2024, 10, 25), Decimal("300"), Decimal("100"))]
    actions = [
        independently_verified(action("Bonus", "28 Oct 2024", "1:1")),
        independently_verified(normalize_action({
            "name": "Bonus", "expiry_date": "28 Oct 2024", "ratio": "2:1",
            "event_details": [
                {"name": "Ex date", "value": "28 Oct 2024"},
                {"name": "Details", "value": "2 bonus shares for every 1 existing share"},
            ],
        })),
    ]
    series = [build_adjusted_series(
        raw, [{
            "id": index, "event_fingerprint": event.event_fingerprint, "event_type": event.event_type,
            "ex_date": event.ex_date, "verification_state": event.verification_state,
            "normalized_share_multiplier": event.share_multiplier,
            "ratio_convention": event.ratio_convention, "evidence_object_hash": f"{index:x}" * 64,
        }],
        from_date=date(2023, 7, 21), to_date=date(2024, 10, 29),
        source="upstox", instrument_key="NSE_EQ|INE002A01018", raw_series_input_hash="a" * 64,
    )["payload"] for index, event in enumerate(actions, start=1)]
    assert series[0]["raw_candle_response_hash"] == series[1]["raw_candle_response_hash"]
    assert series[0]["raw_series_input_hash"] != series[1]["raw_series_input_hash"]
    assert series[0]["candles"][0]["close"] != series[1]["candles"][0]["close"]


def test_adjustment_rejects_malformed_raw_input_hash():
    with pytest.raises(DataValidationError, match="SHA-256"):
        build_adjusted_series(
            [candle(date(2024, 10, 25), Decimal("100"), Decimal("1"))], [],
            from_date=date(2023, 7, 21), to_date=date(2024, 10, 29),
            source="upstox", instrument_key="NSE_EQ|INE002A01018", raw_series_input_hash="not-a-hash",
        )

