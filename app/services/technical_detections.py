"""Daily, research-only VCP and bull-flag evaluation from approved JSON rulebooks."""

import hashlib
from itertools import combinations
import json
import math
import statistics
from datetime import date, datetime, time, timezone
from functools import lru_cache
from pathlib import Path

from sqlalchemy import select

from app.models import TechnicalPatternResult


ENGINE_VERSION = "daily_research_v4_contiguous"
AUTONOMOUS_RESEARCH_POLICY_VERSION = "autonomous_research_v1"
RULEBOOK_DIR = Path(__file__).resolve().parents[2] / "docs" / "research" / "approved"
RULEBOOK_PATHS = {
    "VCP": RULEBOOK_DIR / "VCP_RULEBOOK.json",
    "BULL_FLAG": RULEBOOK_DIR / "POLE_AND_FLAG_RULEBOOK.json",
}
REQUIRED_STATES = {
    "DATA_BLOCKED", "NO_PATTERN", "FORMING", "NEAR_PIVOT", "BREAKOUT_ATTEMPT",
    "BREAKOUT_PRICE_CONFIRMED", "BREAKOUT_VOLUME_CONFIRMED", "FAILED",
}
REQUIRED_PARAMETERS = {
    "VCP": set("swing_left_bars swing_right_bars base_min_bars base_max_bars "
                "prior_advance_min_fraction prior_advance_min_bars prior_advance_max_bars "
                "contractions_min contractions_max initial_depth_min_fraction initial_depth_max_fraction "
                "next_depth_to_previous_max_ratio recovery_min_fraction final_depth_max_fraction "
                "pivot_touch_tolerance_fraction pivot_min_touches near_pivot_max_fraction "
                "breakout_volume_min_ratio breakout_volume_baseline_bars breakout_buffer_fraction "
                "final_to_initial_max_ratio type_b_pivot_max_below_base_high_fraction "
                "final_swing_left_bars final_swing_right_bars final_shelf_min_bars final_shelf_max_bars "
                "final_to_prior_advance_median_volume_max_ratio".split()),
    "BULL_FLAG": set("swing_left_bars swing_right_bars pole_min_bars pole_max_bars pole_min_gain_fraction "
                      "pole_min_directional_efficiency flag_min_bars flag_max_bars "
                      "flag_max_pole_retracement_fraction flag_max_width_fraction "
                      "boundary_min_slope_fraction_per_bar boundary_max_slope_fraction_per_bar "
                      "boundary_max_slope_difference_fraction_per_bar boundary_min_touches_each "
                      "boundary_touch_tolerance_fraction flag_min_close_containment_fraction "
                      "near_pivot_max_fraction flag_to_pole_median_volume_max_ratio breakout_volume_min_ratio "
                      "breakout_volume_baseline_bars breakout_buffer_fraction "
                      "boundary_max_total_decline_fraction boundary_max_relative_width_change".split()),
}


@lru_cache(maxsize=2)
def load_rulebook(pattern):
    raw = RULEBOOK_PATHS[pattern].read_bytes()
    spec = json.loads(raw)
    if (spec.get("version") != "1.0-research" or spec.get("pattern") != pattern
            or spec.get("production_qualification_enabled") is not False
            or spec.get("implementation_contract", {}).get("weekly_detector_enabled") is not False
            or len(spec.get("states", [])) != len(REQUIRED_STATES)
            or set(spec.get("states", [])) != REQUIRED_STATES
            or not spec.get("daily_parameters")):
        raise ValueError(f"approved daily rulebook contract is invalid: {pattern}")
    parameters = spec["daily_parameters"]
    if REQUIRED_PARAMETERS[pattern] - parameters.keys() or any(
            not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value)
            for value in parameters.values()):
        raise ValueError(f"approved daily rulebook parameters are invalid: {pattern}")
    if spec.get("timeframes", {}).get("1D") != "research_implementation_enabled":
        raise ValueError(f"daily research detection is not enabled: {pattern}")
    return spec, hashlib.sha256(raw).hexdigest()


def _date(value):
    if isinstance(value, datetime):
        return value.date()
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def _timestamp(value, day):
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
    return datetime.combine(day, time.min, timezone.utc)


def _value(row, name):
    return row.get(name) if isinstance(row, dict) else getattr(row, name, None)


def _normalise_bars(rows):
    bars, reasons = [], []
    last_day = None
    for row in rows:
        try:
            day = _date(_value(row, "candle_date") or _value(row, "date"))
        except (TypeError, ValueError):
            reasons.append("invalid_candle_date")
            continue
        values = {key: _value(row, key) for key in ("open", "high", "low", "close", "volume")}
        try:
            values = {key: None if value is None else float(value) for key, value in values.items()}
        except (TypeError, ValueError, OverflowError):
            reasons.append("invalid_candle_numeric_value")
            continue
        if last_day is not None and day <= last_day:
            reasons.append("duplicate_or_nonchronological_candle_dates")
        last_day = day
        prices = [values[key] for key in ("open", "high", "low", "close")]
        if any(value is None or not math.isfinite(value) or value <= 0 for value in prices):
            reasons.append("invalid_ohlc_prices")
        elif values["low"] > min(values["open"], values["close"]) or values["high"] < max(
                values["open"], values["close"], values["low"]):
            reasons.append("inconsistent_ohlc")
        volume = values["volume"]
        if volume is not None and (not math.isfinite(volume) or volume < 0):
            reasons.append("invalid_volume")
        bars.append({
            **values, "date": day, "timestamp": _timestamp(_value(row, "candle_timestamp"), day),
            "source": _value(row, "source"), "series_hash": _value(row, "series_hash"),
            "policy_version": _value(row, "policy_version"),
            "raw_series_input_hash": _value(row, "raw_series_input_hash"),
        })
    return bars, sorted(set(reasons))


def _series_hash(bars):
    payload = [{key: (item.isoformat() if isinstance(item, (date, datetime)) else item)
                for key, item in bar.items()} for bar in bars]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def detection_input_series_matches(rows, *, expected_count, expected_sha256):
    bars, invalid = _normalise_bars(rows)
    if invalid:
        return False, invalid
    if len(bars) != expected_count:
        return False, ["input_bar_count_changed"]
    if _series_hash(bars) != expected_sha256:
        return False, ["input_series_hash_changed"]
    return True, []


def _json_safe(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _swing_points(bars, left, right):
    points = []
    for index in range(left, len(bars) - right):
        start, end = index - left, index + right + 1
        highs = [bar["high"] for bar in bars[start:end]]
        lows = [bar["low"] for bar in bars[start:end]]
        high = bars[index]["high"] == max(highs) and highs.index(max(highs)) == left
        low = bars[index]["low"] == min(lows) and lows.index(min(lows)) == left
        if high == low:
            continue
        point = {"kind": "high" if high else "low", "index": index,
                 "price": bars[index]["high"] if high else bars[index]["low"]}
        if points and points[-1]["kind"] == point["kind"]:
            old = points[-1]
            more_extreme = point["price"] > old["price"] if high else point["price"] < old["price"]
            if more_extreme:
                points[-1] = point
        else:
            points.append(point)
    return points


def _median(values):
    if not values or any(value is None for value in values):
        return None
    return statistics.median(values)


def _volume_ratio(numerator, denominator, maximum):
    top, bottom = _median(numerator), _median(denominator)
    ratio = top / bottom if top is not None and bottom is not None and bottom > 0 else None
    return {"status": "unknown" if ratio is None else "passed" if ratio <= maximum else "failed",
            "ratio": ratio, "numerator_median": top, "denominator_median": bottom,
            "maximum_ratio": maximum}


def _cluster_touches(values, tolerance, minimum):
    if not values:
        return None
    center = statistics.median(values)
    accepted = [value for value in values if abs(value - center) / center <= tolerance]
    if len(accepted) != len(values) or len(accepted) < minimum:
        return None
    return {"touches": accepted, "median": statistics.median(accepted), "upper": max(accepted)}


def _breakout_volume(bars, params):
    count = params["breakout_volume_baseline_bars"]
    if len(bars) < count + 1:
        return {"status": "unknown", "ratio": None, "numerator_median": None,
                "denominator_median": None, "minimum_ratio": params["breakout_volume_min_ratio"],
                "baseline_bars_required": count, "reason": "insufficient_pre_breakout_volume_history"}
    top = _median([bars[-1]["volume"]])
    bottom = _median([bar["volume"] for bar in bars[-count-1:-1]])
    ratio = top / bottom if top is not None and bottom is not None and bottom > 0 else None
    return {"status": "unknown" if ratio is None else
            "passed" if ratio >= params["breakout_volume_min_ratio"] else "failed",
            "ratio": ratio, "numerator_median": top, "denominator_median": bottom,
            "minimum_ratio": params["breakout_volume_min_ratio"], "baseline_bars_required": count}


def _prior_advance(bars, high_index, params):
    starts = range(max(0, high_index - params["prior_advance_max_bars"]),
                   high_index - params["prior_advance_min_bars"] + 1)
    valid = [(bars[high_index]["high"] / bars[start]["low"] - 1, start)
             for start in starts if bars[start]["low"] > 0]
    valid = [item for item in valid if item[0] >= params["prior_advance_min_fraction"]]
    return sorted(valid, key=lambda item: (-item[0], item[1]))[0] if valid else None


def _valid_completed_legs(legs, params):
    reasons = []
    for index, leg in enumerate(legs):
        depth = leg["depth"]
        if index == 0 and not params["initial_depth_min_fraction"] <= depth <= params["initial_depth_max_fraction"]:
            reasons.append("initial_contraction_depth_out_of_range")
        if index and depth > legs[index - 1]["depth"] * params["next_depth_to_previous_max_ratio"]:
            reasons.append("contraction_depth_did_not_tighten_enough")
        if leg["recovery"] < params["recovery_min_fraction"]:
            reasons.append("contraction_recovery_below_minimum")
    return sorted(set(reasons))


def _touch_data(bars, first_high, legs, variant, shelf=None):
    if shelf:
        shelf_highs = [bars[index]["high"] for index in shelf["touch_indices"]]
    else:
        shelf_highs = []
    if variant == "horizontal_resistance":
        values = [bars[first_high]["high"]] + [bars[leg["recovery_index"]]["high"] for leg in legs] + shelf_highs
    else:
        values = ([bars[legs[-1]["high_index"]]["high"], bars[legs[-1]["recovery_index"]]["high"]]
                  if legs else shelf_highs)
        if shelf:
            values = shelf_highs
    return values


def _make_leg(bars, high, low, recovery):
    depth = (high["price"] - low["price"]) / high["price"]
    recovery_fraction = ((recovery["price"] - low["price"]) / (high["price"] - low["price"])
                         if high["price"] > low["price"] else -1)
    return {"high_index": high["index"], "low_index": low["index"],
            "recovery_index": recovery["index"], "high": high["price"],
            "low": low["price"], "recovery_high": recovery["price"],
            "depth": depth, "recovery": recovery_fraction}


def _complete_vcp_candidates(bars, params, variant, swings, final_swings):
    rejected = []
    candidates = []
    for pos, first in enumerate(swings):
        if first["kind"] != "high":
            continue
        advance = _prior_advance(bars, first["index"], params)
        if advance is None:
            rejected.append("prior_advance_below_minimum_or_too_short")
            continue
        prior_legs = []
        for offset in range(pos, len(swings) - 2, 2):
            high, low, recovery = swings[offset:offset + 3]
            if (high["kind"], low["kind"], recovery["kind"]) != ("high", "low", "high"):
                break
            prior_legs.append(_make_leg(bars, high, low, recovery))
        max_prior = min(params["contractions_max"] - 1, len(prior_legs))
        for prior_count in range(1, max_prior + 1):
            prior = prior_legs[:prior_count]
            anchor_index = prior[-1]["recovery_index"]
            tail = [point for point in final_swings if point["index"] > anchor_index]
            if len(tail) != 2 or (tail[0]["kind"], tail[1]["kind"]) != ("low", "high"):
                continue
            final = _make_leg(
                bars,
                {"index": anchor_index, "price": bars[anchor_index]["high"]},
                tail[0], tail[1],
            )
            selected = [*prior, final]
            if not params["contractions_min"] <= len(selected) <= params["contractions_max"]:
                continue
            if len(bars) - first["index"] < params["base_min_bars"]:
                rejected.append("base_shorter_than_minimum")
                continue
            if len(bars) - first["index"] > params["base_max_bars"]:
                rejected.append("base_longer_than_maximum")
                continue
            leg_reasons = _valid_completed_legs(selected, params)
            if leg_reasons:
                rejected.extend(leg_reasons)
                continue
            final, initial = selected[-1], selected[0]
            if final["depth"] > params["final_depth_max_fraction"]:
                rejected.append("final_contraction_too_deep")
                continue
            if final["depth"] / initial["depth"] > params["final_to_initial_max_ratio"]:
                rejected.append("final_contraction_not_tight_enough")
                continue
            base_high = max(bar["high"] for bar in bars[first["index"]:])
            touch = _cluster_touches(_touch_data(bars, first["index"], selected, variant),
                                     params["pivot_touch_tolerance_fraction"], params["pivot_min_touches"])
            if touch is None:
                rejected.append("insufficient_pivot_touches_within_tolerance")
                continue
            if variant == "lower_local_pivot" and touch["upper"] < base_high * (
                    1 - params["type_b_pivot_max_below_base_high_fraction"]):
                rejected.append("lower_local_pivot_too_far_below_base_high")
                continue
            recovery_close = bars[final["recovery_index"]]["close"]
            if abs(recovery_close - touch["median"]) / touch["median"] > params["pivot_touch_tolerance_fraction"]:
                rejected.append("recovery_close_outside_pivot_zone")
                continue
            prior_start = advance[1]
            dry = _volume_ratio(
                [bar["volume"] for bar in bars[final["high_index"]:final["recovery_index"] + 1]],
                [bar["volume"] for bar in bars[prior_start:first["index"]]],
                params["final_to_prior_advance_median_volume_max_ratio"],
            )
            pivot_known_index = min(len(bars) - 1,
                                    final["recovery_index"] + params["final_swing_right_bars"])
            if any(bar["close"] < final["low"] or bar["close"] > touch["upper"]
                   for bar in bars[pivot_known_index + 1:]):
                rejected.append("frozen_setup_already_crossed")
                continue
            candidates.append({
                "variant": variant, "base_start": first["index"], "prior_start": prior_start,
                "swing_indices": [first["index"]] + [leg["low_index"] for leg in selected]
                                  + [leg["recovery_index"] for leg in selected],
                "pivot": touch["upper"], "pivot_center": touch["median"],
                "support": final["low"], "base_high": base_high,
                "contractions": selected, "dry_up": dry,
                "pivot_known_at": bars[pivot_known_index]["timestamp"],
                "geometry_as_of": bars[-1]["date"],
                "rejection_reasons": [],
            })
    return candidates, rejected, swings


def _shelf_vcp_candidates(bars, params, variant, swings, rejected):
    candidates = []
    for pos, first in enumerate(swings):
        if first["kind"] != "high":
            continue
        advance = _prior_advance(bars, first["index"], params)
        if advance is None:
            continue
        prior_legs = []
        for offset in range(pos, len(swings) - 2, 2):
            high, low, recovery = swings[offset:offset + 3]
            if (high["kind"], low["kind"], recovery["kind"]) != ("high", "low", "high"):
                break
            depth = (high["price"] - low["price"]) / high["price"]
            recovery_fraction = ((recovery["price"] - low["price"]) / (high["price"] - low["price"])
                                 if high["price"] > low["price"] else -1)
            prior_legs.append({"high_index": high["index"], "low_index": low["index"],
                               "recovery_index": recovery["index"], "high": high["price"],
                               "low": low["price"], "recovery_high": recovery["price"],
                               "depth": depth, "recovery": recovery_fraction})
        for prior_count in range(1, min(len(prior_legs), params["contractions_max"] - 1) + 1):
            selected = prior_legs[:prior_count]
            if _valid_completed_legs(selected, params):
                continue
            if not params["contractions_min"] <= prior_count + 1 <= params["contractions_max"]:
                continue
            if not params["base_min_bars"] <= len(bars) - first["index"] <= params["base_max_bars"]:
                continue
            for length in range(params["final_shelf_min_bars"], params["final_shelf_max_bars"] + 1):
                start = len(bars) - length
                if start <= selected[-1]["recovery_index"]:
                    continue
                if any(selected[-1]["recovery_index"] < point["index"] < start for point in swings):
                    rejected.append("intervening_swing_before_final_shelf")
                    continue
                section = bars[start:]
                low_offset = min(range(length), key=lambda offset: section[offset]["low"])
                pairs = [(i, k) for i in range(length) for k in range(i + 2, length)
                         if i < low_offset < k]
                if not pairs:
                    continue
                touch_indices = [start + pairs[0][0], start + pairs[0][1]]
                shelf_low = section[low_offset]["low"]
                if shelf_low < max(leg["low"] for leg in selected):
                    rejected.append("shelf_undercuts_prior_contraction_low")
                    continue
                shelf_high = max(bar["high"] for bar in section)
                depth = (shelf_high - shelf_low) / shelf_high
                if depth > params["final_depth_max_fraction"]:
                    rejected.append("shelf_depth_exceeds_final_limit")
                    continue
                if depth > selected[-1]["depth"] * params["next_depth_to_previous_max_ratio"]:
                    rejected.append("shelf_depth_did_not_tighten_enough")
                    continue
                initial = selected[0]["depth"]
                if depth / initial > params["final_to_initial_max_ratio"]:
                    rejected.append("shelf_not_tight_enough")
                    continue
                shelf = {"touch_indices": touch_indices, "low_index": start + low_offset,
                         "start_index": start, "depth": depth}
                base_high = max(bar["high"] for bar in bars[first["index"]:])
                touch = _cluster_touches(_touch_data(bars, first["index"], selected, variant, shelf),
                                         params["pivot_touch_tolerance_fraction"], params["pivot_min_touches"])
                if touch is None:
                    rejected.append("insufficient_shelf_pivot_touches")
                    continue
                if variant == "lower_local_pivot" and touch["upper"] < base_high * (
                        1 - params["type_b_pivot_max_below_base_high_fraction"]):
                    rejected.append("lower_local_pivot_too_far_below_base_high")
                    continue
                if abs(bars[-1]["close"] - touch["median"]) / touch["median"] > params[
                        "pivot_touch_tolerance_fraction"]:
                    rejected.append("shelf_recovery_close_outside_pivot_zone")
                    continue
                prior_start = advance[1]
                dry = _volume_ratio([bar["volume"] for bar in section],
                                    [bar["volume"] for bar in bars[prior_start:first["index"]]],
                                    params["final_to_prior_advance_median_volume_max_ratio"])
                candidates.append({
                    "variant": variant, "base_start": first["index"], "prior_start": prior_start,
                    "swing_indices": [first["index"]] + [leg["low_index"] for leg in selected]
                                      + touch_indices,
                    "pivot": touch["upper"], "pivot_center": touch["median"],
                    "support": shelf_low, "base_high": base_high,
                    "contractions": selected, "shelf": shelf, "dry_up": dry,
                    "pivot_known_at": bars[-1]["timestamp"],
                    "geometry_as_of": bars[-1]["date"], "rejection_reasons": [],
                })
                break
    return candidates


def _vcp_geometry(bars, params, variant, swings=None, final_swings=None):
    if len(bars) < params["base_min_bars"]:
        return None, ["insufficient_history_for_minimum_base"]
    swings = swings if swings is not None else _swing_points(bars, params["swing_left_bars"], params["swing_right_bars"])
    final_swings = final_swings if final_swings is not None else _swing_points(
        bars, params["final_swing_left_bars"], params["final_swing_right_bars"],
    )
    candidates, rejected, swings = _complete_vcp_candidates(bars, params, variant, swings, final_swings)
    candidates.extend(_shelf_vcp_candidates(bars, params, variant, swings, rejected))
    if not candidates:
        return None, sorted(set(rejected or ["no_confirmed_vcp_geometry"]))
    return sorted(candidates, key=lambda item: (-item["pivot_known_at"].timestamp(), item["base_start"],
                                                item["swing_indices"]))[0], []


def _vcp_result(bars, spec, variant, params, current_swings=None, prior_swings=None,
                current_final_swings=None, prior_final_swings=None):
    states = spec["states"]
    if len(bars) < params["base_min_bars"]:
        return states[1], None, {"rejection_reasons": ["insufficient_history_for_minimum_base"]}
    prior_geometry, prior_reasons = _vcp_geometry(
        bars[:-1], params, variant, prior_swings, prior_final_swings,
    ) if len(bars) > 1 else (None, [])
    if prior_geometry:
        last = bars[-1]
        pivot = prior_geometry["pivot"] * (1 + params["breakout_buffer_fraction"])
        if last["close"] < prior_geometry["support"]:
            return states[7], prior_geometry["pivot_known_at"], {"geometry": prior_geometry,
                "rejection_reasons": ["close_below_frozen_support"]}
        if last["high"] > pivot and last["close"] <= pivot:
            return states[4], prior_geometry["pivot_known_at"], {"geometry": prior_geometry,
                "breakout": {"attempt_high": last["high"], "close": last["close"], "pivot": pivot}}
        if last["close"] > pivot:
            breakout_volume = _breakout_volume(bars, params)
            checks = [prior_geometry["dry_up"]["status"], breakout_volume["status"]]
            state = states[6] if checks == ["passed", "passed"] else states[5]
            return state, prior_geometry["pivot_known_at"], {"geometry": prior_geometry,
                "breakout": {"close": last["close"], "pivot": pivot,
                             "dry_up": prior_geometry["dry_up"], "volume": breakout_volume}}
    geometry, reasons = _vcp_geometry(bars, params, variant, current_swings, current_final_swings)
    if geometry is None:
        return states[1], None, {"rejection_reasons": reasons or prior_reasons}
    last = bars[-1]
    if last["close"] < geometry["support"]:
        return states[1], geometry["pivot_known_at"], {"geometry": geometry,
            "rejection_reasons": ["close_below_frozen_support"]}
    distance = (geometry["pivot"] - last["close"]) / geometry["pivot"]
    state = states[3] if 0 <= distance <= params["near_pivot_max_fraction"] else states[2]
    return state, geometry["pivot_known_at"], {"geometry": geometry,
        "volume_policy": {"dry_up": geometry["dry_up"]}, "rejection_reasons": []}


def _line_fit(values):
    count = len(values)
    mean_x = (count - 1) / 2
    mean_y = sum(values) / count
    denominator = sum((index - mean_x) ** 2 for index in range(count))
    slope = sum((index - mean_x) * (value - mean_y) for index, value in enumerate(values)) / denominator
    intercept = mean_y - slope * mean_x
    return slope, intercept


def _disjoint_touch_pairs(upper, lower, minimum):
    if len(upper) < minimum or len(lower) < minimum:
        return False
    return any(len(set(upper_pair) | set(lower_pair)) >= 4
               for upper_pair in combinations(upper, minimum)
               for lower_pair in combinations(lower, minimum))


def _flag_geometry(bars, p0, p1, params):
    pole_bars = bars[p0["index"]:p1["index"] + 1]
    flag_bars = bars[p1["index"] + 1:]
    count = len(flag_bars)
    duration = len(pole_bars)
    if not params["pole_min_bars"] <= duration <= params["pole_max_bars"]:
        return None, "pole_duration_out_of_range"
    gain = (p1["price"] - p0["price"]) / p0["price"]
    closes = [bar["close"] for bar in pole_bars]
    path = sum(abs(right - left) for left, right in zip(closes, closes[1:]))
    net = closes[-1] - closes[0]
    efficiency = net / path if path > 0 and net > 0 else 0
    if gain < params["pole_min_gain_fraction"] or efficiency < params["pole_min_directional_efficiency"]:
        return None, "pole_gain_or_directional_efficiency_below_minimum"
    if not params["flag_min_bars"] <= count <= params["flag_max_bars"]:
        return None, "flag_duration_out_of_range"
    median_close = statistics.median(bar["close"] for bar in flag_bars)
    retracement = (p1["price"] - min(bar["low"] for bar in flag_bars)) / (p1["price"] - p0["price"])
    if retracement > params["flag_max_pole_retracement_fraction"]:
        return None, "flag_retracement_exceeds_maximum"
    upper_slope, upper_intercept = _line_fit([bar["high"] for bar in flag_bars])
    lower_slope, lower_intercept = _line_fit([bar["low"] for bar in flag_bars])
    upper_intercept += max(0, max(bar["high"] - (upper_intercept + upper_slope * i)
                                  for i, bar in enumerate(flag_bars)))
    lower_intercept -= max(0, max((lower_intercept + lower_slope * i) - bar["low"]
                                  for i, bar in enumerate(flag_bars)))
    upper_slope_norm, lower_slope_norm = upper_slope / median_close, lower_slope / median_close
    if (min(upper_slope_norm, lower_slope_norm) < params["boundary_min_slope_fraction_per_bar"]
            or max(upper_slope_norm, lower_slope_norm) > params["boundary_max_slope_fraction_per_bar"]
            or abs(upper_slope_norm - lower_slope_norm) > params["boundary_max_slope_difference_fraction_per_bar"]):
        return None, "flag_channel_slope_out_of_range"
    if upper_slope_norm * lower_slope_norm < 0:
        return None, "flag_channel_is_wedge_or_pennant"
    if upper_slope_norm > 0 and lower_slope_norm > 0:
        return None, "flag_channel_is_rising"
    max_decline = params["boundary_max_total_decline_fraction"]
    if any(max(0, -slope) * (count - 1) > median_close * max_decline
           for slope in (upper_slope, lower_slope)):
        return None, "flag_channel_total_decline_exceeds_maximum"
    upper = [upper_intercept + upper_slope * index for index in range(count + 1)]
    lower = [lower_intercept + lower_slope * index for index in range(count + 1)]
    widths = [high - low for high, low in zip(upper, lower)]
    if any(width <= 0 for width in widths):
        return None, "flag_channel_width_not_positive"
    width_fraction = statistics.median(widths[:-1]) / median_close
    if width_fraction > params["flag_max_width_fraction"]:
        return None, "flag_channel_too_wide"
    if abs(widths[-2] - widths[0]) / widths[0] > params["boundary_max_relative_width_change"]:
        return None, "flag_channel_width_change_exceeds_maximum"
    tolerance = median_close * params["boundary_touch_tolerance_fraction"]
    upper_touches = [i for i, bar in enumerate(flag_bars) if abs(bar["high"] - upper[i]) <= tolerance]
    lower_touches = [i for i, bar in enumerate(flag_bars) if abs(bar["low"] - lower[i]) <= tolerance]
    touch_pass = _disjoint_touch_pairs(upper_touches, lower_touches, params["boundary_min_touches_each"])
    inside = sum(low - tolerance <= bar["close"] <= high + tolerance
                 for bar, low, high in zip(flag_bars, lower[:-1], upper[:-1]))
    containment = inside / count
    if containment < params["flag_min_close_containment_fraction"]:
        return None, "flag_close_containment_below_minimum"
    if count >= 4 and not touch_pass:
        return None, "insufficient_disjoint_channel_touches"
    dry = _volume_ratio([bar["volume"] for bar in flag_bars],
                        [bar["volume"] for bar in pole_bars],
                        params["flag_to_pole_median_volume_max_ratio"])
    variant = ("mild_descending_channel" if (upper_slope + lower_slope) / 2 < 0
               else "horizontal_rectangle")
    return {
        "variant": variant, "pole_start": p0["index"], "pole_end": p1["index"],
        "pole_duration_bars": duration, "pole_gain_fraction": gain,
        "pole_directional_efficiency": efficiency,
        "flag_start": p1["index"] + 1, "flag_end": len(bars) - 1,
        "flag_bars": count, "flag_retracement_fraction": retracement,
        "upper_line": {"intercept": upper_intercept, "slope": upper_slope,
                       "normalized_slope": upper_slope_norm},
        "lower_line": {"intercept": lower_intercept, "slope": lower_slope,
                       "normalized_slope": lower_slope_norm},
        "upper_by_bar": upper, "lower_by_bar": lower,
        "width_fraction": width_fraction, "relative_width_change": abs(widths[-2] - widths[0]) / widths[0],
        "upper_touch_indices": upper_touches, "lower_touch_indices": lower_touches,
        "disjoint_touch_pairs_pass": touch_pass, "close_containment_fraction": containment,
        "support": lower[-1], "pivot": upper[-1], "geometry_as_of": bars[-1]["date"],
        "dry_up": dry, "rejection_reasons": [],
    }, None


def _flag_geometries(bars, params):
    swings = _swing_points(bars, params["swing_left_bars"], params["swing_right_bars"])
    candidates, rejected = [], []
    for left, right in zip(swings, swings[1:]):
        if left["kind"] != "low" or right["kind"] != "high":
            continue
        geometry, reason = _flag_geometry(bars, left, right, params)
        if geometry:
            geometry["pivot_known_at"] = bars[-1]["timestamp"]
            candidates.append(geometry)
        elif reason:
            rejected.append(reason)
    return candidates, sorted(set(rejected))


def _flag_result(bars, spec, params):
    states = spec["states"]
    if len(bars) < params["pole_min_bars"] + params["flag_min_bars"] + params["swing_left_bars"] + params["swing_right_bars"]:
        return states[1], None, {"rejection_reasons": ["insufficient_history_for_pole_and_flag"]}
    prior, prior_reasons = _flag_geometries(bars[:-1], params) if len(bars) > 1 else ([], [])
    prior = [geometry for geometry in prior if geometry["disjoint_touch_pairs_pass"]]
    if prior:
        geometry = sorted(prior, key=lambda item: (item["pivot_known_at"], -item["pole_start"]))[-1]
        upper = geometry["pivot"] * (1 + params["breakout_buffer_fraction"])
        last = bars[-1]
        if last["close"] < geometry["support"]:
            return states[7], geometry["pivot_known_at"], {"geometry": geometry,
                "rejection_reasons": ["close_below_frozen_support"]}
        if last["high"] > upper and last["close"] <= upper:
            return states[4], geometry["pivot_known_at"], {"geometry": geometry,
                "breakout": {"attempt_high": last["high"], "close": last["close"], "pivot": upper}}
        if last["close"] > upper:
            volume = _breakout_volume(bars, params)
            checks = [geometry["dry_up"]["status"], volume["status"]]
            return (states[6] if checks == ["passed", "passed"] else states[5]), geometry["pivot_known_at"], {
                "geometry": geometry, "breakout": {"close": last["close"], "pivot": upper,
                    "dry_up": geometry["dry_up"], "volume": volume}}
    current, reasons = _flag_geometries(bars, params)
    if not current:
        return states[1], None, {"rejection_reasons": reasons or prior_reasons or ["no_valid_pole_and_flag_geometry"]}
    geometry = sorted(current, key=lambda item: (item["pivot_known_at"], -item["pole_start"]))[-1]
    last = bars[-1]
    if last["close"] < geometry["support"]:
        return states[1], geometry["pivot_known_at"], {"geometry": geometry,
            "rejection_reasons": ["close_below_frozen_flag_support"]}
    distance = (geometry["pivot"] - last["close"]) / geometry["pivot"]
    state = states[2] if geometry["flag_bars"] == params["flag_min_bars"] else (
        states[3] if 0 <= distance <= params["near_pivot_max_fraction"] else states[2]
    )
    return state, geometry["pivot_known_at"], {"geometry": geometry,
        "volume_policy": {"dry_up": geometry["dry_up"]}, "rejection_reasons": []}


def evaluate_daily_patterns(rows, *, readiness_approved, research_preview=False, patterns=None,
                            block_reasons=None, as_of=None, detected_at=None):
    if readiness_approved and research_preview:
        raise ValueError("verified screening and research preview are separate modes")
    patterns = set(RULEBOOK_PATHS if patterns is None else patterns)
    if not patterns or patterns - RULEBOOK_PATHS.keys():
        raise ValueError("patterns must name approved daily detectors")
    specs = {pattern: load_rulebook(pattern) for pattern in patterns}
    bars, invalid = _normalise_bars(rows)
    as_of = as_of or (bars[-1]["date"] if bars else date.today())
    if bars and bars[-1]["date"] > as_of:
        invalid = [*invalid, "candle_after_as_of"]
    detected_at = detected_at or datetime.now(timezone.utc)
    if detected_at.tzinfo is None:
        raise ValueError("detected_at must be timezone-aware")
    series_hash = _series_hash(bars)
    vcp_params = specs.get("VCP", ({}, None))[0].get("daily_parameters", {})
    geometry_allowed = readiness_approved or research_preview
    vcp_swings = _swing_points(bars, vcp_params["swing_left_bars"], vcp_params["swing_right_bars"]) \
        if "VCP" in specs and geometry_allowed and not invalid else None
    vcp_prior_swings = _swing_points(bars[:-1], vcp_params["swing_left_bars"], vcp_params["swing_right_bars"]) \
        if "VCP" in specs and geometry_allowed and not invalid and len(bars) > 1 else None
    vcp_final_swings = _swing_points(bars, vcp_params["final_swing_left_bars"],
                                     vcp_params["final_swing_right_bars"]) \
        if "VCP" in specs and geometry_allowed and not invalid else None
    vcp_prior_final_swings = _swing_points(bars[:-1], vcp_params["final_swing_left_bars"],
                                           vcp_params["final_swing_right_bars"]) \
        if "VCP" in specs and geometry_allowed and not invalid and len(bars) > 1 else None
    results = []
    for pattern, (spec, rulebook_hash) in specs.items():
        variants = spec["variants"] if pattern == "VCP" else [None]
        for variant in variants:
            if not geometry_allowed or invalid:
                state, pivot_known_at = spec["states"][0], None
                evidence = {"readiness_approved": bool(readiness_approved),
                            "research_preview": bool(research_preview),
                            "readiness_block_reasons": sorted(set(block_reasons or [])),
                            "input_validation_reasons": invalid,
                            "geometry_evaluated": False}
            elif pattern == "VCP":
                state, pivot_known_at, evidence = _vcp_result(
                    bars, spec, variant, spec["daily_parameters"], vcp_swings, vcp_prior_swings,
                    vcp_final_swings, vcp_prior_final_swings,
                )
            else:
                state, pivot_known_at, evidence = _flag_result(bars, spec, spec["daily_parameters"])
            result_variant = evidence.get("geometry", {}).get("variant") if pattern == "BULL_FLAG" else variant
            result_evidence = {"detector_engine_version": ENGINE_VERSION,
                               "input_bars": len(bars), **_json_safe(evidence)}
            if research_preview:
                result_evidence["verification_blockers"] = sorted(set(block_reasons or []))
            results.append({
                "pattern": pattern, "variant": result_variant, "timeframe": "1D", "as_of": as_of,
                "state": state, "rulebook_version": spec["version"],
                "rulebook_sha256": rulebook_hash, "input_series_sha256": series_hash,
                "pivot_known_at": pivot_known_at, "detected_at": detected_at,
                "production_qualification_enabled": False,
                "evidence": result_evidence,
            })
    return results


def persist_daily_patterns(db, *, company_isin, rows, readiness_approved, block_reasons=None,
                           as_of=None, detected_at=None, autonomous_research=False,
                           evidence_context=None):
    if readiness_approved and autonomous_research:
        raise ValueError("autonomous research uses provider-supplied candles without verified-readiness claims")
    outputs = evaluate_daily_patterns(rows, readiness_approved=readiness_approved,
                                      research_preview=autonomous_research,
                                      block_reasons=block_reasons, as_of=as_of, detected_at=detected_at)
    bars, invalid = _normalise_bars(rows)
    context = evidence_context or {}
    for item in outputs:
        if autonomous_research:
            geometry = item["evidence"].get("geometry") or {}
            start_index = geometry.get("pole_start", geometry.get("prior_start"))
            if start_index is None:
                start_index = min((leg.get("start_index", len(bars) - 1)
                                   for leg in geometry.get("contractions", [])), default=len(bars) - 1)
            start_date = bars[start_index]["date"].isoformat() if bars and 0 <= start_index < len(bars) else None
            end_date = bars[-1]["date"].isoformat() if bars else None
            events = [event for event in context.get("corporate_actions", [])
                      if start_date and start_date <= event.get("date", "") <= (end_date or "")]
            discontinuities = [event for event in context.get("price_discontinuities", [])
                               if start_date and start_date <= event.get("date", "") <= (end_date or "")]
            item["evidence"]["autonomous_research"] = {
                "policy_version": AUTONOMOUS_RESEARCH_POLICY_VERSION,
                "price_basis": context.get("price_basis", "provider_supplied_methodology_unspecified"),
                "independently_verified": False,
                "instrument_key": context.get("instrument_key"),
                "latest_candle_source": context.get("latest_candle_source"),
                "supplemental_candles": context.get("supplemental_candles", []),
                "pattern_start_date": start_date,
                "pattern_end_date": end_date,
                "corporate_action_coverage": context.get("corporate_action_coverage", "unknown"),
                "corporate_actions_in_pattern": events,
                "material_discontinuities_in_pattern": discontinuities,
                "pattern_quality": "review_required" if discontinuities or any(
                    event.get("type") in {"bonus", "split", "rights", "demerger", "other"}
                    for event in events
                ) else "research_eligible",
                "discontinuity_review_threshold": "absolute close-to-close change >= 35%; no adjustment inferred",
            }
    if (readiness_approved or autonomous_research) and not invalid and bars:
        research_policy = TechnicalPatternResult.evidence["autonomous_research"]["policy_version"].as_string()
        basis_condition = (research_policy == AUTONOMOUS_RESEARCH_POLICY_VERSION
                           if autonomous_research else research_policy.is_(None))
        for item in outputs:
            conditions = [
                TechnicalPatternResult.company_isin == company_isin,
                TechnicalPatternResult.pattern == item["pattern"],
                TechnicalPatternResult.timeframe == "1D",
                TechnicalPatternResult.rulebook_sha256 == item["rulebook_sha256"],
                TechnicalPatternResult.state.in_(("BREAKOUT_PRICE_CONFIRMED", "BREAKOUT_VOLUME_CONFIRMED")),
                TechnicalPatternResult.as_of < item["as_of"],
                basis_condition,
            ]
            if item["variant"] is not None:
                conditions.append(TechnicalPatternResult.variant == item["variant"])
            latest_breakout = db.scalar(select(TechnicalPatternResult).where(*conditions).order_by(
                TechnicalPatternResult.as_of.desc(), TechnicalPatternResult.id.desc(),
            ).limit(1))
            if latest_breakout is None:
                continue
            failed = db.scalar(select(TechnicalPatternResult).where(
                TechnicalPatternResult.company_isin == company_isin,
                TechnicalPatternResult.pattern == item["pattern"],
                TechnicalPatternResult.variant == latest_breakout.variant,
                TechnicalPatternResult.timeframe == "1D", TechnicalPatternResult.state == "FAILED",
                TechnicalPatternResult.as_of >= latest_breakout.as_of,
                TechnicalPatternResult.as_of < item["as_of"],
                basis_condition,
            ).limit(1))
            support = (latest_breakout.evidence or {}).get("geometry", {}).get("support")
            if failed is None and support is not None and bars[-1]["close"] < support:
                item["variant"] = latest_breakout.variant
                item["state"] = "FAILED"
                item["pivot_known_at"] = latest_breakout.pivot_known_at
                item["evidence"] = {**item["evidence"],
                    "failure_transition": {"previous_result_identity": latest_breakout.identity_sha256,
                                           "frozen_support": support, "close": bars[-1]["close"],
                                           "failed_on": bars[-1]["date"].isoformat()},
                    "geometry": (latest_breakout.evidence or {}).get("geometry", {})}
    for item in outputs:
        identity_payload = {
            "company_isin": company_isin, "pattern": item["pattern"], "variant": item["variant"],
            "timeframe": item["timeframe"], "as_of": item["as_of"].isoformat(),
            "rulebook_sha256": item["rulebook_sha256"], "input_series_sha256": item["input_series_sha256"],
            "engine_version": ENGINE_VERSION,
        }
        if autonomous_research:
            identity_payload["research_evidence_sha256"] = hashlib.sha256(json.dumps(
                item["evidence"].get("autonomous_research", {}), sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest()
        identity = hashlib.sha256(json.dumps(
            identity_payload, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        existing = db.scalar(select(TechnicalPatternResult).where(
            TechnicalPatternResult.identity_sha256 == identity,
        ))
        if existing is None and (readiness_approved or autonomous_research or item["state"] == "DATA_BLOCKED"):
            db.add(TechnicalPatternResult(
                identity_sha256=identity, company_isin=company_isin,
                pattern=item["pattern"], variant=item["variant"], timeframe=item["timeframe"],
                as_of=item["as_of"], state=item["state"], rulebook_version=item["rulebook_version"],
                rulebook_sha256=item["rulebook_sha256"], input_series_sha256=item["input_series_sha256"],
                pivot_known_at=item["pivot_known_at"], detected_at=item["detected_at"],
                evidence=item["evidence"], production_qualification_enabled=False,
            ))
        item["identity_sha256"] = identity
    db.flush()
    return outputs

