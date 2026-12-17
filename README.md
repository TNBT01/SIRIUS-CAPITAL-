# SIRIUS CAPITAL: local equity research pipeline and daily pattern research

**Operational status, 2026-12-01.** Original laptop recovery is in progress. The dated NSE archive is reachable. See the [current recovery evidence](docs/FINAL_SIRIUS_CAPITAL_COMPLETION_REPORT.md).

Phase 0 remains **NOT PASSED** for independent adjusted-price and corporate-action verification. The 2026-11-28 autonomous research amendment enables stored-data VCP/Pole & Flag screening and automatic fundamental collection/normalization/evaluation; it does not claim independent verification or enable trading. Human detection decisions are optional audit records. The React application includes Dashboard, Screener, Detection Review, Fundamental Evaluation, Company Research, Data Centre and Settings. See [development status](docs/DEVELOPMENT_STATUS.md), the [autonomous research policy](docs/research/approved/AUTONOMOUS_RESEARCH_POLICY_V1.md), and the [implementation matrix](docs/IMPLEMENTATION_MATRIX.md) for the live evidence and remaining blockers.

Phase 1 uses `source_documents` and `financial_facts`; Phase 2 includes persistent source-rate locks, ISIN-based instrument refresh, daily-candle and corporate-action collection, and raw Upstox financial and ownership acquisition. The website reads stored evidence through local APIs, keeps unverified data visibly blocked from qualified calculations, and includes no order execution or brokerage trading function.

## Local setup

Requirements: Python 3.11+, Docker Desktop, and Node.js 20.19+ or 22.12+ for Vite ([official Vite prerequisites](https://vite.dev/guide/)).

~~~powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[test]"
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
~~~

Set UPSTOX_ACCESS_TOKEN in .env. Keep the token local; the API reports only whether it is configured. `.env` is ignored by Git. Never put the token in a command or chat.

Start PostgreSQL:

~~~powershell
docker compose up -d postgres
~~~

Start FastAPI on port 8002 in a separate PowerShell window:

~~~powershell
.\run_backend.ps1
~~~

FastAPI binds to 127.0.0.1:8002. On startup it creates the current structured-data schema, applies additive worker-lease migrations, and idempotently seeds the versioned NSE capital-market calendar for 2026. This does not download exchange data or start a worker.

## Run Phase 0

In another PowerShell window:

~~~powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8002/api/v1/stage0/run
~~~

The request always uses from_date=2023-07-21 and calculates requested_to_date as the last weekday strictly before the current date in Asia/Kolkata. It does not accept a wider date range.

The response includes the latest returned candle date, validation checks, readiness rows, source-object hashes, and job_id. The machine-readable report is also written to data/reports/phase0_validation_<job-id>.json.

Inspect the result:

~~~powershell
Invoke-RestMethod http://127.0.0.1:8002/api/v1/jobs/<job-id>
Invoke-RestMethod http://127.0.0.1:8002/api/v1/reports/<job-id>
Invoke-RestMethod http://127.0.0.1:8002/api/v1/companies/INE002A01018/readiness
~~~

The run is idempotent for a company, source, operation, and date window. A successful or reviewed result for the same window is returned without another source fetch.

## Tests

~~~powershell
try {
    $env:SIRIUS_TEST_POSTGRES_URL = (& .\.venv\Scripts\python.exe -c "from app.db import engine; print(engine.url.render_as_string(hide_password=False))").Trim()
    if ($LASTEXITCODE -ne 0 -or -not $env:SIRIUS_TEST_POSTGRES_URL) { throw 'Could not obtain the configured SQLAlchemy database URL.' }
    $testTemp = "data/tmp/pytest-$([guid]::NewGuid().ToString('N'))"
    $env:PYTEST_ADDOPTS = "-p no:cacheprovider --basetemp=$testTemp -rs"
    .\.venv\Scripts\python.exe -m pytest -q
    if ($LASTEXITCODE -ne 0) { throw "pytest failed with exit code $LASTEXITCODE" }
} finally {
    Remove-Item Env:SIRIUS_TEST_POSTGRES_URL -ErrorAction SilentlyContinue
    Remove-Item Env:PYTEST_ADDOPTS -ErrorAction SilentlyContinue
}
~~~

The suite includes fixture/mock tests and PostgreSQL integration checks that create and remove isolated temporary schemas. The local PostgreSQL service must be reachable. Mock tests do not count as live Upstox validation. The database URL is assigned to the pytest child-process environment without printing it.

The latest PostgreSQL-enabled regression passed **210 tests**, with **0 skipped, 0 failed** and **2 existing FastAPI lifecycle deprecation warnings**. PostgreSQL integration used isolated schemas. The frontend TypeScript check and Vite production build passed. Autonomous research screening and stored-data fundamental evaluation ran for the 683-company universe; eligible technical detections now queue candidate-scoped collection through the existing cadence and idempotency checks, and the worker reevaluates candidates after successful/partial financial collection. A fresh next-session watchlist remains unavailable because the latest candle is 2026-11-26 and mandatory financial periods/ratios are incomplete; the last authenticated Upstox request returned HTTP 401. Automated multi-source financial fallback is not yet implemented. Research qualification is enabled under the user-directed policy; production qualification and trading remain disabled. See [the complete MVP report](docs/COMPLETE_MVP_IMPLEMENTATION_REPORT.md).

## Local research website

The React, TypeScript and Vite site reads stored data from the localhost API; it does not call market-data providers. Navigation includes Dashboard, Screener, Detection Review, Fundamental Evaluation, Company Research, Data Centre and Settings. Its candlestick chart uses Lightweight Charts 5.3.0, keeps the required TradingView attribution visible, and is licensed under Apache-2.0 ([license](https://github.com/tradingview/lightweight-charts/blob/master/LICENSE)). Start Vite in a separate PowerShell window:

~~~powershell
Set-Location frontend
npm.cmd run dev -- --configLoader runner --port 5173 --strictPort
~~~

Start one collection worker in a separate PowerShell window:

~~~powershell
.\.venv\Scripts\python.exe -m app.worker --loop
~~~

The worker writes heartbeats and processes the existing daily run and queued collection jobs. Check /api/v1/health before starting it; do not start another loop while one active worker heartbeat is present.

Open `http://127.0.0.1:5173`. The Data Centre summarizes service and database health, collection jobs, readiness, corporate-action review and imported report history. Company Research is organized into Overview, Technical Setup, Financials, Ownership, Documents & Calls, and Announcements. The Dashboard and Screener show persisted detector results, source-linked charts and freshness. Current autonomous detections enter available-data fundamental evaluation automatically. Missing mandatory financial evidence produces a review-required result; optional human decisions do not gate that workflow. Research qualification is enabled under the versioned local policy, while production qualification and order execution remain disabled. Run `npm.cmd install` only if the existing `frontend/node_modules` dependencies are missing.

Read-only company endpoints include `/api/v1/companies/{isin}`, `/market-data/candle-series`, `/market-data/candles`, `/financial-records`, `/shareholdings`, `/corporate-actions`, and `/nse-report-rows?family=...` (family: `daily_price`, `corporate_action`, or `market_cap`), plus the existing readiness, documents, collection-job and detection routes. Candle requests use an explicit opaque `series_id`; the API never merges providers or adjustment versions. NSE `bc` rows remain schedule evidence and do not verify an event. Financial values include basis, periods, validation state and source-evidence references.

## Phase 1 filing collection

The first source slice accepts metadata selected from the [NSE Integrated Filing page](https://www.nseindia.com/companies-listing/corporate-integrated-filing), downloads a direct official NSE static iXBRL archive URL, stores original bytes immutably, extracts inline XBRL facts and preserves raw labels, QNames, contexts, units, dimensions, period, basis, filing date, and revision identity. The existing collection job and fetch-event tables track idempotency and failures. Revisions remain distinct; 403 challenges pause the job and 429 responses honor `Retry-After` before another attempt.

The request body has `company_isin`, `company_name`, `source_url`, `reporting_period_label`, `period_start` (nullable), `period_end`, `filing_date`, `audited_status`, `accounting_basis`, and `revision_identity` (defaults to `original`). The adapter validates the NSE archive URL and metadata before fetching; it rejects other hosts/paths. The HTTP endpoint is localhost-only and is not a bulk filing crawler.

Run the Phase 1 fixture and API tests:

~~~powershell
.\.venv\Scripts\python.exe -m pytest -q tests\test_nse_filings.py tests\test_filing_api.py tests\test_scheduler.py
~~~

`enqueue_nse_filing` is the API submission service; the worker uses the existing `collect_nse_filing` pipeline after claiming the job. The documented source view exposes filing metadata and iXBRL results. See the [official NSE circular](https://nsearchives.nseindia.com/web/sites/default/files/inline-files/NSE_Circular_02042025_0.pdf) and [Reliance iXBRL example](https://nsearchives.nseindia.com/corporate/ixbrl/INTEGRATED_FILING_INDAS_175606_17072026194906_iXBRL_WEB.html). These links document the source format; the example was not fetched by this local run.

The listing page is dynamically rendered and the architecture does not define a public listing API. The current adapter therefore takes a selected NSE listing record as input and does not invent or scrape an undocumented endpoint. A local `POST /api/v1/filings/nse/collect` validates that metadata and adds one idempotent job to PostgreSQL; it makes no source request. Poll `GET /api/v1/jobs/{job_id}` for job status and chronological fetch-attempt summaries (status, duration, hashes, and error class; no request URLs or raw headers). Run `.\.venv\Scripts\python.exe -m app.worker` to claim and process at most one queued filing, instrument-refresh, income-statement, cash-flow, balance-sheet, daily-candle, share-holdings, or corporate-action job, then exit; claims have a five-minute owner-bound lease, and a later worker invocation recovers expired claims within the existing three-attempt cap. Windows Task Scheduler can invoke this command at the desired cadence. Inspect stored filings with `GET /api/v1/companies/{isin}/documents` and parsed provenance-bearing facts with `GET /api/v1/documents/{document_id}/facts`. The fixture is synthetic and test-only. **No live NSE download or filing validation has passed.** Local outbound access previously failed with `WinError 10013`; the adapter remains provisional pending an end-to-end real filing run. Source budgets/circuit breaking and financial cross-statement reconciliation also remain before Phase 1 acceptance.

## Source health controls

The shared PostgreSQL source lock enforces an internal circuit breaker: five consecutive transient failures in five minutes open the source for five minutes; one half-open probe is allowed, and a failed probe reopens the circuit. HTTP 429 `Retry-After` values take precedence when longer. The defaults can be configured with `CIRCUIT_BREAKER_FAILURE_THRESHOLD`, `CIRCUIT_BREAKER_WINDOW_SECONDS`, `CIRCUIT_BREAKER_COOLDOWN_SECONDS`, and `CIRCUIT_BREAKER_PROBE_SECONDS`. These are project safety settings, not provider rate limits. `GET /api/v1/providers/capabilities` shows registered capabilities, credential presence, the configured `MARKET_DATA_PROVIDER_ORDER`, and eligible fallback candidates; it does not perform a network health check.

Upstox requests retain the existing internal 1/30/90-per-second/minute/30-minute pilot budget. The [current Upstox rate-limit documentation](https://upstox.com/developer/api-documentation/rate-limiting/) lists higher per-user standard read limits; the project intentionally keeps its lower budget. NSE filings have no configured request-rate budget and remain manually submitted. A persisted source lease permits one active download across workers and expires after 120 seconds if a worker stops. Do not enable unattended NSE collection until a supported intended-use permission path and source budget are documented.

## Phase 2 ISIN instrument refresh

`POST /api/v1/companies/{isin}/instruments/refresh` accepts an optional JSON body such as `{"exchanges":["NSE","BSE"]}`. The company must already exist in `companies`. The request queues an idempotent Upstox job for that company, exchange set, and Asia/Kolkata date; it makes no source request. The worker fetches the documented public NSE/BSE instrument masters, stores their hashes, and persists mapping results under the job's active lease. Poll `GET /api/v1/jobs/{job_id}`: status is `completed` for all requested mappings or `completed_with_issues` with an explicit `unmapped_exchanges` list. Every exchange result retains its source URL, collection time, and immutable master hash; a mapped exchange also includes its instrument key and symbol. The worker requeues failed instrument-master jobs only for matching persisted transient errors, honors numeric and HTTP-date `Retry-After`, and stops at three attempts; validation failures do not retry. **This fixture-tested path has not been run against live Upstox or PostgreSQL in the current batch.**

## Phase 2 daily candles

`POST /api/v1/companies/{isin}/market-data/daily-candles/collect` accepts `{"exchange":"NSE","from_date":"YYYY-MM-DD","to_date":"YYYY-MM-DD"}` or the corresponding BSE mapping. A company must have exactly one active mapping for that exchange. The worker records Upstox V3 daily candles for the inclusive date range, along with the exact instrument-master snapshot, raw response hash, source URL, symbol and collection time. The request is limited to Upstox's documented daily history beginning in January 2000 and one decade per request. The path stores raw candles only: provider price-basis metadata remains unverified, no adjusted series is generated, and no readiness is promoted. The 2026 NSE snapshot supports exact session checks; other years and exchange segments need their own calendar snapshots. See the [official Upstox V3 historical-candle contract](https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/).

## Phase 2 quarterly income statement

`POST /api/v1/companies/{isin}/financials/income-statement/collect` accepts `{"accounting_basis":"consolidated"}` or `standalone` (default `consolidated`). The company must already exist. The request queues one idempotent job per ISIN, basis, and Asia/Kolkata date; the worker requests quarterly data with `fs=true` and stores the original response as an immutable SHA-256 object. Poll `GET /api/v1/jobs/{job_id}` for the source URL, collection time, response hash, basis, units, and period labels. Upstox documents that the detailed `full_statement` section is annual even for a quarterly request, so the job records its annual period basis separately. The response checker validates request metadata, structure, and completeness only; data readiness remains `needs_review`, and this path does not create normalized financial facts or ratios. Transient failures use the persisted Upstox fetch event, `Retry-After`, and the three-attempt cap. PostgreSQL enqueue idempotency is covered; source acquisition is fixture-tested and has not been run against live Upstox. See the [official Upstox income-statement contract](https://upstox.com/developer/api-documentation/get-income-statement/).

## Phase 2 annual income statement

`POST /api/v1/companies/{isin}/financials/income-statement/annual/collect` accepts the same `accounting_basis` body as the quarterly route and requests `time_period=yearly` with `fs=true`. Annual and quarterly collections have separate idempotency keys and period labels. Raw response bytes and provenance remain immutable; no ratios or readiness promotion are produced. The worker validates that the provider period matches the requested period.

## Phase 2 company profile

`POST /api/v1/companies/{isin}/company-profile/collect` queues the documented Upstox ISIN profile request and retains its response hash, description, sector, sector market capitalization, source URL and collection time. The documented profile supplies **sector** market capitalization only; the result explicitly marks company market capitalization unavailable. It is not a substitute for the Phase 4 ?5,000 crore company-capitalization filter, and the profile remains `needs_review` pending source validation.

## Phase 2 cash-flow statement

`POST /api/v1/companies/{isin}/financials/cash-flow/collect` accepts the same accounting-basis body and defaults to `consolidated`. The documented request has no `time_period` query parameter; the worker sends `type` and `fs=true` and records the `time_period` returned by Upstox without assuming it. The detailed `full_statement` is recorded separately as annual. Raw evidence, period labels, source, collection time, units, and basis are retained under the existing job; data readiness stays `needs_review`, and no cash-flow ratios are calculated. The API and worker are fixture-tested but have not been run against live Upstox. See the [official Upstox cash-flow contract](https://upstox.com/developer/api-documentation/get-cash-flow/).

## Phase 2 balance sheet

`POST /api/v1/companies/{isin}/financials/balance-sheet/collect` accepts the same accounting-basis body and defaults to `consolidated`. The documented request has no `time_period` query parameter; the worker sends `type` and `fs=true` and records the provider-returned yearly or quarterly period labels. Detailed `full_statement` history is separately marked annual. The original response retains assets and liabilities values in immutable storage; the job summary records period labels and provenance without calculating ratios. Data readiness remains `needs_review`. This API and worker path has fixture and PostgreSQL queue coverage but no live Upstox run. See the [official Upstox balance-sheet contract](https://upstox.com/developer/api-documentation/get-balance-sheet/).

## Phase 2 shareholdings

`POST /api/v1/companies/{isin}/financials/share-holdings/collect` queues an idempotent Upstox request for the existing company. The documented endpoint has no query parameters or accounting basis; the response's category percentages and quarter labels are preserved in the immutable raw response and status summary. Validation checks category shape, completeness, and percentage bounds only. Data readiness stays `needs_review`; the path produces no ownership conclusions or financial facts. API/worker, retry, and PostgreSQL idempotency fixtures pass, but no live Upstox response was collected. See the [official Upstox share-holdings contract](https://upstox.com/developer/api-documentation/get-share-holdings/).

## Phase 2 corporate actions

`POST /api/v1/companies/{isin}/market-data/corporate-actions/collect` requires an existing company with at least one active Upstox NSE/BSE mapping. It queues one idempotent job for the ISIN, current mapping set, and Asia/Kolkata date; the request itself makes no provider call. The worker stores the raw Upstox response immutably and returns event provenance and chronological fetch-attempt summaries through `GET /api/v1/jobs/{job_id}`. Identical events from different companies stay separate, while retries and repeat submissions reuse existing job/event identities. New bonus, split, rights, and demerger events remain `needs_review`; cash dividends are non-adjusting. Collection leaves readiness at `needs_review` and creates no adjusted candles. The path is fixture-tested, including PostgreSQL enqueue idempotency, but has not been run against live Upstox or independently verified corporate-action evidence.

## Phase 3 readiness API

`POST /api/v1/companies/{isin}/readiness/recalculate` recalculates independent market, corporate-action, quarterly/annual statement, ownership, profile, and document readiness families. Optional policy inputs include `exchange`, `timeframe` (`1D` or daily-derived `1W`), `lookback_bars` (1 to 300), `max_age_days`, and expected period labels keyed by dataset family. The default `readiness_v2` policy and its SHA-256 are recorded with each result. NSE capital-market sessions in 2026 use the versioned calendar seeded at startup; missing years or exchange segments remain explicitly unverified until a calendar snapshot is imported. The readiness API checks exact session dates and latest completed session. The current Upstox candle records do not expose validated price-basis metadata, so raw-series readiness remains review-only even when session coverage matches. Adjusted readiness and technical eligibility also require the corporate-actions family to be independently ready; provider snapshots alone do not establish complete event coverage. `GET /api/v1/companies/{isin}/readiness`, `/readiness/summary`, and `/readiness/{dataset_family}` expose persisted family states and blocking reasons.

A passing software check does not make provider data ready. Until an exchange session calendar, latest completed session, and appropriate provider adjustment basis are evidenced, market readiness remains blocked. Multiple provider series are surfaced as ambiguous rather than merged. Technical eligibility depends only on the adjusted market-data family; incomplete fundamentals do not block technical review.

## Phase 4 universe and bounded candle batches

`POST /api/v1/universe/seed` accepts a bounded list of ISIN/company-name records, a public HTTPS source URL, and exchange targets. It stores the submitted seed snapshot immutably, creates only missing ISIN company rows, preserves existing names, and queues the existing instrument-refresh jobs. The source URL is caller-provided metadata, not independently verified listing evidence; the worker refreshes mappings from its configured provider.

`GET /api/v1/universe/candidates?exchange=NSE&limit=20&offset=0` reports ISIN-keyed companies, active listings, separate provider candle coverage/freshness, market-cap evidence, explicit rejection reasons, and current disk capacity. The inclusive minimum is INR 5,000 crore. The newest imported NSE PR market-cap report is preferred; only a uniquely mapped, listed NSE EQ row with a last trade date equal to the report date is used, and its value remains in INR with report/last-trade dates and archive hash exposed. Values older than the configurable `NSE_MARKET_CAP_MAX_AGE_DAYS` window (default seven calendar days) are marked stale and cannot qualify. Multiple qualifying listings mapped to one ISIN are marked ambiguous and are not summed or selected. If no NSE capitalization report exists, the existing validated company-profile value can be used; sector capitalization never substitutes for company capitalization.

`POST /api/v1/universe/daily-candles/collect` accepts up to the configured batch size (default 20), an exchange, a completion date, and an optional start date. With no explicit start date, it uses the exchange calendar and configured 130-session initial lookback, then queues only missing contiguous sessions in that window. Ambiguous provider series, unknown or below-floor capitalization, and missing/ambiguous listings are reported and not queued. Per-company job IDs and resolved date windows support safe resubmission; the existing worker applies provider rate control, leases, retry limits, and raw-row idempotency. No broad batch has been collected against a live source.

### Manual NSE PR report import

Only import an archive downloaded through an authorized source path. `PRddMMyy.zip` is date-checked against its dated members. The importer validates ZIP paths, size and CRC, inventories every member with a hash, validates and transactionally stores market-cap (`mcap`), daily-price (`pd`) and corporate-action schedule (`bc`) rows, and keeps the original ZIP in immutable object storage. Reimporting the same archive hash is idempotent; a different archive for the same report date is retained as a separate revision. Other members are inventoried but not parsed. NSE auto-download is disabled.

Upload one report through the localhost API:

~~~powershell
$archive = 'data/imports/nse/2026-11-23/PR231126.zip'
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8002/api/v1/nse/reports/import?filename=PR231126.zip' -ContentType 'application/zip' -InFile $archive
~~~

Or discover and import ZIP files already in `data/imports/nse/` and date-specific subfolders:

~~~powershell
.\.venv\Scripts\python.exe -m app.services.nse_reports import-folder
~~~

The directory command uses the same validation and persistence path. It reports partial/unsupported records and reuses existing archive revisions. Imported corporate-action schedule rows are evidence only; they do not verify an event, adjust candles or promote readiness.

### Daily local collection

`run_backend.ps1` starts only the localhost API. The persistent worker command is documented above. Do not start a second worker when health reports one active heartbeat. The loop checks the configured end-of-day preference (default `19:00` Asia/Kolkata), advances one session run at a time, and honors existing leases and retry limits.

An authorized `PRddMMyy.zip` must be present under `data/imports/nse/` (including dated subfolders). The scheduler uses the local-folder importer and requires the same-session NSE market-cap report before applying eligibility. Automated NSE downloading remains disabled. A missing archive is checked up to three times, 15 minutes apart, then recorded as `completed_with_issues`; importing the report later makes that session eligible for catch-up. `POST /api/v1/pipeline/daily/run-now` queues or resumes the latest session; `GET /api/v1/pipeline/daily/runs` lists checkpoints, job IDs, readiness, storage capacity and missing-data reasons. `GET /api/v1/companies/{isin}/collection-jobs?limit=100&offset=0` provides paginated stored job status and evidence references. Run-now queues work; the worker performs it.

With the API and worker running, execute `.\scripts\verify_five_company_pilot.ps1`. If an authorized report is not yet imported, supply its local ZIP path with `-NseReportPath 'data/imports/nse/YYYY-MM-DD/PRddMMyy.zip'`. The script makes one local run-now request, polls the persisted run within a bounded wait, verifies returned job IDs/statuses, captures the five companies' job/readiness summaries and immutable evidence references, and writes a unique JSON report under `data/reports/`. It does not contact providers directly or print credentials. A readiness warning can remain after successful collection because the Upstox raw price-adjustment basis is still unverified.

### Daily technical research results

Read stored daily VCP and Bull Flag research results with `GET /api/v1/companies/{isin}/technical-detections?pattern=VCP&limit=50&offset=0`. Results include the approved rulebook and input hashes, evidence, data-block reasons, and explicit `production_qualification_enabled=false`. The endpoint never runs a provider request or detector on demand. Only the daily worker evaluates a company after its adjusted market-data readiness passes; detections remain experimental research, not qualified signals.

## Authenticated Upstox validation

The preserved Reliance run returned no 2024-10-28 bonus event. Provider-only and legacy Upstox material events are now effectively `needs_review`; their recorded database state remains available separately for audit. A Phase 0 POST may fetch new provider data and cannot establish independent corporate-action verification by itself. Do not repeat collection just to refresh the existing pilot evidence.

For read-only inspection with the local API already running, use:

~~~powershell
$base = 'http://127.0.0.1:8002/api/v1/companies/INE002A01018'
$actions = Invoke-RestMethod -Method Get -Uri "$base/corporate-actions"
$actions.items | Select-Object event_type, ex_date, verification_state, recorded_verification_state, evidence_sha256
$readiness = Invoke-RestMethod -Method Get -Uri "$base/readiness"
$readiness | ConvertTo-Json -Depth 10
~~~

These GET requests read persisted evidence only. They do not test Upstox authentication, request new data, or satisfy live pilot acceptance. Continue only when the required independent action evidence is retained and reviewed.

## Official Upstox references

- [Instrument master](https://upstox.com/developer/api-documentation/instruments/)
- [Historical Candle V3](https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/)
- [Corporate Actions](https://upstox.com/developer/api-documentation/get-corporate-actions/)
- [Rate limits](https://upstox.com/developer/api-documentation/rate-limiting/)

Read docs/PHASE0_RUN_REPORT.md for implementation evidence and the current live-validation status.
