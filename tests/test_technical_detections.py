from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models import Company, TechnicalPatternResult
from app.services.technical_detections import (
    _swing_points, _valid_completed_legs, evaluate_daily_patterns, load_rulebook, persist_daily_patterns,
)


def _bar(index, open_, high, low, close, volume=500):
    day = date(2026, 1, 1) + timedelta(days=index)
    return {"date": day, "candle_timestamp": datetime.combine(day, datetime.min.time(), timezone.utc),
            "open": open_, "high": high, "low": low, "close": close, "volume": volume,
            "source": "fixture", "series_hash": "fixture-series"}


def vcp_bars(*, breakout=False, shelf=False, breakout_volume=1000):
    bars = [_bar(i, 59.5 + 2 * i, 60.5 + 2 * i, 59 + 2 * i, 60 + 2 * i, 1000)
            for i in range(20)]
    shaped = {
        20: (99, 100, 98, 99.5),
        21: (95, 96, 92, 94), 22: (88, 90, 84, 87), 23: (82, 85, 80, 82),
        24: (88, 90, 86, 88), 25: (94, 96, 92, 94), 26: (97, 98, 96, 97.5),
    }
    if shelf:
        shaped.update({
            27: (97, 97.4, 96.7, 97.1), 28: (97, 97.3, 96.5, 97),
            29: (96.9, 97.4, 96.4, 97.1), 30: (96.8, 97.3, 96.3, 96.9),
            31: (97, 97.4, 96.5, 97.1), 32: (97, 97.3, 96.6, 97),
            33: (97, 97.4, 96.5, 97.1), 34: (97, 97.3, 96.6, 97),
            35: (97, 97.4, 96.7, 97.1), 36: (97, 97.4, 96.5, 97),
            37: (97, 97.5, 96.4, 97.2), 38: (96.9, 97.3, 96.3, 96.9),
            39: (97, 97.4, 96.5, 97.1), 40: (97, 97.3, 96.6, 97.1),
        })
    else:
        shaped.update({
            27: (96, 97, 95, 96), 28: (95, 96, 94.5, 95),
            29: (95, 95.7, 94.3, 94.7), 30: (95, 95.5, 94, 95),
            31: (95.5, 96, 95, 95.5), 32: (96.5, 97, 96, 96.5),
            33: (97, 97.3, 96.5, 97), 34: (97.1, 97.5, 97, 97.2),
            35: (99, 100, 99, 99.4), 36: (99, 99.8, 98, 99),
            37: (98.7, 99.6, 97.5, 98.5), 38: (97.8, 99.4, 96.5, 97.5),
            39: (96.8, 99.2, 95.7, 96.5), 40: (95.8, 99, 94.9, 95.5),
        })
    bars.extend(_bar(i, *values, 500) for i, values in sorted(shaped.items()))
    if breakout:
        bars.append(_bar(41, 100, 102, 99, 101, breakout_volume))
    return bars


def flag_bars(*, breakout=False, descending=False, breakout_volume=2000):
    bars = [_bar(i, 89.5, 91, 89, 90, 1000) for i in range(8)]
    bars.extend([
        _bar(8, 88, 89, 87, 88, 1000), _bar(9, 84, 85, 82, 84, 1000), _bar(10, 81, 82, 80, 81, 1000),
        _bar(11, 85, 86, 84, 85, 1000), _bar(12, 89, 90, 88, 89, 1000), _bar(13, 93, 94, 92, 93, 1000),
        _bar(14, 97, 98, 96, 97, 1000), _bar(15, 99, 100, 98, 99, 1000),
    ])
    for offset in range(6):
        top = 99.8 - (offset * 0.08 if descending else 0)
        bottom = 96 - offset * 0.08 if descending else 96
        close = 97.7 - (offset * 0.04 if descending else 0)
        bars.append(_bar(16 + offset, close - .2, top, bottom, close, 500))
    if breakout:
        bars.append(_bar(22, 101, 102, 100, 101.5, breakout_volume))
    return bars


def _by_pattern(results, pattern, variant=None):
    return next(item for item in results if item["pattern"] == pattern and item["variant"] == variant)


def test_rulebooks_are_hashed_and_keep_weekly_and_production_disabled():
    for name in ("VCP", "BULL_FLAG"):
        spec, digest = load_rulebook(name)
        assert spec["version"] == "1.0-research"
        assert len(digest) == 64
        assert spec["production_qualification_enabled"] is False
        assert spec["implementation_contract"]["weekly_detector_enabled"] is False


def test_swing_ties_keep_earliest_extreme_and_same_bar_high_low_is_discarded():
    bars = [_bar(i, 10, 11, 9, 10) for i in range(7)]
    bars[2]["high"] = bars[4]["high"] = 12
    bars[3]["low"] = 8
    points = _swing_points(bars, 2, 2)
    assert points == [{"kind": "high", "index": 2, "price": 12}, {"kind": "low", "index": 3, "price": 8}]
    bars[3]["high"] = 13
    assert all(point["index"] != 3 for point in _swing_points(bars, 2, 2))


def test_vcp_variants_detect_geometry_and_confirmed_breakout_without_lookahead():
    formed = evaluate_daily_patterns(vcp_bars(), readiness_approved=True)
    assert _by_pattern(formed, "VCP", "horizontal_resistance")["state"] in {"FORMING", "NEAR_PIVOT"}
    assert _by_pattern(formed, "VCP", "lower_local_pivot")["state"] in {"FORMING", "NEAR_PIVOT"}

    breakout = evaluate_daily_patterns(vcp_bars(breakout=True, breakout_volume=750), readiness_approved=True)
    result = _by_pattern(breakout, "VCP", "horizontal_resistance")
    assert result["state"] == "BREAKOUT_VOLUME_CONFIRMED"
    assert result["evidence"]["geometry"]["geometry_as_of"] == vcp_bars()[-1]["date"].isoformat()
    assert result["pivot_known_at"].date() == vcp_bars()[37]["date"]
    assert "shelf" not in result["evidence"]["geometry"]
    assert result["evidence"]["breakout"]["volume"]["ratio"] == 1.5


def test_research_preview_runs_approved_vcp_rules_without_marking_series_verified():
    rows = vcp_bars()
    blocked = evaluate_daily_patterns(rows, readiness_approved=False, patterns={"VCP"})
    verified = evaluate_daily_patterns(rows, readiness_approved=True, patterns={"VCP"})
    preview = evaluate_daily_patterns(
        rows, readiness_approved=False, research_preview=True, patterns={"VCP"},
        block_reasons=["price_basis_unverified"],
    )
    assert all(item["state"] == "DATA_BLOCKED" for item in blocked)
    assert [(item["variant"], item["state"]) for item in preview] == [
        (item["variant"], item["state"]) for item in verified
    ]
    assert all(item["evidence"]["verification_blockers"] == ["price_basis_unverified"] for item in preview)
    assert all(item["production_qualification_enabled"] is False for item in preview)
    with pytest.raises(ValueError, match="approved daily detectors"):
        evaluate_daily_patterns(rows, readiness_approved=False, patterns=set())
    with pytest.raises(ValueError, match="separate modes"):
        evaluate_daily_patterns(rows, readiness_approved=True, research_preview=True, patterns={"VCP"})


def test_vcp_final_shelf_is_recognized_once_and_volume_failure_keeps_price_confirmation():
    long_shelf = vcp_bars(shelf=True)
    shelf = evaluate_daily_patterns(long_shelf[:36], readiness_approved=True)
    skipped = _by_pattern(evaluate_daily_patterns(long_shelf, readiness_approved=True), "VCP", "horizontal_resistance")
    assert skipped["state"] == "NO_PATTERN"
    result = _by_pattern(shelf, "VCP", "horizontal_resistance")
    assert result["state"] in {"FORMING", "NEAR_PIVOT"}
    assert result["evidence"]["geometry"]["shelf"]["depth"] <= .05

    breakout = evaluate_daily_patterns(vcp_bars(breakout=True, breakout_volume=500), readiness_approved=True)
    result = _by_pattern(breakout, "VCP", "horizontal_resistance")
    assert result["state"] == "BREAKOUT_PRICE_CONFIRMED"
    assert result["evidence"]["breakout"]["volume"]["status"] == "failed"

    dry_up_failure = vcp_bars(breakout=True)
    for bar in dry_up_failure[26:36]:
        bar["volume"] = 1000
    result = _by_pattern(evaluate_daily_patterns(dry_up_failure, readiness_approved=True),
                         "VCP", "horizontal_resistance")
    assert result["state"] == "BREAKOUT_PRICE_CONFIRMED"
    assert result["evidence"]["breakout"]["dry_up"]["status"] == "failed"


def test_vcp_contraction_boundaries_are_inclusive():
    params = load_rulebook("VCP")[0]["daily_parameters"]
    legs = [{"depth": params["initial_depth_min_fraction"], "recovery": params["recovery_min_fraction"]},
            {"depth": params["initial_depth_min_fraction"] * params["next_depth_to_previous_max_ratio"],
             "recovery": params["recovery_min_fraction"]}]
    assert _valid_completed_legs(legs, params) == []


def test_vcp_rejects_shallow_initial_contraction_and_missing_recovery_history():
    shallow = vcp_bars()
    shallow[22].update({"open": 91, "high": 93, "low": 90, "close": 91})
    shallow[23].update({"open": 91, "high": 93, "low": 90, "close": 91})
    shallow[24].update({"open": 91, "high": 93, "low": 90, "close": 91})
    results = evaluate_daily_patterns(shallow, readiness_approved=True)
    assert all(_by_pattern(results, "VCP", variant)["state"] == "NO_PATTERN"
               for variant in ("horizontal_resistance", "lower_local_pivot"))
    short = evaluate_daily_patterns(vcp_bars()[:25], readiness_approved=True)
    assert all(_by_pattern(short, "VCP", variant)["state"] == "NO_PATTERN"
               for variant in ("horizontal_resistance", "lower_local_pivot"))


def test_horizontal_and_descending_bull_flags_are_distinct_and_causal():
    horizontal = evaluate_daily_patterns(flag_bars(breakout=True, breakout_volume=1500), readiness_approved=True)
    horizontal_result = _by_pattern(horizontal, "BULL_FLAG", "horizontal_rectangle")
    assert horizontal_result["state"] == "BREAKOUT_VOLUME_CONFIRMED"
    assert horizontal_result["evidence"]["breakout"]["volume"]["ratio"] == 1.5
    assert horizontal_result["evidence"]["geometry"]["variant"] == "horizontal_rectangle"
    assert horizontal_result["evidence"]["geometry"]["geometry_as_of"] == flag_bars()[-1]["date"].isoformat()

    descending = evaluate_daily_patterns(flag_bars(descending=True), readiness_approved=True)
    descending_result = _by_pattern(descending, "BULL_FLAG", "mild_descending_channel")
    assert descending_result["state"] in {"FORMING", "NEAR_PIVOT"}
    assert descending_result["evidence"]["geometry"]["variant"] == "mild_descending_channel"


def test_three_bar_flag_is_forming_and_wedge_geometry_is_rejected():
    three_bar = evaluate_daily_patterns(flag_bars()[:19], readiness_approved=True)
    result = _by_pattern(three_bar, "BULL_FLAG", "horizontal_rectangle")
    assert result["state"] == "FORMING"
    assert result["evidence"]["geometry"]["flag_bars"] == 3

    wedge = flag_bars()
    for index in range(16, 22):
        offset = index - 16
        wedge[index]["high"] = 99.4 + .02 * offset
        wedge[index]["low"] = 96 - .08 * offset
        wedge[index]["close"] = 97.5 - .01 * offset
    rejected = _by_pattern(evaluate_daily_patterns(wedge, readiness_approved=True), "BULL_FLAG")
    assert rejected["state"] == "NO_PATTERN"
    assert "flag_channel_is_wedge_or_pennant" in rejected["evidence"]["rejection_reasons"]


def test_unready_series_and_incomplete_or_invalid_bars_are_blocked_before_geometry():
    bars = vcp_bars()
    blocked = evaluate_daily_patterns(bars, readiness_approved=False,
                                      block_reasons=["unverified_adjustment_basis"])
    assert all(item["state"] == "DATA_BLOCKED" for item in blocked)
    assert all(item["evidence"]["geometry_evaluated"] is False for item in blocked)
    assert all("unverified_adjustment_basis" in item["evidence"]["readiness_block_reasons"]
               for item in blocked)

    duplicate = evaluate_daily_patterns([bars[0], bars[0]], readiness_approved=True)
    assert all(item["state"] == "DATA_BLOCKED" for item in duplicate)
    assert any("duplicate_or_nonchronological_candle_dates" in item["evidence"]["input_validation_reasons"]
               for item in duplicate)


def test_pattern_persistence_is_idempotent_and_keeps_labels_separate(db):
    isin = "INE000A01000"
    db.add(Company(isin=isin, legal_name="Fixture Company"))
    db.flush()
    kwargs = {"company_isin": isin, "rows": vcp_bars(), "readiness_approved": True}
    first = persist_daily_patterns(db, **kwargs)
    second = persist_daily_patterns(db, **kwargs)
    db.commit()
    rows = db.scalars(select(TechnicalPatternResult).order_by(TechnicalPatternResult.pattern,
                                                              TechnicalPatternResult.variant)).all()
    assert len(first) == len(second) == len(rows) == 3
    assert {row.pattern for row in rows} == {"VCP", "BULL_FLAG"}
    assert all(row.production_qualification_enabled is False for row in rows)
    assert all(row.rulebook_sha256 and row.input_series_sha256 for row in rows)


@pytest.mark.parametrize(("event_type", "expected_quality"), [
    ("split", "review_required"), ("cash_dividend", "research_eligible"),
])
def test_autonomous_research_persists_provider_basis_and_corporate_action_review(db, event_type, expected_quality):
    isin = "INE000A01000"
    db.add(Company(isin=isin, legal_name="Fixture Company"))
    db.flush()
    bars = vcp_bars()
    action_date = bars[39]["date"].isoformat()
    kwargs = {
        "company_isin": isin, "rows": bars, "readiness_approved": False,
        "autonomous_research": True,
        "evidence_context": {"corporate_action_coverage": "events_observed",
                             "corporate_actions": [{"date": action_date, "type": event_type}]},
    }
    first = persist_daily_patterns(db, **kwargs)
    second = persist_daily_patterns(db, **kwargs)
    db.commit()
    rows = db.scalars(select(TechnicalPatternResult)).all()
    assert len(first) == len(second) == len(rows) == 3
    assert all(row.evidence["autonomous_research"]["independently_verified"] is False for row in rows)
    assert all(row.evidence["autonomous_research"]["price_basis"] ==
               "provider_supplied_methodology_unspecified" for row in rows)
    candidate = next(row for row in rows if row.pattern == "VCP" and row.evidence.get("geometry"))
    assert candidate.evidence["autonomous_research"]["pattern_quality"] == expected_quality
    assert candidate.evidence["autonomous_research"]["corporate_actions_in_pattern"][0]["type"] == event_type


@pytest.mark.parametrize("autonomous_research", [False, True])
def test_confirmed_breakout_is_retained_when_a_later_close_fails_frozen_support(db, autonomous_research):
    isin = "INE000A01000"
    db.add(Company(isin=isin, legal_name="Fixture Company"))
    db.flush()
    mode = {"autonomous_research": autonomous_research, "readiness_approved": not autonomous_research}
    breakout_bars = vcp_bars(breakout=True)
    persist_daily_patterns(db, company_isin=isin, rows=breakout_bars, **mode)
    db.flush()
    prior = db.scalar(select(TechnicalPatternResult).where(
        TechnicalPatternResult.company_isin == isin, TechnicalPatternResult.pattern == "VCP",
        TechnicalPatternResult.variant == "horizontal_resistance",
    ))
    assert prior.state == "BREAKOUT_VOLUME_CONFIRMED"
    failed_bars = [*breakout_bars, _bar(42, 91, 92, 89, 90, 500)]
    current = persist_daily_patterns(db, company_isin=isin, rows=failed_bars,
                                     as_of=failed_bars[-1]["date"], **mode)
    db.commit()
    failure = _by_pattern(current, "VCP", "horizontal_resistance")
    assert failure["state"] == "FAILED"
    assert failure["evidence"]["failure_transition"]["previous_result_identity"] == prior.identity_sha256
    assert db.get(TechnicalPatternResult, prior.id).state == "BREAKOUT_VOLUME_CONFIRMED"
    if autonomous_research:
        assert failure["evidence"]["autonomous_research"]["policy_version"] == "autonomous_research_v1"

