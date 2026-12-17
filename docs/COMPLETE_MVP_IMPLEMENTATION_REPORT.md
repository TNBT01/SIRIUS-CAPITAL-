# SIRIUS CAPITAL Complete MVP Implementation Report

**Checkpoint:** 2026-11-29  
**Runtime observation:** 2026-11-28 UTC, with the latest completed NSE session dated 2026-11-27.  
**Status:** Autonomous research screening and candidate evaluation now run from stored data. A fresh next-session watchlist is not yet possible because stored candles are stale and the candidate evaluations lack mandatory financial periods and ratios. No production qualification or trading is enabled.

This report supersedes the earlier live-state conclusions in `PIPELINE_RECOVERY_REPORT.md` and the older checkpoint entries in `DEVELOPMENT_STATUS.md`. Historical entries remain as audit context. The user-directed `autonomous_research_v1` policy and the decisions amendment in `USER_DECISIONS.md` supersede conflicting approval, adjusted-price, and scaling gates in older documents.

## Work completed

- Reran the approved VCP and Pole & Flag detectors over the complete eligible universe using the stored Upstox OHLCV series. Results retain detector/rulebook versions, rulebook hashes, candle-series hashes, price basis, pattern measurements, corporate-action/discontinuity context, and research-policy version. Earlier preview or blocked rows were not relabeled.
- Removed technical approval as a prerequisite for fundamental normalization and evaluation. Current research detections automatically reuse stored source records, normalize eligible Upstox data, calculate available metrics, and save one current evaluation per candidate company.
- Connected a research-eligible detection to the existing cadence-aware collection scheduler for that candidate only. It considers corporate actions, quarterly/annual statements, balance sheet, cash flow, profile and holdings, while respecting active-job and refresh-cadence checks. The isolated integration test queued 11 candidate jobs on first detection and none on a repeated detection. No live screening rerun or new collection job was issued after adding the hook; existing database job counts remained unchanged.
- Connected terminal Upstox financial and NSE filing jobs to source normalization and reevaluation of that company's still-current research detections in the worker. Failed collection jobs are not evaluated as successful data; completed-with-issues jobs preserve their missing-input review status. The worker output records the reevaluation verdict, normalization count and issue count.
- Connected the ordinary daily-run completion path to the same bounded, batch-25 stored-data screen. The existing missing-NSE-report path uses it as well. The screening stage records stale-market-data issues and leaves the run in `completed_with_issues`; it does not create a duplicate daily run or bulk collection request.
- Kept raw provider OHLCV unchanged and explicitly labeled `provider_supplied_methodology_unspecified`. No split/bonus adjustment is inferred. Missing corporate-action completeness does not block the entire research universe; known in-pattern events or discontinuities require pattern review.
- Corrected Upstox balance-sheet normalization to read annual totals from the provider `history` and `full_statement` response sections. EPS remains INR/share; monetary concepts retain INR/crore normalization provenance. Shareholders' equity and ROE may be derived only from explicitly reported assets and liabilities, with input record IDs and formula recorded.
- Added the research-only core fundamental policy `fundamental_autonomous_v1_2026_11` and the separate `financial_sector_research_v1_2026_11`. Mandatory missing inputs produce review-required; missing optional enrichment does not block. No weighted aggregate score is used. Industry-specific financial thresholds not approved in the existing rulebook remain review-required.
- Corrected the screener to select and deduplicate detector rows within the active autonomous policy before comparing with each company's latest candle. This prevents newer legacy blocked rows from hiding current research results.
- Kept the existing approval records and optional review/audit functions. The research workflow no longer waits for them.

## Universe, market data, and jobs

The latest imported market-cap report is dated **2026-11-23**. The database has **2,201 registered companies** and **683 eligible, uniquely mapped NSE EQ companies** under the existing strict market-cap policy. Each eligible company has one active mapped NSE instrument.

The eligible universe has **161,705 stored daily Upstox candles covering 683/683 companies**. The observed per-company history is 16 to 247 bars (median 247). The broader raw table contains records for companies outside the eligible universe as well. The latest completed NSE session is **2026-11-27**; stored eligible candles end on **2026-11-26 for 679 companies** and **2026-11-25 for 4 companies**. None has a 2026-11-27 candle, so none is fresh for the next-session watchlist.

Verified adjusted-series coverage is **0 rows / 0 eligible companies**. Corporate-action storage contains **7 provider-reported events across 5 eligible companies**; independent evidence hashes are absent, so independently evidenced coverage is **0/683**. A provider response with no events is treated as unknown coverage, not proof that no event occurred. All 16 current patterns were research-eligible under the in-window event/discontinuity check; their provider history remains unverified.

The last database job reconciliation recorded **826 completed, 6 completed-with-issues, 4 failed, and 0 queued/running/retry jobs**, with **0 expired (stale) collection leases**. These totals were unchanged after the sequential API/worker reload. The 12-company candidate-fundamentals batch had 72 jobs: 69 completed and 3 failed local validation after HTTP 200. The failed responses were two SUNDARMFIN income-statement payloads with nonnumeric history values and one HORIZONIND profile lacking required description/sector fields. Unchanged failure payloads were not retried. There are no pending bulk collection requests from this checkpoint.

The preserved legacy normalization set remains **627 records marked `needs_review` across 11 companies**. Current-policy normalization added **962 provider-reported records across the 12 candidates**; the new rows are normalized for research calculations but are not independently verified. Official candidate filing documents remain 0.

Current persisted readiness projections are: raw candles **682 partial / 1 needs-review**; adjusted candles **683 not-started**; corporate actions **5 needs-review / 678 not-started**. For the 12 technical candidates, profile and annual/quarterly income readiness each show **11 needs-review / 1 failed** (the other 671 eligible companies are not started); consolidated balance sheet, cash flow, and ownership each show **12 needs-review / 671 not-started**. Documents remain **683 not-started**. These are collection/readiness states, not detector verdicts.

The existing 2026-11-27 daily run (`2b99061e-c797-4488-8eec-d99030a3c5e3`) remains the same run; it completed with issues after bounded local report checks because its authorized NSE report archive is missing. No duplicate run was created. The collection worker entry point is `python -m app.worker --loop`. After the final sequential reload, health showed one live idle worker (`DESKTOP-B64UN9L:6756`) with a fresh heartbeat, no active operation, and PostgreSQL connected; older heartbeat rows are stale history. Upstox authentication remains `not_checked` by health. A separate prior authenticated-provider attempt returned HTTP 401; configuration presence is not proof of usable credentials.

## Technical screening results

The full-universe autonomous run used engine `daily_research_v2_autonomous`, policy `autonomous_research_v1`, and the unchanged VCP / BULL_FLAG `1.0-research` rulebooks. It processed **683/683 companies** in bounded batches. It stored **10 VCP variants across 6 companies** and **6 Pole & Flag variants across 6 companies**, for **16 detector variants across 12 unique companies**. No pattern is described as independently verified. The detector's `BREAKOUT_PRICE_CONFIRMED` state is a rulebook state computed from its stored input series, not an independent source-verification claim.

VCP state counts: **4 price-confirmed variants across 2 companies**, **4 near-pivot variants across 4 companies**, and **2 forming variants across 2 companies**. Pole & Flag state counts: **1 breakout attempt**, **3 near-pivot**, and **2 forming**, each across the same number of unique companies. There are **671 companies with no valid pattern**, **0 data-blocked companies with stored history**, and no eligible company left unclassified after the policy-version reconciliation. Pattern variants are kept separate; company totals are deduplicated.

All **16 current candidate variants** are dated **2026-11-26**. Across the complete persisted autonomous outcomes, VCP has 10 active-pattern variants and 1,356 no-pattern variants (1,348 dated Nov 26 and 8 dated Nov 25); Pole & Flag has 6 active-pattern variants and 677 no-pattern variants (673 dated Nov 26 and 4 dated Nov 25). The 12 current companies have **0 technical approvals**; approvals are no longer a workflow gate, and the detections remain research classifications rather than verified production qualifications.

| Company | Symbol | Pattern evidence saved |
| --- | --- | --- |
| MANORAMA INDUSTRIES LTD | MANORAMA | VCP lower-local-pivot, near pivot, ₹1,907.80 |
| THE GE SHPG.LTD | GESHIP | VCP lower-local-pivot near pivot at ₹1,557.90; horizontal-resistance forming at ₹1,582.00 |
| PVR INOX LIMITED | PVRINOX | Pole & Flag mild-descending-channel forming, ₹1,731.80 |
| POLY MEDICURE LIMITED | POLYMED | Pole & Flag mild-descending-channel near pivot, ₹1,667.03 |
| POWER MECH PROJECTS LTD. | POWERMECH | Pole & Flag mild-descending-channel near pivot, ₹2,466.36 |
| BEML LIMITED | BEML | VCP lower-local-pivot near pivot at ₹2,090.00; horizontal-resistance forming at ₹2,155.00 |
| HBL ENGINEERING LTD | HBLENGINE | VCP lower-local-pivot near pivot, ₹776.95 |
| CUPID LIMITED | CUPID | Two VCP variants, price-confirmed, ₹369.60 pivot |
| ALLIED BLEND N DISTILS L | ABDL | Two VCP variants, price-confirmed, ₹808.45 pivot |
| SUNDARAM FINANCE LTD | SUNDARMFIN | Pole & Flag mild-descending-channel forming, ₹4,424.83 |
| HORIZON INDUSTRIAL PRKS L | HORIZONIND | Pole & Flag mild-descending-channel breakout attempt, ₹49.88 |
| CENTRAL DEPO SER (I) LTD | CDSL | Pole & Flag mild-descending-channel near pivot, ₹1,451.81 |

All candidates use provider-supplied OHLCV with unspecified adjustment methodology, as-of 2026-11-26. Research charts are served against the exact matching stored candle-series hash. Technical fixture tests cover positive and negative VCP and Pole & Flag geometries, rejection conditions, persistence, and the current-versus-legacy policy boundary. Real historical detections are not an independent labeled benchmark set.

### Reproducible detector samples

The live chart-evidence API returned `matched: true` for each sample below, confirming that the stored series hash corresponds to the candle inputs served for the chart. All three use 1D Upstox provider candles with unspecified adjustment methodology and do not claim independent verification.

- **CUPID VCP positive sample:** ISIN `INE509F01029`, detection date **2026-11-26**, pattern window **2026-07-22–2026-11-26**, 247 bars. Identity `0cb357cba1933a6d8cee5070c19c3c1793e9aeecf1e48a9f8ab975bb7857b330`; input-series SHA-256 `48e3e6af066c34d03ae53a98e4a612a0c946cac87e10dc01a666a39f2c066741`. The prior advance was **40.82% over 39 bars** (₹203.81 low on Jul 22 to ₹287.00 high on Sep 16), passing the 25% minimum over 15–40 bars. The first contraction was **14.29%** (₹287.00 to ₹246.00); its recovery reached ₹368.95 on Oct 12. The final shelf measured **3.65%**, with two pivot-zone touches on Nov 18 and Nov 20; final/initial depth was **25.53%**, below the 33.33% maximum. Pivot **₹369.60**, support **₹356.60**, latest close **₹371.10**. Shelf volume dry-up ratio was **0.3388** versus maximum **0.80** (pass). Close exceeded pivot, so state is `BREAKOUT_PRICE_CONFIRMED`; breakout-volume ratio was **0.9748** versus minimum **1.50** (fail). It is not volume-confirmed.
- **POLYMED Pole & Flag positive sample:** ISIN `INE205C01021`, state `NEAR_PIVOT`, date **2026-11-26**, pattern window **2026-10-30–2026-11-26**, 247 bars. Identity `d74649d3f3f1316755863f1f7c52fcce0ecd6d1c1141761460e820a77bbf4a2f`; input-series SHA-256 `2fcf8883d0cad59ea0cc7500513cfad61331fd9f0cbf49e082f230ec4be1d5d6`. The pole lasted **9 bars**, gained **19.06%** (minimum 15%), and had directional efficiency **0.8976** (minimum 0.60). The flag lasted **9 bars** (allowed 3–15), retraced **33.15%** (maximum 38.2%), contained **100%** of closes (minimum 90%), had width **3.92%** (maximum 10%) and relative width change **0.23%** (maximum 25%). Upper/lower boundary touch counts were **8/9** (minimum 2 each); volume ratio was **0.5241** (maximum 0.80). Support **₹1,602.46**, pivot **₹1,667.03**, latest close **₹1,635.90**, within the 3% near-pivot band. The chart geometry and rule checks are present in the stored evidence.
- **PERSISTENT negative sample:** ISIN `INE262H01021`, VCP as-of **2026-11-25**, 246 bars. Identity `fecea4e8e66f38395612ad0b72132d06735e211977ea59ff97c2e1dd25cc125a`; series SHA-256 `6ed834b9404330aed84682985239768479291fbae8002b03dcc0231eb89a78de`; chart match `true`. It was rejected for `base_longer_than_maximum`, `contraction_depth_did_not_tighten_enough`, `initial_contraction_depth_out_of_range`, and `prior_advance_below_minimum_or_too_short`. This is a screened no-pattern result, not a data-blocked company.

The VCP fixture named `test_vcp_variants_detect_geometry_and_confirmed_breakout_without_lookahead` checks that the pivot is known before the breakout and that the breakout result does not use a later shelf. The API reconstructs a sample's candle prefix through its detection date and validates its hash; it does not add candles after the detection date to the displayed chart input.

## Fundamental evaluation results

The automatic flow saved **12 current consolidated evaluations**: **0 strong**, **0 weak**, and **12 further-review-required**. The empty shortlist is not caused by an unfinished evaluator: calculations ran and missing mandatory inputs were retained as unresolved. The next-session endpoint reports research-only, zero strong evaluations, an empty list, latest completed session 2026-11-27 and next session 2026-11-30. The market data itself is stale, so this is not advertised as a fresh watchlist.

The current evaluation results include these core metrics (positive operating cash flow is a pass under the research policy; missing ratios and comparable periods remain review-required):

| Company | ROE | Latest annual operating cash flow | Evaluation blocker |
| --- | ---: | ---: | --- |
| MANORAMA INDUSTRIES LTD | 9.19% (fail, threshold 15%) | +₹2,504,200,000 | Comparable quarterly/annual growth, ROCE, and net-debt/EBITDA inputs missing |
| THE GE SHPG.LTD | 18.85% (pass) | +₹28,538,700,000 | Comparable quarterly/annual growth, ROCE, and net-debt/EBITDA inputs missing |
| PVR INOX LIMITED | 2.58% (fail) | +₹21,603,000,000 | Comparable growth periods, ROCE, and net-debt/EBITDA inputs missing |
| POLY MEDICURE LIMITED | 15.99% (pass) | +₹2,330,500,000 | Comparable growth periods, ROCE, and net-debt/EBITDA inputs missing |
| POWER MECH PROJECTS LTD. | 17.26% (pass) | +₹3,874,500,000 | Comparable growth periods, ROCE, and net-debt/EBITDA inputs missing |
| BEML LIMITED | 4.86% (fail) | +₹1,182,300,000 | Comparable growth periods, ROCE, and net-debt/EBITDA inputs missing |
| HBL ENGINEERING LTD | 2.99% (fail) | +₹7,384,400,000 | Comparable growth periods and ROCE/net-debt/EBITDA inputs missing |
| CUPID LIMITED | 9.15% (fail) | +₹461,200,000 | Comparable growth periods, ROCE, and net-debt/EBITDA inputs missing |
| ALLIED BLEND N DISTILS L | 13.55% (fail) | +₹3,619,600,000 | Comparable growth periods, ROCE, and net-debt/EBITDA inputs missing |
| HORIZON INDUSTRIAL PRKS L | -5.79% (fail) | +₹4,640,700,000 | Sector/profile, comparable growth periods, ROCE, and net-debt/EBITDA inputs missing |
| SUNDARAM FINANCE LTD | Not available | Not available | Provider classifies it as NBFC; quarterly EPS, annual profit/ROE, and institution-specific asset-quality inputs are missing |
| CENTRAL DEPO SER (I) LTD | 23.91% (pass) | Not used in current financial-sector branch | Provider profile also labels CDSL “NBFC”; annual profit growth is -13.54% (fail), while institution-specific metrics and quarterly EPS are missing |

The nonfinancial mandatory policy uses three latest quarterly revenue YoY checks (>0%), two quarterly EPS YoY checks (≥20%), three-year revenue CAGR (>0%), latest annual EPS growth (>0%), ROE and ROCE (≥15%), operating cash flow (>0), and net debt/EBITDA (≤3.0 when explicit comparable inputs exist). Formula definitions and the no-negative-base rule are in `AUTONOMOUS_RESEARCH_POLICY_V1.md`. A failed metric does not become a weak verdict while mandatory metrics remain missing. Financial-sector thresholds not approved in the source rulebooks are not inferred; presence alone never passes them. No unsupported score or ranking weight was introduced.

Provider-only records are labeled `provider_reported_unverified`; they are not official filing facts. The original 627 normalized candidate records marked `needs_review` were preserved. New provider normalization does not promote those legacy records or claim independent corroboration. Official candidate documents, verified ownership history, institutional trends, competitors and several optional business-quality inputs remain absent.

## Corporate actions and price basis

The immediate research policy uses stored raw provider OHLCV directly and applies no additional adjustment. The exact series is validated for source/instrument identity, chronological order, duplicate sessions, finite OHLC, OHLC envelope, volume, and available lookback before detection. A ≥35% absolute close-to-close move is only a review trigger; it is not treated as an adjustment factor. If a known event or material discontinuity overlaps an actual pattern interval, the candidate is marked for review; lack of complete event history does not block the universe. For the current candidate set, no stored event or discontinuity overlapped the detector's measured pattern intervals, but coverage remains unknown/incomplete.

## API and website reconciliation

After the final code reload, the API dashboard, autonomous screener, fundamental queue, and watchlist were checked against the same persisted database. The direct API and Vite proxy both returned HTTP 200; their dashboard count fields were equal (the response-time `observed_at` values differ as expected). The displayed values are: 2,201 registered; 683 eligible and with history; 10 VCP variants; 6 Pole & Flag variants; 12 unique technical companies; 12 evaluated; 0 strong; 0 weak; 12 review-required; and 0 watchlist. The screener's policy filter excludes legacy blocked rows when selecting current autonomous results. Initial values in the UI use loading states rather than rendering zero before the API response. Detection Review remains separate from ordinary research pages, and optional audit history does not gate evaluation.

The live site root and Vite API proxy return HTTP 200. The API exposes chart-evidence responses with the detection hash and matching provider candle inputs. No screenshot artifact was retained: the Windows computer-use skill's `node_repl` runtime is unavailable, the REA scenario rejected unsupported capture keys, and a local headless Chrome attempt failed when its GPU process became unusable. The temporary browser profile was removed; website verification is based on live HTTP/API responses.

## Validation

- **Full backend + PostgreSQL regression after candidate collection and worker reevaluation:** **210 passed, 0 skipped, 0 failed** in **471.70 seconds**, with two existing FastAPI lifecycle deprecation warnings. It used `SIRIUS_TEST_POSTGRES_URL` from the configured SQLAlchemy engine and unique temporary schemas.
- **Focused changed-path regression before the hook:** **23 passed** across daily pipeline, autonomous policy selection, technical detections API, dashboard, and universe incremental-window tests.
- **Candidate auto-collection integration test:** **1 passed** in **7.29 seconds** using an isolated SQLite database; verified candidate-only job creation and idempotency. The standalone invocation emitted a pytest cache-permission warning; the full suite disabled pytest's cache provider.
- **Worker reevaluation integration test:** **1 passed** in **19.37 seconds**; verified a completed financial job flows through normalization and evaluation for an active current candidate.
- **Frontend:** TypeScript check and Vite production build passed on the updated frontend before the final backend-only policy-selection fix. The build used Vite runner config loading on Windows; it emits the existing roughly 511 kB chunk-size advisory. No frontend source changed after that build. No dedicated frontend test script is defined; live HTTP/API responses were checked, but visual browser acceptance was unavailable as described above.
- **Providers:** no bulk data downloads were performed. Upstox health does not issue an authenticated request; the separate prior attempt returned HTTP 401. No NSE/BSE or company-IR filings were fetched in this pass.

## Changed files

- Backend: `app/api/routes.py`, `app/services/daily_pipeline.py`, `app/services/exchange_calendar.py`, `app/services/financial_normalization.py`, `app/services/fundamental_evaluation.py`, `app/services/technical_detections.py`, `app/services/vcp_screening.py`, and `app/worker.py`.
- Website: `frontend/src/App.tsx`.
- Tests: `tests/test_daily_pipeline.py`, `tests/test_financial_normalization.py`, `tests/test_fundamental_evaluation.py`, `tests/test_system_status_api.py`, `tests/test_technical_detections_api.py`, `tests/test_universe.py`, and `tests/test_vcp_screening.py`.
- Policy/docs: `README.md`, `docs/USER_DECISIONS.md`, and `docs/research/approved/AUTONOMOUS_RESEARCH_POLICY_V1.md`; this report and `docs/DEVELOPMENT_STATUS.md` record the final live state.

## Remaining genuine blockers and next smallest task

1. **Refresh:** Upstox is configured but the last authenticated request returned HTTP 401. No stored eligible candle reaches the 2026-11-27 completed session. Reauthorize the existing Upstox application/token, then fetch only the missing session(s) for one candidate first; do not repeat the historical universe request.
2. **Multi-source collection is incomplete:** The market-data registry has Upstox as its only financial-data adapter. The existing NSE filing adapter requires explicit listing/document metadata; automated BSE, company-IR, or Yahoo financial fallback is not implemented or validated. Candidate-only cadence-aware jobs now connect detections to the existing collector, but currently target Upstox only. Add an authorized source adapter or provide a validated filing for one candidate before claiming multi-source fallback.
3. **Fundamental evidence:** Start with GESHIP, which has a current VCP research result, ROE 18.85%, and positive annual operating cash flow. Obtain comparable consolidated quarterly revenue/EPS periods, four annual revenue endpoints and latest annual EPS, and explicit ROCE and net-debt/EBITDA inputs from authorized source records; preserve source and period provenance. Reevaluate automatically after the missing records are stored.
4. **Sector semantics:** Resolve SUNDARMFIN and CDSL's provider-reported “NBFC” sector labels against authoritative company filings. Do not apply unapproved financial-sector cutoffs or treat the provider label as verified.
5. **Unchanged provider failures:** Repair or source-fallback the three malformed/missing Upstox payload concepts only when a changed valid source response or authoritative filing is available.

Once one candidate has a current session candle and a complete comparable mandatory financial record set, the implemented pipeline will generate its research-only technical/fundamental outcome without a human approval gate. Production qualification remains disabled; the result must not be represented as independently verified or as a trading recommendation.

## Reproduction commands

From the repository root, use separate PowerShell windows:

~~~powershell
docker compose up -d postgres
.\run_backend.ps1
~~~

~~~powershell
Set-Location frontend
npm.cmd run dev -- --configLoader runner --port 5173 --strictPort
~~~

~~~powershell
.\.venv\Scripts\python.exe -m app.worker --loop
~~~

Check `/api/v1/health` before starting the worker; start only one worker when no live worker heartbeat is present. The PostgreSQL-enabled regression command is documented in `README.md`. To deliberately rerun the stored-data full-universe screen, POST once to `http://127.0.0.1:8002/api/v1/universe/autonomous-screening/run`; this is bounded and idempotent for unchanged input identity, but should not be used as a substitute for incremental price refresh.
