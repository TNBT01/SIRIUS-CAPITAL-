# SIRIUS CAPITAL — VCP technical rulebook
Version: v1.0-research | 2026-11-24 | Status: frozen daily implementation baseline; uncalibrated; production qualification disabled.

## Scope and authority
Sources: user-supplied `vcp workshop with watermark (1)(1).pdf` (W, 46 pages), `vcp example -2.pdf` (E, 20 pages), and the user's description of alternating pullbacks and recoveries toward a horizontal pivot. All page numbers are physical PDF pages. The source charts are visual examples, not machine-readable OHLCV or evidence of predictive accuracy. This is an independent detector specification derived from them, not a verbatim reproduction. Numeric settings are frozen research defaults for implementation, not workshop rules. The user authorized finalizing this baseline; execution of coding remains a separate handoff.

## Source-derived observations
- W19: long-term trend, current action and a low-risk pivot matter. Other listed base durations refer to distinct named formations, not universal VCP durations.
- W21–22: diminishing supply is expressed by smaller pullbacks and contracting activity; buying demand on recovery matters.
- W23: Netflix example marked 27 weeks, 27/8, 3 contractions; pullbacks labeled approximately 27%, 17%, 8%. This is one example, not a mandatory depth, duration or contraction count.
- W25: two pivot diagrams; a common upper resistance or a final local pivot below the earlier base high can be valid.
- W26–27: annotated successive contractions and a pivot near the right edge; examples use moving averages, but no universal MA thresholds are specified here.
- W28–31: follow-through over 2–3 days or longer, favorable closes and volume behavior are post-breakout observations; low-volume breakout and heavy selling are warnings. Do not use future confirmation to label a pre-breakout setup retrospectively.
- W35,38,43–45: tighter risk reference near the final contraction, and failed breakout/position management illustrations. Not automatic trading instructions or guaranteed returns.

## Geometry — user requested / visually supported
1. A prior bullish advance, followed by an orderly base; no isolated random sideways range qualifies as VCP.
2. Identify alternating significant swing highs and subsequent swing lows, with recoveries between them. Avoid selecting every tiny candle wiggle.
3. Successive peak-to-trough percentage depths must shrink materially. Rising lows and smaller price ranges are preferred; a near-flat pair of lows is a review case, not automatic proof of a VCP.
4. Type A: repeated recoveries toward a common horizontal resistance zone. Highs do not have to be identical ticks. Final tight shelf may qualify as the last contraction if earlier waves exist.
5. Type B: earlier swing highs may be above the final pivot. Require decreasing contraction depth, orderly lows, and repeated recovery toward a local right-side resistance zone. A final local pivot is not necessarily the historical base high. A falling series with no meaningful recovery is not a VCP.
6. Volume tends to diminish during pullbacks/final contraction and expand on recovery/breakout. Compare with prior comparable periods; do not infer institutional buying from volume alone. Pages without visible volume cannot establish volume rules empirically.
7. A setup near the pivot is distinct from a breakout. Proposed confirmed breakout = a completed candle closing above the pre-existing pivot zone; wick-only crossing is an attempt. Low-volume breakouts must be distinguishable from volume-confirmed breakouts. A close below final structural support after a breakout is a failure signal (proposed implementation, not a trading order).

## Deterministic measurement proposal
Use chronological, completed, readiness-approved OHLCV; daily or completed exchange-week aggregate, separately. Never mix providers, adjustment bases or intervals silently. Use raw tradable prices separately for execution research. Compute swing points with symmetric local extrema of high/low, confirmed only once right-side bars exist; collapse consecutive highs or lows to the more extreme point with deterministic tie-breaking. Require alternating H_i, L_i, H_(i+1), L_(i+1). A recovery must be meaningful, not a single noisy tick. Depth d_i = (H_i-L_i)/H_i; recovery fraction = (H_(i+1)-L_i)/(H_i-L_i). For Type A estimate pivot from median of relevant recovery highs; define the zone using their tolerance, with the upper zone edge at the highest accepted resistance touch. For Type B use only the final local resistance touches (exclude the original higher base high). Freeze pivot before evaluating breakout candle. Compare closes to pivot upper edge; do not use breakout candle to fit resistance. Compute median volume for completed pullback legs and final consolidation vs preceding bullish advance; exclude breakout bar from baseline. Use ATR/range metrics as supporting features, not a substitute for wave structure. Store exact swing dates, prices, depths, pivot zone, volume measures and rule results.

## Frozen daily research parameters
Daily research defaults only; tune/validate using labeled examples plus negatives and held-out data. Weekly parameters require separate approval rather than treating a day as a week.

| Parameter | Research value | Rationale |
|---|---:|---|
| Main swing confirmation | 3 / 3 bars | Confirm only after right bars close |
| Final swing confirmation | 2 / 2 bars | Shorter latency; causal shelf alternative below |
| Base length | 15–75 sessions | Strict recent-base profile, not universal |
| Prior advance | >= 25% over 15–40 preceding sessions | Stronger bullish context |
| Significant contractions | 2–5 | Include two-cup examples |
| Initial depth | 12–35% | Reject shallow noise in strict profile |
| Maximum next/previous depth ratio | 0.75 | At least 25% relative reduction per step |
| Final/initial depth ratio | <= 1/3 | Cumulative contraction requirement |
| Minimum recovery fraction | 0.60 | Also require a meaningful return to the applicable pivot zone |
| Final depth | <= 5% | Strict tightness |
| Type B pivot distance below base high | <= 12% | Limit overhead resistance |
| Resistance touch tolerance | 3% of pivot | Similar highs, not exact ticks |
| Minimum resistance touches | 2 | Distinct pre-breakout touches |
| Near-pivot distance | 0–3% below upper edge | Setup alert |
| Final shelf length | 4–10 completed bars | Alternative to symmetric final swing |
| Final consolidation median / prior advance median volume | <= 0.80 | Dry-up gate for volume-confirmed state |
| Breakout volume / previous 20-bar median | >= 1.5 | Independent breakout confirmation |
| Breakout buffer | 0% | Strict close above frozen zone edge |

The strict profile may reject genuine longer/larger VCPs, including the W23 example (27 weeks, final 8%). Preserve that example as a geometry benchmark and record out-of-profile rather than relabeling it negative. No long-base or weekly profile is approved yet.

## Causal final shelf and recovery
For ordinary legs use 3/3 confirmed swings. For the final leg use 2/2 only once both right bars are complete; never backdate recognition. Alternatively, enumerate 4–10 completed pre-breakout shelf bars with at least one prior genuine confirmed contraction and recovery. Require chronological distinct-bar H–L–H evidence: two separated highs near the frozen local resistance zone, an intervening low, and a recovery close back within the zone (use the 3% tolerance). Compute shelf depth from maximum high and minimum low of the shelf; the low must occur between the two touches. Reject if that ordering is absent, the shelf contains a new material lower low, or the shelf is merely a low-ATR rectangle without earlier contraction. Count the shelf once as final contraction, never both shelf and symmetric swing for the same leg. If evidence is insufficient keep FORMING. A 4-bar shelf is possible without pretending a 2/2 extremum has already been confirmed. For all completed legs require recovery fraction >=0.60. Type A recoveries must approach the common resistance; Type B earlier recoveries need not reach the later local pivot, but final touches must approach it and its upper edge must be >=0.88 times the base high. Apply the recovery-close test to common/local pivot touches as specified below. Freeze the accepted pivot before breakout. Enumerate causal candidates deterministically; do not select by later return.

## Lifecycle and rejection
DATA_BLOCKED -> NO_PATTERN / FORMING / NEAR_PIVOT / BREAKOUT_ATTEMPT / BREAKOUT_PRICE_CONFIRMED / BREAKOUT_VOLUME_CONFIRMED -> FAILED (if subsequent invalidation). Mark data insufficiency separately from pattern rejection. No future bars may determine an earlier signal. Record as_of, pivot_known_at, detected_at, rulebook version/hash, source series hash and pass/fail/unknown reasons. Reject expanding contractions, wide noncontracting oscillations, persistent downtrend, malformed/outlier data, unresolved material actions in window, and breakdown of support. Neither future price gains nor a large positive move alone constitute a valid VCP.

## Visual review inventory — all 20 example pages
Provisional geometry labels based on the visible annotated setup, not measured values or verified historical signals. Future candles to the right of pivot are outcome context only. All pages require exact date/pivot annotation and independent point-in-time OHLCV before they become tests. Some drawings contain ambiguous marks; retain review status.

| E page | Chart label | Candidate interpretation |
|---:|---|---|
| 1 | ADANIPOWER | Broad waves then tight rectangular shelf; local pivot candidate |
| 2 | ALEMBICLTD | Two rounded contractions under near-common ceiling; Type A |
| 3 | ALKYLAMINE | Separate pullbacks, then tight shelf; pivot/overhead highs need review |
| 4 | APOLLO TUBES (APL Apollo) | Two rounded bases; final local pivot |
| 5 | ATGL | Declining swing highs, shallower lows, tight shelf; Type B |
| 6 | CHOLAFIN | Mixed rising/uneven highs and marked rejection/caution; ambiguous, do not auto-label positive |
| 7 | CYBERTECH | Declining highs, nearly flat floor, final shelf; borderline, recovery and low structure review |
| 8 | GPIL | Wide first pullback, smaller second, local shelf; Type B |
| 9 | GODAWARI POWER | Base rectangle after sharp rally and visible volume dry-up/expansion; possible VCP/flag overlap |
| 10 | GRAVITA | Descending channel followed by another consolidation; separate intervals, mixed VCP/flag review |
| 11 | HINDUJA GLOBE | Repeated near-level highs and higher lows; Type A/local pivot |
| 12 | IIFL | Lower highs and progressively shallower lows; Type B |
| 13 | JINDAL STAINLESS | Large initial contraction then smaller right-side ranges; Type B |
| 14 | KECL | Deep first pullback, smaller next, narrow local shelf; Type B |
| 15 | LINDEINDIA | Shallower pullbacks with rising lows and local resistance; Type B |
| 16 | NAHARSPING | Successive recovery/pullback structure with lower local pivot; Type B |
| 17 | OLECTRA | Broad initial decline followed by smaller swings and local pivot; Type B; printed entry/stop not universal |
| 18 | PRINCEPIPE | Higher lows and final local pivot; Type B |
| 19 | SAIL | Two broad-to-tight contractions under near-common ceiling; Type A |
| 20 | TITAN | Lower swing highs and tighter ranges; final local pivot; equal-low tolerance review |

## Validation before qualification
The two geometry variants, numeric policy and shared volume gate are frozen for research implementation. Add independently labeled positive and negative setups, ambiguous examples, and failed breakouts. Build deterministic synthetic OHLCV fixtures for both geometry variants, noisy flat ranges, noncontracting waves, monotonic decline, wick-only crossing, low volume, missing sessions and price-basis issues. Validate held-out historical cases without look-ahead, measure false positives and missed detections. Do not infer success probability from winner-only example PDF. This rulebook is technical only; earnings/fundamental rules and post-entry management remain separate phases.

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
- **Prior advance:** Choose preceding low-to-first-base-high endpoint span of 15–40 sessions inclusive, using highs/lows for price gain. Start must precede base high; retain actual endpoints. Evaluate all admissible starts and deterministically choose maximum gain then earliest start.
- **Depth and recovery:** Use positive swing depth (H-L)/H, recovery (next high-L)/(H-L), inclusive thresholds; each completed leg must recover >=0.60. For final leg use its recovery high known before breakout. H and L must be different chronological bars. Last leg may instead use the shelf method.
- **Pivot:** Use at least two distinct pre-breakout recovery/touch highs within ±3% of their median. For A include the first base high and all completed recovery highs; for B use final local recovery highs only, including the pre-final-leg high, with final upper edge >=0.88*base high. Upper edge=max accepted touch highs; recovery close within 3% of applicable zone center. Type B earlier recoveries must meet the recovery ratio; do not force them into the local pivot zone. Base high=max high from first base high through final pre-breakout bar.
- **Support:** Final swing low or final shelf minimum; invalidate forming candidate on completed close below its frozen support; do not relabel previous detections.
- **Shelf:** 4–10 consecutive completed bars; at least one earlier completed contraction and recovery; distinct H-L-H ordered bars with low between two resistance touches, earlier confirmed contraction low not undercut by shelf, recovery close within pivot zone tolerance; shelf depth (max high-min low)/max high; count once; no future bars.
- **Dry up:** Median volume of final contraction from high through recovery inclusive, or all final shelf bars, divided by median volume of prior advance through first base high (exclude overlapping first base high from prior volume). Both windows nonempty; missing volume or nonpositive denominator unknown.
