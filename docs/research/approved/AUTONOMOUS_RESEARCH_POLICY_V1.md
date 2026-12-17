# Autonomous Research Policy v1

**Version:** autonomous_research_v1  
**Effective:** 2026-11-28  
**Authority:** User-directed amendment to architecture V3.2 and decisions D1-D8.  
**Scope:** Local research qualification and next-session research watchlist only. This policy does not authorize trading, guarantee returns, or claim independent verification.

## Superseding decisions

Manual technical approval is optional and does not gate fundamental work. A current eligible technical detection automatically proceeds to available-data normalization and fundamental evaluation. The existing VCP and Pole & Flag JSON rulebooks remain the exact geometry authority; their numeric thresholds and versions are unchanged. The project reruns those detectors against stored, provider-supplied OHLCV and records a new research-policy version. Prior DATA_BLOCKED rows and prior preview results remain historical evidence; they are not promoted or relabeled.

Raw provider candles are used exactly as stored, with one instrument, currency, timeframe and compatible price basis. A missing session may use an explicitly identified alternative source only after the same instrument's most recent Upstox session matches that source on all five OHLCV fields. Store both sources' evidence and the exact overlap, then retain the supplemental bar's source and payload hash in the detector input. A mismatch or absent overlap prevents admission. No additional price adjustment is applied. The default Upstox basis label is provider_supplied_methodology_unspecified. The supplemental basis label exact_ohlcv_overlap_with_upstox describes the specific overlap check and leaves both providers' adjustment methodologies unspecified.

An unknown complete history of corporate actions is not a universe-wide blocker. A known in-window material action or an observed material price discontinuity makes the affected pattern review_required; it does not erase detector evidence. A provider response containing no actions is recorded as no_events_returned, never no_events_occurred.

## Price-series admission and freshness

Before geometry runs, validate source/instrument identity, a single daily series, ascending unique sessions, finite positive OHLC, OHLC envelope consistency, and nonnegative finite volume. Invalid bars or rulebook-reported insufficient lookback produce data_blocked for the affected detector. Missing exchange sessions are identified from the versioned NSE session calendar; the evaluation date is the last candle actually present.

Price-basis quality labels are:

- provider_supplied_methodology_known
- provider_supplied_methodology_unspecified
- independently_cross_checked
- material_discontinuity_detected
- conflicting_source_data

Only material_discontinuity_detected or conflicting_source_data within a candidate's actual pattern interval changes that candidate to review_required. Such evidence outside the interval is retained as a warning. A stale final candle does not invalidate historical geometry or stop its fundamental evaluation; it prevents a fresh next-session watchlist.

For data-quality triage, an absolute close-to-close change of at least 35% is a discontinuity flag. This is a review trigger, not a pattern threshold or adjustment factor. The policy records event date, prior/current closes, return, source, and whether a stored action overlaps it. It never adjusts prices or infers a split ratio. Missing action evidence stays unknown.

A next-session watchlist requires the latest available candle to match the latest completed NSE session from the stored calendar, a current eligible-universe report within its configured freshness window, no material in-window unresolved data issue, and a strong fundamental verdict. Historical research results may still be displayed with an explicit stale-data state.

## Financial-source and normalization policy

Use validated existing records first, then the existing Upstox statement/profile/ownership responses, then available official NSE/BSE filings and company investor-relations records. Use Yahoo Finance/yfinance only when its access and data-use terms permit this project. Do not scrape undocumented endpoints, bypass access controls, invent a value, or silently combine different bases. Provider-only values have provider_reported_unverified source confidence; a successful response or normalized unit does not mean independent corroboration.

The source response hash, source/job, retrieval time, original line-item label, reporting-period label, accounting basis, original unit, canonical unit, and normalization-policy version are retained. Upstox monetary statement values documented in crore are scaled to INR; EPS remains INR/share and is never multiplied by crore. Quarterly category values are quarterly; full_statement values remain annual. Consolidated and standalone series are never mixed. Missing values remain null. Conflicting authoritative and secondary values use the official filing when period, concept, currency, basis, and unit match; otherwise the metric is unresolved.

## Reporting coverage and fundamental verdict

Fundamental policy version: fundamental_autonomous_v1_2026_11. The core comparison window is consolidated by default; a standalone fallback is permitted only when consolidated records do not exist and is labeled standalone throughout.

For non-lending, non-bank operating companies, mandatory evidence is:

1. Three latest consecutive quarterly revenue year-over-year comparisons, each strictly above 0%.
2. Two latest consecutive quarterly EPS year-over-year comparisons, each at least 20%.
3. Three-year annual revenue CAGR strictly above 0%, requiring four comparable annual endpoints.
4. Latest annual EPS growth strictly above 0%.
5. ROE at least 15%.
6. ROCE at least 15%.
7. Latest annual operating cash flow strictly above 0.
8. Net debt/EBITDA at most 3.0, when the concepts needed to calculate it are explicitly present and comparable.

These numeric gates retain the existing fundamental_v1_research_2026_11 research thresholds. The user's authorization activates them as versioned research policy; it does not convert them into regulatory or performance guarantees. Reporting periods are compared by actual period end and source availability. Growth is unresolved when its comparison base is zero/negative or the periods are not comparable; it is not coerced to zero.

ROE = annual net profit attributable to ordinary shareholders divided by average opening/closing shareholders' equity. ROCE = (PBT + explicit finance costs - explicit other income) divided by average capital employed, where capital employed = total assets - current liabilities. If an input or aligned balance-sheet date is absent, the ratio is missing. Operating margin = operating profit / revenue; net margin = net profit / revenue. Net debt/EBITDA = (explicit interest-bearing debt - explicit cash and cash equivalents) / explicit EBITDA. EBITDA may be derived only as EBIT + separately reported depreciation/amortization; it is never equated with operating profit. Current ratio = current assets / current liabilities. Cash-flow/profit = operating cash flow / net profit when net profit is positive. FCF = operating cash flow - explicitly reported capital expenditure. Derived values retain all input record IDs and formula text.

For the stored Upstox annual balance-sheet response, `history.total_asset` and `history.total_liability` are provider-reported crores and are normalized to INR with raw-response provenance. A `full_statement` concept is preferred where it supplies the same total, preventing duplicate period inputs. When no explicit shareholders' equity concept exists, it may be derived as total assets minus reported total liabilities; the derived row retains both source-record IDs and formula. This remains provider-reported, unverified evidence and cannot be presented as independently corroborated.

Banks, insurers, NBFCs, and lenders use `financial_sector_research_v1_2026_11`, not industrial-company leverage rules. Its base evidence is annual net-profit growth, ROE, quarterly EPS growth when comparable, and relevant institution-specific measures (bank GNPA/NNPA and capital adequacy; insurer solvency; lending-NBFC GNPA/NNPA). No numeric research cutoffs for these subsector measures are approved in V1. An observed or missing value remains `review_required` until its applicable versioned threshold is established. EBITDA, net debt/EBITDA, current ratio, and industrial working-capital tests are not applied.

Reliable evidence of a decisive failure on an applicable mandatory check yields `weak_fundamentals`, with any other evidence gaps still shown. Missing or conflicting mandatory evidence yields `needs_review` if there is no established mandatory failure. All applicable mandatory checks must pass for `strong_fundamentals`. Annual threshold checks use the latest reporting year present in accepted annual evidence. Optional margins, ownership trends, competitors, management commentary, valuation, and announcements enrich the result without affecting the core verdict. Optional metrics without a threshold are displayed without pass/fail. No aggregate score or weighting is used in v1.

## Combined outcomes and watchlist

Every eligible company receives one persisted screening outcome: VCP_STRONG, VCP_WEAK, POLE_FLAG_STRONG, POLE_FLAG_WEAK, TECHNICAL_REVIEW, NO_VALID_PATTERN, or DATA_QUALITY_REVIEW. Pattern variants remain separate evidence; final counts and watchlist rows deduplicate by ISIN. Missing fundamental evidence does not erase a valid technical pattern.

The watchlist includes only strong-fundamental technical candidates with fresh latest-session prices and no unresolved material issue in the pattern interval. It is research-only. Ranking is deterministic and lexicographic, with no weighted score: (1) breakout-volume-confirmed, then price-confirmed, breakout-attempt, near-pivot, forming; (2) stronger measured volume confirmation/dry-up; (3) smaller distance to the rulebook pivot; (4) more complete eligible history; (5) symbol. Each field and reason is shown. If the final session is stale, the result is unavailable_stale_market_data, not an empty no-candidates assertion.

## Source authorization status

The user authorizes the existing Upstox APIs and permitted public official sources for this research system. Current Upstox authentication still requires a valid token; a configured but HTTP 401 credential cannot collect new data. Yahoo/yfinance use remains conditional on its usage terms. No paid source or new subscription is authorized. The current universe/report and stored Upstox data remain usable with source and freshness disclosures.
