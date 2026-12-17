# SIRIUS CAPITAL — Bullish Pole & Flag rulebook
Version: v1.0-research | 2026-11-24 | Status: frozen daily implementation baseline; uncalibrated; production qualification disabled.

## Authority and scope
User definition: sharp bullish pole followed by an orderly rectangular consolidation, horizontal or slightly downward, then potential upward breakout. No separate user-provided flag source PDF. External references corroborate the conventional geometry and volume tendency, not exact thresholds: StockCharts ChartSchool, https://chartschool.stockcharts.com/table-of-contents/chart-analysis/chart-patterns/flag-pennant ; CMC Markets, https://www.cmcmarkets.com/en/technical-analysis/bull-flag-pattern . The GPIL/Godawari and Gravita workshop-example charts (E8–10) may illustrate overlaps, but are not independently labeled bull-flag benchmarks. Bullish only; bear flag, pennant and wedge are out of scope. Numeric settings are frozen research defaults, not established rules or guarantees.

## Structure
1. Pole: a clear, relatively rapid price advance with directional momentum preceding the flag. Identify a preceding swing low P0 and subsequent swing high P1 from completed, confirmed data. Not simply any rise before a rectangle.
2. Flag: a short, tight, orderly consolidation after P1, bounded by approximately parallel upper and lower lines. Support horizontal rectangles (user-requested) and mildly descending channels. No requirement for progressively smaller multi-wave depths as in VCP. A deep retracement, broad range, steep decline or rising channel is not the default bull flag. Reject converging wedge/pennant geometry for this detector.
3. Volume: prefer expansion on the pole, lower activity in consolidation, and expansion on upward breakout. Flag volume need not fall each day.
4. Pivot: the flag's upper boundary, horizontal or downward sloping. Fit it using only confirmed pre-breakout information. The original pole high can be above the local breakout pivot. Record both. The close crossing above the upper boundary is a proposed confirmation; wick-only is an attempt.
5. Failure: lower boundary breakdown invalidates a forming flag. A subsequent close back under structural support is a failed breakout candidate. A move equal to the pole is only a conventional illustrative projection, not a promised target or the project's validated 1–3-session outcome.

## Measurement proposal
Use completed and readiness-approved OHLCV. Pole gain = (P1-P0)/P0. Pole efficiency = (close[P1]-close[P0])/sum(abs(close_t-close_(t-1))) across the same endpoints; high/low endpoints are used only for pole gain; guard zero denominator. Flag retracement = (P1-min(flag lows))/(P1-P0). Fit upper and lower lines using the deterministic envelope contract below; use actual bar index, normalized slopes as change/flag median price per bar. Record fit interval, touch dates, slope, channel width and containment. Fit and measure containment on completed pre-breakout bars only, excluding the evaluated breakout bar entirely; retain the last completed flag bar if it preceded the breakout. A prior close beyond a frozen boundary must not be silently removed as an outlier. Require total fitted decline of each boundary <=4% of median flag price, in addition to the per-bar slope bound. Reject crossing boundaries and strongly converging channels. Channel width fraction = median(upper-lower)/median(flag price). Compare median flag volume vs pole volume and breakout volume vs preceding baseline. Keep per-timeframe parameters independent and no future data in detection.

## Frozen daily research parameters
| Parameter | Research value |
|---|---:|
| Pole duration | 3–20 completed daily bars |
| Minimum pole gain | 15% |
| Minimum close-path directional efficiency | 0.60 |
| Flag duration | 3–15 completed daily bars |
| Maximum pole retracement | 38.2% of pole height |
| Maximum flag width | 10% of median flag price |
| Allowed upper and lower slopes | -0.3% to +0.1% per bar (near-flat tolerance) |
| Maximum total fitted decline, each boundary | 4% of median flag price |
| Maximum difference between boundary slopes | 0.2 percentage points per bar |
| Maximum relative channel width change | 25% |
| Minimum touches per boundary | 2, four distinct bars total |
| Touch tolerance | 1.5% of median flag price |
| Minimum close containment inside zone | 90% of pre-breakout closes (with touch tolerance) |
| Near-pivot distance | 0–3% below upper boundary |
| Flag/pole median volume ratio | <= 0.80 |
| Breakout volume / prior 20-bar median | >= 1.5 |
| Breakout buffer | 0%, strict close above upper line |

The 38.2% value is a proposed engineering heuristic, not a required textbook ratio. A three-bar candidate cannot supply four distinct boundary touch bars; it remains FORMING. Use left/right 2/2 for confirmed pole endpoints; the flag envelope itself uses completed bars. Weekly settings require separate approval and complete-week data. Reject unsupported data rather than relaxing constraints to obtain a hit.

## States and tests
Same lifecycle as VCP: DATA_BLOCKED, NO_PATTERN, FORMING, NEAR_PIVOT, BREAKOUT_ATTEMPT, BREAKOUT_PRICE_CONFIRMED, BREAKOUT_VOLUME_CONFIRMED, FAILED. Record actual values and reasons; missing volume evidence is unknown, not pass. Freeze fitted boundary for each signal's as-of time and preserve versioned results. A close above the upper line with insufficient volume is price-only, not volume-confirmed. Use synthetic positive cases for horizontal rectangle and slight descending channel; negatives for no prior pole, deep pullback, wide flag, rising channel, steep decline, triangle, wick-only and failed breakout. Obtain real labeled positive and negative examples before validating numerical defaults. Do not force mutually exclusive labels if both detectors independently pass; preserve both and deduplicate company in approval queue without losing evidence.

## Shared volume, lifecycle and outcome rules (v1.0)
All numerical thresholds are uncalibrated daily research settings. Production qualification remains disabled pending held-out validation and a separate release decision. Use completed bars and causal, readiness-approved data. Compute final contraction/shelf median volume divided by median volume of the prior bullish advance for VCP; compute all flag bars versus pole bars for bull flags. Exclude breakout bars; use the exact window endpoints in the implementation contract. A ratio <= 0.80 passes dry-up; a higher ratio fails; missing or nonpositive baseline is unknown. Dry-up failure or unknown does not erase a price-geometry detection, but prevents volume-confirmed status and qualification. Breakout volume is measured against the median of the 20 completed bars strictly before the breakout; >= 1.5 passes. Both dry-up and breakout volume must pass for BREAKOUT_VOLUME_CONFIRMED. Keep separate pass/fail/unknown values and reasons. An unconfirmed intraday crossing cannot be inferred from incomplete daily data; a completed bar whose high crosses but close does not is BREAKOUT_ATTEMPT. Freeze geometry, support and resistance using data known before the breakout bar; do not relabel earlier signals when later swing confirmation arrives.

For pooled outcome statistics, use a single event per ISIN and research episode (same evaluation horizon, anchored at the first qualifying signal time); deduplicate overlapping signal horizons and keep both pattern tags and separate per-pattern diagnostics. Do not merge repeated independent episodes after the prior horizon ends. Use the same price basis, outcome horizon and denominator for comparable metrics; label per-pattern cohorts as overlapping and never sum them for pooled metrics. Track geometry agreement against independently labeled positive/negative charts separately from subsequent price outcomes. A failed price target is not automatically a geometry false positive. Do not use future returns for setup labels.

## Binding implementation contract (clarifications override earlier descriptive wording)

The matching JSON is the exact parameter authority. This section resolves prior choices between possible algorithms. Changes require a new version.

- **Research only:** True
- **Weekly detector enabled:** False
- **Extended profile enabled:** False
- **Swing policy:** Completed bars only; confirmed symmetric extrema; earliest bar wins equal extrema within window; discard a bar that is simultaneously a high and low; collapse consecutive same-kind extrema to more extreme, earliest on ties; use contiguous alternating confirmed swings, never skip an adverse intervening swing.
- **Selection policy:** Enumerate permitted candidate windows from completed data; retain deterministic candidate evidence; representative per pattern/ISIN/as_of is most recent pivot-known time, then earliest base start, then chronological lexicographic swing indices. No later returns or arbitrary outlier removal.
- **Breakout policy:** Evaluate bar t only against geometry frozen at t-1; high strictly above upper boundary and close at or below is attempt; close strictly above is price confirmed, and both volume tests must pass for volume confirmed; record first recognition, never backdate. After confirmation, close below frozen final support is failed. Retain original signal record.
- **Weekly data policy:** May aggregate complete exchange weeks; no weekly detection until a separate calibrated profile is approved.
- **Research validation:** Label source charts without viewing future outcomes; acquire authorized point-in-time OHLCV and independent negative/ambiguous examples; chronological held-out split; report confusion matrix, misses/out-of-profile and outcome performance separately. Explicit release review required before production qualification.
- **Pole:** P0 preceding confirmed swing low and P1 subsequent confirmed swing high, 3–20 completed bars inclusive; flag starts immediately after P1. Gain uses high/low; efficiency uses close at P1 minus close at P0 divided by sum of absolute consecutive close changes across same endpoints; denominator zero or net close change nonpositive rejects.
- **Boundary fit:** For each contiguous pre-breakout flag window, OLS-fit highs and lows separately against zero-based bar index; shift upper intercept upward by maximum positive high residual (or zero) and lower intercept downward by maximum positive predicted-low minus actual-low residual (or zero). Normalize by median flag close. Touch is a bar high/low within 1.5% of median flag close from corresponding boundary. Require two touches each on four distinct bars in total (choose disjoint touch pairs). Three-bar flags remain FORMING. Freeze fits before testing next bar. Do not remove earlier outliers.
- **Channel shape:** Check both slope bounds, difference and total decline; require positive width at every flag bar and projected breakout bar, width fraction <=0.10; reject wedge/pennant if absolute change of fitted width from first to last flag bar divided by first width exceeds 0.25. This extra 25% width-change bound is an engineering research choice, not sourced from the workshop.
- **Containment:** At least 90% of pre-breakout closes within fitted channel plus touch tolerance. Envelope fit makes close containment generally redundant with valid OHLC; retain as invariant and do not present as independent strength evidence.
- **Support:** Before breakout, projected lower boundary; after breakout use frozen lower-boundary value evaluated at breakout index. No future fit changes to original signal.
- **Dry up:** Median volume of all pre-breakout flag bars divided by median volume of pole bars, inclusive of P0 and P1; missing volume or nonpositive denominator unknown.
