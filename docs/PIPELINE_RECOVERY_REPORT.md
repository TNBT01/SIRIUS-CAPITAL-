# Pipeline Recovery and Integration Checkpoint

**Observed:** 2026-11-28  
**Scope:** Existing local services, PostgreSQL records, stored candles, approved rulebooks, and the API/UI integration. No new module or feature was added.

## Result

- PostgreSQL and FastAPI on port 8002 are connected. Vite on port 5173 serves the site and proxies API calls.
- Exactly one live collection-worker heartbeat is healthy. The existing entry point is `python -m app.worker --loop`.
- The existing 2026-11-27 daily run was resumed and safely reached `completed_with_issues` after three bounded local report checks. It stopped on `authorized_nse_report_missing`. It has no lease and created no collection jobs. Automatic NSE downloading remains disabled.
- Database/API counts agree: 683 eligible and mapped companies; 161,705 raw daily candles. Raw history exists for 683/683; verified adjusted coverage and independently verified corporate-action coverage are both 0/683.
- One read-only preview screened all 683 companies with both approved detectors. It found 16 provisional variants across 12 unique companies. Verified patterns, pending technical approvals, fundamental evaluations, and qualified companies are all zero.
- Existing records and Docker volumes were preserved. No historical collection or duplicate run was started.

## Runtime and run state

The OS process list also showed Python PID 12048, started before the recovered worker. Its command line/owner could not be read in this restricted session. It had no matching worker heartbeat or job lease and was left untouched. Thus one healthy registered collection worker is demonstrated; PID 12048 remains an unclassified local process.

At the latest health check, FastAPI and PostgreSQL reported connected. The worker reported idle with a fresh heartbeat, ID `DESKTOP-B64UN9L:4704`, and active count 1. Four older heartbeat rows were stale. Direct database inspection found no queued, running, waiting-retry, or expired-lease collection jobs.

Start one worker only if health shows no healthy worker:

~~~powershell
.\.venv\Scripts\python.exe -m app.worker --loop
~~~

Health is at `http://127.0.0.1:8002/api/v1/health`. The health endpoint reports Upstox authentication as `not_checked` because it does not issue a provider request. A read-only `GET /v2/user/profile` probe was attempted, but local outbound access failed before an HTTP response with Windows `PermissionError`. This proves neither successful authentication nor an invalid token; no 401/403 was received. See the [official profile contract](https://upstox.com/developer/api-documentation/get-profile/).

The existing run ID is `2b99061e-c797-4488-8eec-d99030a3c5e3`, session date 2026-11-27, manual trigger. Calendar verification passed. Three local-folder checks found only the imported Nov 23 report. Final status is `completed_with_issues`, error `authorized_nse_report_missing`, detail “No local NSE PR archive exists after bounded checks,” attempts 3/3, with no lease or next retry. The Nov 26 and Nov 25 runs also have terminal missing-report outcomes. The Nov 23 run has import issues.

The smallest action to reopen the Nov 27 session is importing an authorized report archive conventionally named `PR271126.zip`, then using the existing run-now endpoint. Do not create a second run. No matching report was available locally at this checkpoint.

## Coverage and reconciliation

The latest NSE market-cap report is dated 2026-11-23. It has 2,203 listed EQ securities with market-cap rows. The eligible API reports 683 eligible companies, all 683 registered/mapped, and 683 unique ISINs (no duplicate eligible-company entries).

| Measure | Result |
|---|---:|
| Eligible companies / mapped companies | 683 / 683 |
| Eligible companies with raw 1D candles | 683 / 683 |
| Eligible Upstox raw candles | 161,705 |
| Raw candles/company | min 16; median 247; max 247 |
| Latest completed NSE session | 2026-11-27 |
| Companies with a candle on 2026-11-27 | 0 / 683 |
| Company latest-candle date | Nov 26: 679; Nov 25: 4 |
| Verified adjusted rows / companies in eligible universe | 0 / 0 |
| Eligible corporate-action rows | 7 Upstox cash dividends |
| Those rows with independent evidence hash / review | 0 / 0 |
| Independently verified action coverage | 0 / 683 ready |

The eligible-universe API marks all 683 as `screening_readiness=not_started` and `technical_screening_ready=false`. This is readiness, not detector execution. The verified screener separately reports 683/683 data-blocked because adjusted analytical prices and independent action coverage are not ready; all eligible series also miss the latest completed session.

The Data Centre readiness summary is global, not eligible-universe coverage: raw candles 688 `partial` + 1 `needs_review`; adjusted candles 688 `not_started` + 1 `needs_review`; corporate actions 678 `not_started` + 11 `needs_review`. Its global action-state API reports 17 `not_applicable` events. These global rows are not 683-company verified-coverage counts. NSE `bc` rows are schedule evidence, not independently verified action coverage.

### Collection-job counts

| Status | Count |
|---|---:|
| Queued / running / waiting retry | 0 / 0 / 0 |
| Completed | 826 |
| Completed with issues | 6 |
| Failed | 4 |
| Expired running leases | 0 |

The four stale heartbeat rows are historical liveness records, not stale job leases.

### Technical detection and approval counts

The persisted detection API returns 30 rows, all `DATA_BLOCKED`. These are detector attempts without eligible geometry.

| Pattern | Date | Status | Variants | Unique companies |
|---|---|---|---:|---:|
| VCP | 2026-11-26 | `DATA_BLOCKED` | 10 | 5 |
| BULL_FLAG | 2026-11-26 | `DATA_BLOCKED` | 5 | 5 |
| VCP | 2026-11-23 | `DATA_BLOCKED` | 10 | 5 |
| BULL_FLAG | 2026-11-23 | `DATA_BLOCKED` | 5 | 5 |
| **Total** | Two dates | `DATA_BLOCKED` | **30** | **10 across dates** |

Dashboard values agree: 2,201 registered, 683 eligible, 0 data-ready, stored detector results for 10 companies, 0 VCP/Bull Flag discoveries, 0 pending approvals, 0 fundamental-qualified, and 9,635 readiness-warning rows. The approval queue is 0 companies / 0 items; its latest response excludes 15 blocked variants. The fundamental queue is empty. Potential Trade Candidates is empty and blocked by `research_policy_not_production_approved` and `production_qualification_disabled`.

### Fundamental counts

The latest candidate batch covered 12 provisional companies with 72 Upstox requests: 69 completed and 3 failed local validation after HTTP 200. Operations: profile 11/12, quarterly income 11/12, annual income 11/12, balance sheet 12/12, cash flow 12/12, shareholdings 12/12. Failures: SUNDARMFIN quarterly and annual income were nonnumeric; HORIZONIND profile lacked description/sector.

Candidate records: 627 normalized provider statement rows, all `needs_review`; 0 candidate source documents, 0 canonical candidate filing facts, 0 candidate reconciliations, 0 persisted evaluations, 0 technical approvals, and 0 qualified companies. Database-wide context differs: 1,695 normalized records (64 `normalized`, 1,631 `needs_review`), one parsed source document and 208 filing facts from existing non-candidate data, 14 semantic-unresolved reconciliations, and no fundamental evaluations or approval decisions.

No approved production fundamental rulebook exists. D4 coverage and D5 thresholds remain user decisions in `docs/USER_DECISIONS.md`. `fundamental_v1_research_2026_11` keeps qualification disabled. Provider concepts such as revenue, operating profit, and net profit are not treated as verified filing facts.

## Verified-screening blockers

The Upstox adapter stores V3 candle responses as raw provider history without a verified price-basis declaration. The [V3 historical-candle documentation](https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/) specifies OHLC/volume/open-interest fields and retrieval limits, but does not state whether historical OHLC is split/bonus-adjusted. The missing statement is not evidence that prices are raw or adjusted.

The [Upstox corporate-actions contract](https://upstox.com/developer/api-documentation/get-corporate-actions/) describes event fields but gives no historical completeness guarantee. The seven eligible-company rows are cash dividends, none independently evidenced. Stored provider snapshots cannot establish full event coverage.

The existing readiness/adjustment policy correctly blocks promotion:

- Raw-series readiness stays review-only while provider basis is unavailable.
- Adjusted-series readiness needs verified adjustment rows, the configured lookback, session freshness, and corporate-action readiness.
- Only verified bonus/split actions are transformed. Unresolved rights, demergers, and other material events prevent promotion. The code does not infer whether the provider already adjusted history.
- No adjusted values were fabricated or written.
- No company has a Nov 27 candle. An earlier single-company CUPID probe returned HTTP 200 with zero candles; no blanket retry was made.

The next legitimate data task for one company is authoritative price-basis documentation plus independent official split/bonus evidence over that company's stored lookback. Obtain the missing completed-session candle only when an authorized source makes it available. Then verify one input series, build/review its adjusted series using the existing policy, and recalculate readiness. Do not relabel raw prices.

## Controlled technical preview

One read-only research-preview pass used the existing raw 1D rows and frozen `1.0-research` rulebooks. It did not persist detections, enqueue jobs, or mark any series verified.

| Preview result | Unique companies | Variants |
|---|---:|---:|
| Verified VCP | 0 | 0 |
| Provisional VCP | 6 | 10 |
| Verified Pole & Flag | 0 | 0 |
| Provisional Pole & Flag | 6 | 6 |
| No valid pattern in either detector | 671 | — |
| Data-blocked in preview | 0 | — |
| Any provisional pattern | 12 | 16 |

The verified path remains separate: 683 data-blocked. “No valid pattern” means no active provisional geometry under the preview rules; it does not mean verified readiness. Persisted `DATA_BLOCKED` rows are attempts, not patterns.

### Hash-matched sample evidence

Both samples were recomputed directly from stored rows and match their exact 247-bar chart inputs, dated 2025-11-27 through 2026-11-26. Both remain `research_preview_only` / `unverified_provider_history`.

**CUPID LIMITED (INE509F01029), VCP horizontal resistance**

- Rulebook 1.0-research; input SHA-256 `48e3e6af066c34d03ae53a98e4a612a0c946cac87e10dc01a666a39f2c066741`; chart input match: true.
- As of Nov 26: `BREAKOUT_PRICE_CONFIRMED`. Geometry frozen Nov 25; pivot known Nov 25 local.
- Prior advance indices 159–198, 40 bars inclusive, Jul 22–Sep 16: 40.8174% vs 25% minimum. Frozen base 48 bars, within 15–75.
- Initial contraction: index 198 high 287.00 on Sep 16 to index 202 low 246.00 on Sep 22; 14.2857%, within 12–35%. Recovery high 368.95 on Oct 12; recovery fraction 2.9988 vs 0.60 minimum.
- Final five-bar shelf: touches at index 241 / Nov 18 / 369.60 and index 243 / Nov 20 / 369.30; intervening low index 242 / Nov 19 / 356.60. Depth 3.6477% vs 5% maximum; final/initial ratio 0.2553 vs 1/3 maximum. Pivot 369.60 (median touch 369.30); support 356.60.
- Dry-up: 6,904,597 median shelf volume / 20,377,656 median prior-advance volume = 0.338832; passes 0.80 maximum.
- Nov 26 close 371.10 is above frozen pivot 369.60, so price confirmation passes. Breakout volume 7,748,085 / 7,948,622 previous-20-bar median = 0.974771; fails 1.50 minimum. Not volume-confirmed.
- Unverified price basis and action coverage still block verified classification.

**SUNDARAM FINANCE LTD (INE660A01013), Pole & Flag mild descending channel**

- Rulebook 1.0-research; input SHA-256 `7e00533b7d482a5b60f0e3fbcb8a64cef27ac2c413b6a50dd93a9b0d3a36abb`; chart input match: true.
- As of Nov 26: `FORMING`; geometry as of Nov 26; pivot known Nov 16 local.
- Pole: index 224 / Oct 26 low 3,816.00 to index 237 / Nov 12 high 4,430.00; 13 bars, +16.0901% vs 15% minimum. Close-path efficiency 0.759906 vs 0.60 minimum.
- Flag: indices 238–246, Nov 13–26, 9 bars within 3–15. Retracement 29.3160% vs 38.2% maximum; channel width 4.3649% vs 10% maximum.
- Normalized upper/lower slopes -0.00010075 and -0.00088439 per bar are within [-0.003,+0.001]; difference 0.00078363 vs 0.002 maximum. Total declines 0.0806% and 0.7075%, each below 4%. Width change 15.4736% vs 25% maximum. Eight upper/eight lower touch bars; disjoint pairs pass. Close containment 100% vs 90% minimum.
- Pivot 4,424.825; projected support 4,219.4533. Final close 4,287.20 is about 3.11% below pivot, outside the 3% near-pivot band.
- Dry-up 47,333 median flag volume / 59,010.5 median pole volume = 0.802111; fails 0.80 by 0.002111. No breakout confirmed.

Existing algorithm tests use synthetic positive VCP/flag cases and negatives including shallow contraction, missing recovery, wedge geometry, unready series, and invalid bars. No held-out real-market precision/recall result is claimed. Thresholds were not changed.

## Website consistency and changes

The live Dashboard summary through Vite reports 2,201 registered, 683 eligible, 0 data-ready, 10 companies with stored detector results, 0 VCP/Bull Flag discoveries, 0 pending approvals, 0 qualified, and 9,635 readiness warnings. These match the dashboard/screening APIs. Vite root and transformed `src/App.tsx` returned HTTP 200.

Loading/unavailable states now replace initial zero counts and false empty states on Dashboard, Screener, Data Centre, Fundamental Evaluation, stored detector diagnostics, and Company Research. Company Research clears the previous company's details while another company loads. Existing collection progress and actionable blockers remain visible. Advanced detector diagnostics remain collapsed and separate from normal research. No grouping change was made because eligible ISINs are unique.

## Verification and reproduction

Focused tests:

~~~powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests\test_technical_detections.py tests\test_vcp_screening.py
~~~

Result: **13 passed in 3.47s**.

The TypeScript check passed. Vite's default config-bundle loader hit a restricted-Windows esbuild access error while resolving `../../..` and `frontend/vite.config.ts`. The same production build passed with the installed runner loader; its temporary output was removed:

~~~powershell
Set-Location frontend
npm.cmd run build -- --configLoader runner --outDir .preflight-build-checkpoint
~~~

Result: **build passed**, 36 modules transformed; JS bundle 508.07 kB with the existing >500 kB Vite warning.

Read-only API commands:

~~~powershell
$base = 'http://127.0.0.1:8002/api/v1'
Invoke-RestMethod "$base/health"
Invoke-RestMethod "$base/operations/summary"
Invoke-RestMethod "$base/dashboard/summary"
Invoke-RestMethod "$base/universe/eligible?limit=100&offset=0"
Invoke-RestMethod "$base/technical-detections?limit=100&offset=0"
Invoke-RestMethod "$base/approval-queue"
Invoke-RestMethod "$base/fundamental-evaluation/queue"
Invoke-RestMethod "$base/fundamental-evaluation/potential-candidates"
Invoke-RestMethod "$base/pipeline/daily/runs?limit=10"
~~~

One preview reproduction, only when no collection job is running:

~~~powershell
$preview = Invoke-RestMethod "$base/universe/technical-screening?mode=research_preview&limit=100&offset=0&category=provisional_patterns"
$preview.summary | ConvertTo-Json -Depth 8
~~~

Hash-bound preview-chart reads can recheck the CUPID VCP and SUNDARMFIN BULL_FLAG input series. They make no provider request. Run only one full-universe preview at a time and do not overlap it with collection on the limited-memory laptop.

## Startup commands and changed files

Start the existing local services from the repository root, using separate PowerShell windows for the long-running processes:

~~~powershell
docker compose up -d postgres
~~~

~~~powershell
.\run_backend.ps1
~~~

~~~powershell
Set-Location frontend
npm.cmd run dev -- --host 127.0.0.1 --port 5173 --strictPort
~~~

~~~powershell
.\.venv\Scripts\python.exe -m app.worker --loop
~~~

run_backend.ps1 starts only FastAPI on 127.0.0.1:8002; it does not implicitly start a worker. Check /api/v1/health first and run exactly one worker loop only when no fresh healthy worker is present. README.md now documents these commands.

Checkpoint files changed: README.md, run_backend.ps1, scripts/verify_five_company_pilot.ps1, frontend/src/App.tsx, docs/PIPELINE_RECOVERY_REPORT.md, and docs/DEVELOPMENT_STATUS.md. The frontend changes are limited to loading/unavailable states and clearing stale company detail while a new company loads. The port changes align the documented/API startup port at 8002. No data schema, rulebook, detector threshold, record grouping, or production policy was changed.

## Exact next tasks

1. If available, import an authorized Nov 27 NSE PR archive named PR271126.zip using the existing local-folder importer. Then resume the existing 2026-11-27 session (ID 2b99061e-c797-4488-8eec-d99030a3c5e3) through its idempotent run-now route. No matching archive was available at this checkpoint, so do not invoke the route yet. After import, the existing API command is:

   ~~~powershell
   Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8002/api/v1/pipeline/daily/run-now'
   ~~~
2. For one technical candidate such as CUPID, obtain authoritative historical price-basis documentation, independent official action evidence, and the missing latest-session candle when available. Verify its evidence and adjusted series before recalculating readiness.
3. If a verified detection remains, submit it to human technical approval. For fundamental evaluation, obtain official candidate filings and reviewable mappings; D4/D5 still require explicit policy decisions. Production qualification stays disabled.

**No ML, extra detector feature, broad recollection, duplicate run, approval bypass, policy change, or record-grouping change was performed.**
