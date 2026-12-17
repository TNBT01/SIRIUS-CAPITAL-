# SIRIUS CAPITAL — Mega System Architecture V3.2 (searchable text reference)

> Faithful searchable text companion to the authoritative DOCX. The original DOCX is included alongside this file and remains the visual/layout source of truth. All 19 sections and tables are retained. Do not treat future-phase reference content as permission to implement those phases during Phase 0.


## SIRIUS CAPITAL

## MEGA SYSTEM ARCHITECTURE
Product • Data Platform • VCP + Pole & Flag Detection • Fundamental Intelligence • Company Research

End-to-end conceptual architecture. Detailed contracts and build boundaries are defined in the following sections.

Version 3.2  |  17 November 2026  |  Brand update + Phase 0 correction pack

The purpose of this document is to freeze the SIRIUS CAPITAL system blueprint before generating a strictly Phase 0 VS Code coding-agent prompt. Version 3.2 applies the cash-dividend adjustment policy, makes the Phase 0 market-cap invariant explicitly not_verifiable and non-blocking, repairs instrument-master and fundamentals route references, corrects the Code 3 decision, adds the Phase 0 readiness write, and defines the IST date-selection heuristic. The product scope remains VCP and Pole & Flag only.


## DOCUMENT CONTROL AND APPROVAL STATUS
This document consolidates the approved SIRIUS CAPITAL product flow, frozen Data Engine V3 decisions, the VCP Workshop foundation and the corrections recorded in Version 3.2. The active technical scope remains VCP and Pole & Flag (Bull Flag); IPO Base remains deferred. This is an architecture baseline, not a claim that live Upstox collection or filing ingestion has passed. Exact user-approved technical thresholds and fundamental gates remain separately versioned rulebooks.


| Area | Current status | What that means |
| --- | --- | --- |
| Website information architecture | CONFIRMED | Six primary sections; standalone Chart Workspace removed; Financial Analysis lives inside Company Research. |
| Technical workflow | CONFIRMED AT FLOW LEVEL | Automatic detection of VCP and Pole & Flag (Bull Flag) only; IPO Base deferred. Human approval queue supports individual, selected and all-pending approval. |
| Technical pattern rules | NOT FROZEN | Exact numerical VCP / Pole & Flag rules still require the user rulebooks and positive/negative chart acceptance examples. |
| Fundamental taxonomy branch 1 | ACCEPTED | Business quality and company classification: leader, top competitor, institutional favourite and turnaround. |
| Fundamental branches 2–12 | MVP NARROWED; REMAINDER DEFERRED | Branch 1 accepted; MVP metric calculations are Branches 2, 3, 4 and 6 with a composition evaluator. Branches 5, 7, 8, 9, 10 and 11 are deferred. |
| Data Engine V3 | FROZEN | Two adapter families, PostgreSQL + local content-addressed storage, no Redis initially, V3 error policy and data provenance. |
| Stage 0 Upstox vertical slice | IMPLEMENTATION PREPARED; LIVE RUN PENDING | Reliance instrument → candles → corporate actions → raw write → adjusted series → validation must be run with the user's token. |
| FilingAdapter | PROVISIONAL | Must pass a real NSE or BSE filing from discovery through parsed-fact validation before it is frozen. |
| Upstox Fundamentals API | DOCUMENTED; PILOT REQUIRED | Official API suite launched 11 May 2026; endpoint coverage and actual user-token access must be tested. |
| Short-horizon +8% to +10%+ objective | RESEARCH OBJECTIVE ONLY | Research objective: identify the potential for +8% to +10% or greater in 1–3 trading sessions. Requires point-in-time, out-of-sample validation; no guaranteed gain or unvalidated probability. |


### V3.2 REVIEW AND AMENDMENT SCORECARD

| Review item | V3.2 disposition | Correction now specified |
| --- | --- | --- |
| A1 — Readiness scope | FIXED | Readiness is keyed by company and dataset_family; company summary is a projection, not an authoritative scalar. |
| A2 — Adjusted-series key | FIXED | Raw and adjusted candles are separate tables; adjusted key includes policy_version and input series hash. |
| A3 — Reliance demerger window | FIXED | Phase 0 starts 2023-07-21, after the 2023-07-20 JFSL demerger record date. |
| A4 — 403 classifier evidence | FIXED | Classifier is adapter-family-specific; fetch_events retains classification_evidence. |
| B5 — Rulebooks as data | FIXED | YAML/JSON rulebooks are content-hashed and immutable once referenced. |
| B6 — Fundamental MVP | FIXED | MVP: Branch 1 plus metric modules 2, 3, 4 and 6; the evaluator is a composition layer; 5, 7, 8, 9, 10 and 11 are deferred. |
| B7 — Missing technical rules | FIXED | Use workshop-only rulebook v0-unapproved for experimental detections; no invented thresholds and no production qualification before approval. |
| B8 — Target-before-stop | DEFERRED FROM V1 | Daily-bar V1 reports horizon returns and MAE/MFE; target-before-stop is deferred until validated intraday data exists. |
| B9 — Credential routes | FIXED | Write-only credential PUT and connection-test POST routes are specified. |
| B10 — Authentication | FIXED | V1 is localhost-only and unauthenticated; authentication is introduced in Phase 6 before remote access. |
| B11 — Approval snapshot | FIXED | The snapshot is authoritative; included and excluded IDs are persisted on the approval batch. |
| C — Compute, XBRL, guidance, backtest | FIXED | Incremental tail recomputation; XBRL concept/context idempotency; guidance history floor; raw-price execution assertion. |
| D — Implementation cut line | FIXED | The next coding prompt is limited to one-company Phase 0; all later phases are reference-only. |


| Important implementation truth<br>The Stage 0 project exists, but a live successful Upstox retrieval has not yet been confirmed in this conversation. This architecture therefore treats live data validation as a gating milestone, not as a completed fact. |
| --- |


### How to read the statuses
CONFIRMED means the user explicitly approved the product or architecture decision.

FROZEN means a technical boundary should not change without an explicit architecture decision.

PROPOSED means the module belongs in the design but its detailed rules or integration are not yet approved.

PILOT REQUIRED means the official interface exists in documentation but its real response, coverage and entitlement must be verified using the configured account.


## CONTENTS
1. Product purpose and non-negotiable principles

2. Confirmed website layout and screen responsibilities

3. End-to-end user and system workflow

4. Mega architecture and bounded services

5. Data acquisition architecture and source matrix

6. Storage, schema and provenance model

7. Data quality, completeness and readiness

8. Technical detection engine

9. Technical approval queue and batch semantics

10. Fundamental intelligence engine: MVP and deferred taxonomy

11. Conference-call and management guidance intelligence

12. Potential candidates and short-horizon outcome research

13. Company Research workspace

14. Backend API and internal event contracts

15. Security, reliability and observability

16. Delivery phases and go/no-go gates

17. Acceptance criteria and test matrix

18. Open decisions and explicit exclusions

19. Source register


## 1. PRODUCT PURPOSE AND NON-NEGOTIABLE PRINCIPLES
Sirius Capital is a research and screening platform for Indian listed equities. Its primary objective is to find companies with either a valid VCP or Pole & Flag (Bull Flag) setup, identify candidates approaching a potential breakout, route detections through user-controlled approval, deeply evaluate approved companies, and rank evidence-backed potential trade candidates against the objective of a possible +8% to +10% or greater move over the next one to three trading sessions. This is an empirical research objective, not a guaranteed return.


| Primary product sequence<br>Market universe → data readiness → automatic technical detection → manual / bulk technical approval → fundamental data collection and evaluation → potential candidates → Company Research and historical outcome analysis. |
| --- |


### 1.1 Core principles
Data before analysis: no detector or fundamental rule is allowed to consume unvalidated, stale or incorrectly adjusted source data.

Collection and analysis are separate bounded systems. The collection layer stores source facts and raw evidence; technical and fundamental services calculate derived features separately.

Automatic discovery, human-controlled progression: pattern detection is automatic; the user decides which detected companies proceed to fundamental evaluation.

One company, one queue row per scan batch: if one company matches multiple patterns, it appears once with all pattern labels retained.

Explainability: every detection and fundamental verdict must show its evidence, rulebook version, data as-of time and data-quality status.

No silent data repair: source revisions, conflicts, missing periods and corporate-action uncertainty must be visible and versioned.

No invented certainty: a Potential Trade Candidate is not a guaranteed winner or an order instruction. The +8% to +10% or greater move within 1–3 trading sessions is the end-goal to investigate and validate empirically; never present it as a guaranteed or uncalibrated forecast.

Bounded automation: agents may perform defined discovery, extraction and summarization tasks; they may not change strategy rules or create unapproved workflows.


### 1.2 Explicit non-goals for V1
No broker order placement or automated trading.

No standalone Chart Workspace (removed).

No separate Financial Analysis navigation item (merged into Company Research).

No separate Qualified Stocks page (replaced by Fundamental Evaluation).

No AI visually guessing chart patterns from screenshots.

No chatbot, community feed, F&O scanner or portfolio manager in the initial product. IPO Base detection is deferred and excluded from the current build; do not implement an IPO Base scanner or tab until separately approved.

No promise that a stock will rise +8% to +10% or more in one, two or three trading sessions; this is the target outcome to measure through rigorous historical and forward validation.


## 2. CONFIRMED WEBSITE LAYOUT AND SCREEN RESPONSIBILITIES
The approved revised website blueprint is the product-design baseline. The shell uses a persistent left navigation, top header/status area, pale neutral page background, restrained gold accents and compact financial panels inspired by the supplied SwingAlgo references. Settings are accessed from the header/profile area.


| Primary navigation | Purpose | Key content |
| --- | --- | --- |
| 1. Dashboard | Command centre | Market overview; NIFTY / Sensex context; latest scan status; pending approval count; fundamental pass count; source/data health; recent discoveries. |
| 2. Screener | Pattern discovery | Two tabs only: VCP and Pole & Flag (Bull Flag); IPO Base deferred. Filters; run scan; results; selected result opens embedded chart evidence. |
| 3. Approval Queue | Human checkpoint | Manual review, approve selected, approve all pending; reject/defer; exact count and scan scope confirmation; audit history. |
| 4. Fundamental Evaluation | Evaluate technically approved companies | Evaluation queue; metric-level checks; ruleset version; Meets / Fails / Review / Insufficient Data; Potential Trade Candidate list. |
| 5. Company Research | One home per company | Overview, Technical Setup, Financials, Ownership, Documents & Calls, Announcements. |
| 6. Data Centre | System diagnostics | Upstox/API status; source adapters; instrument coverage; history coverage; missing data; filing/document jobs; validation issues. |


### 2.1 Dashboard
Top status: provider connectivity and most recent verified market-data date.

Summary tiles: eligible instruments, scanned companies, unique pattern matches, pending approvals, fundamental passes, and data warnings.

Market overview chart: NIFTY 50 / selected index, price and volume, configurable periods; FII/DII ownership or flow content appears only when source/date are available.

Latest pattern discoveries and workflow progression; all counts are database-backed, never demo placeholders.


### 2.2 Screener
Two scanner categories only: VCP and Pole & Flag (Bull Flag). IPO Base is deferred. Shared exchange, timeframe, liquidity and optional market-cap filters.

Result list shows company, symbol, all pattern tags, timeframe, detection date, pivot/evidence summary, last candle date and MARKET-DATA readiness (raw/adjusted candle and corporate-action families). Fundamental or document readiness must not be substituted into the technical scanner status.

Selecting a result opens an embedded pattern-detail panel: annotated candlestick chart, volume, detected boundaries, measurements, pivot/invalidation references and why it matched. This is not a separate chart workspace.


### 2.3 Approval Queue
The queue is the explicit boundary between automatic technical detection and expensive deeper fundamental research.


| Action | Behaviour | Safety rule |
| --- | --- | --- |
| Approve one | Approve the selected company for fundamental evaluation. | Record user, timestamp, detection ID(s) and scan/rule version. |
| Approve selected | Approve a selected set of unique companies. | Show exact selected count and require confirmation. |
| Approve all pending | Approve every currently pending unique company in the queue. | Show count, patterns included, scan date and next action; require explicit confirmation; process as an idempotent batch. |
| Reject / defer | Reject false detection or defer review. | Store reason; keep detection history; rejection does not delete the raw finding. |

Bulk approval only authorizes fundamental analysis. It never places an order. Approval batches must be resumable, auditable and safe to re-run without creating duplicate research jobs.


### 2.4 Fundamental Evaluation
Shows all technically approved companies and their evaluation states: not started, collecting data, evaluating, meets rules, fails rules, needs review, or insufficient data. It separately displays financial-statement, ownership and document readiness; market readiness does not imply fundamental readiness.

The company-level result must be supported by a metric-level checklist with observed value, benchmark, period, source, validation status and reason.

The Potential Trade Candidate view contains only companies with approved technical setup and all configured mandatory fundamental gates passed.

Fundamental rulebook version, sector template, data-as-of time and evaluation timestamp are visible.


### 2.5 Company Research
Company Research is contextual and opens from any company row. It includes all financial analysis; there is no separate Financial Analysis page.


| Tab | Contents |
| --- | --- |
| Overview | Identity, ISIN, sector, business description, key segments, summary, company category, major strengths and risk flags. |
| Technical Setup | Current and historical pattern detections; annotated chart; pivot; invalidation; volume evidence; trend and relative strength. |
| Financials | Profit & Loss, Balance Sheet, Cash Flow and Ratios; quarterly and annual views; source periods; consolidated/standalone basis. |
| Ownership | Promoter, FII/FPI, DII, mutual funds and other categories; quarterly changes; pledge and filing evidence where available. |
| Documents & Calls | Annual reports, quarterly results, investor presentations, call transcripts/audio and AI-assisted analysis with source links. |
| Announcements | Corporate actions, results, orders, capex, governance disclosures and other material developments. |


### 2.6 Data Centre and Settings
Data Centre: source health, API requests, instrument-master refresh, raw/adjusted candle coverage, corporate-action status, filing/document jobs, parser failures, data-quality issues and readiness distribution grouped by company_dataset_readiness.dataset_family.

Settings: write-only source credential setup and test-connection status; eligible universe; exchange scope; timeframes; scan schedule; source configuration; approved rulebook versions; theme. Credential values are never returned to the UI.


## 3. END-TO-END USER AND SYSTEM WORKFLOW
Core product funnel: technical detection is automatic; manual/bulk approval controls entry into fundamental evaluation.


### 3.1 System sequence
Universe manager resolves listed companies and exchange instruments using ISIN-first identity where available.

Market data collector retrieves daily historical candles and relevant corporate actions; ingestion stores raw and adjusted series separately.

Readiness service blocks instruments with unresolved adjustment or material data-quality issues from technical scanning.

Market Feature Engine calculates the reusable technical feature set from validated daily/weekly series.

Two pattern detectors run independently using approved, versioned rulebooks: VCP and Pole & Flag (Bull Flag).

Detector outputs are grouped by unique company for the scan batch; all matching pattern labels are preserved.

Approval Queue supports individual review, approve selected, or approve all pending. Every action is logged and idempotent.

Approved-company jobs retrieve structured financials, shareholding, company profile, competitor data, filings and the document pack.

Fundamental engine applies the appropriate sector-specific rulebook and returns metric-level evidence.

Potential Trade Candidate status is granted only when required data-readiness gates and mandatory fundamental rules pass.

Company Research exposes the full evidence and transcript/management analysis. Historical outcome research evaluates actual future price paths later.


| Deduplication rule / A company matching VCP and Pole & Flag in the same scan batch appears once in Approval Queue, with both patterns attached. Separate detection records remain available for audit and later outcome testing. |
| --- |


## 4. MEGA ARCHITECTURE AND BOUNDED SERVICES
Overall system map. The data-acquisition plane has no investment-analysis logic.


### 4.1 Logical modules

| Module | Responsibility | Must not do |
| --- | --- | --- |
| Universe | Company identity, ISIN, exchange instruments, listing lifecycle and eligibility. | Do not treat exchange symbols as permanent identity. |
| Data Acquisition | Fetch and preserve source material; create raw events and source facts. | Do not calculate technical patterns, investment ratios or recommendations. |
| Normalization / QA | Parse typed data, map labels/units, reconcile versions, calculate completeness. | Do not silently overwrite conflicting sources. |
| Market Features | Produce derived technical features from validated candle series. | Do not mutate raw candles. |
| Pattern Detectors | Run VCP and Pole & Flag (Bull Flag) rulebooks only. IPO Base is deferred. | Do not invent or auto-modify strategy thresholds. |
| Approval Workflow | Human decisions and batch approval job creation. | Do not place trades or skip the approval policy. |
| Fundamental Engine | Calculate metrics, apply sector rulebooks, produce evidence-backed verdicts. | Do not write derived ratios into source financial facts. |
| Management Intelligence | Extract transcript claims, topics, guidance and comparisons. | Do not treat model sentiment as verified company fact. |
| Outcome Research | Time-aware historical evaluation of candidate outcomes. | Do not use future information at a historical decision point. |
| Web/API Layer | Serve UI screens and workflow operations. | Do not contain scraping/parser/financial logic in UI components. |


### 4.2 Deployment shape
Frontend: React + TypeScript + Vite; charts embedded in Screener result detail and Company Research Technical Setup. Use a dedicated candlestick library such as TradingView Lightweight Charts after confirming the selected version and licence conditions.

Backend: FastAPI modular monolith. Keep module boundaries explicit; do not introduce microservices for the pilot.

Database: PostgreSQL. For the pilot, jobs are stored in PostgreSQL and claimed with SELECT ... FOR UPDATE SKIP LOCKED. Redis is deferred until measured queue contention justifies it.

Object storage: local filesystem behind a storage interface; SHA-256 content-addressed, write-once objects. A later MinIO change should only replace the storage adapter.

Worker model: separate worker process(es) from the API process; source-specific concurrency and rate budgets are enforced by the scheduler.

Configuration: environment variables for API credentials and database connection. Never expose tokens to the frontend or commit them to the repository.


## 5. DATA ACQUISITION ARCHITECTURE AND SOURCE MATRIX
Data acquisition pipeline, from source-specific adapter to canonical records and readiness.


### 5.1 Two adapter families (frozen V3.2 boundary)

| Contract | Required responsibilities | Example / status |
| --- | --- | --- |
| MarketDataAdapter | Authenticated API calls; instrument resolution; time-series windows/paging; typed candles; corporate actions; source error mapping; raw response capture. | Upstox is the Stage 0 implementation. MarketDataAdapter remains operationally unverified until a real token-backed response, raw storage, corporate-action adjustment and Stage 0 invariants pass. |
| FilingAdapter | Document discovery; metadata capture; download; immutable object write; XBRL/CSV/PDF parse; parsed-fact validation; revision identity. | NSE/BSE FilingAdapter remains provisional until its own real filing independently completes discovery, immutable download, parse and fact validation. Do not infer its contract from Upstox. |
| Shared envelope only | Job ID, company/instrument identity, source, requested range/document, attempt, start/end, status, error class and output object references. | Do not merge the two adapter contracts into one API-shaped interface. |


### 5.2 Source strategy and current role

| Source | Data role | Initial integration status |
| --- | --- | --- |
| Upstox Market Data | Instrument master, daily OHLCV V3, corporate actions, quotes/streaming later. | Primary MarketDataAdapter; daily BOD JSON refresh; instrument_key used as identifier. |
| Upstox Company Fundamentals APIs | Company profile, balance sheet, cash flow, income statement, shareholdings, key ratios, corporate actions and competitor profiles. | Primary structured-fundamentals connector to pilot. Official suite announced effective 11 May 2026. |
| NSE filings | Integrated filing financials, XBRL/download items, audited/unaudited and consolidated/standalone metadata, original/revised filing details. | FilingAdapter candidate; public page capability is documented, but real discovery/download/parse sample must pass. |
| BSE filings | Integrated Filing–Financial XBRL and corporate disclosures. | Separate FilingAdapter candidate; utility availability does not itself prove a reliable bulk interface. Test real sample. |
| Company investor relations | Annual reports, investor presentations, call transcripts/recordings, announcements. | Source-specific document connector where files/links are available and parseable. |
| Screener.in | Useful derived ratios and company summary as manual comparison reference. | No public API per support documentation; premium CSV export can be imported manually. Not in automated crawl critical path. |
| MarketSmith India | Supplementary chart/fundamental research reference. | No automated crawler in V1; do not make its data a dependency of the platform. |


| Important 2026 Upstox update<br>Upstox announced a Company Fundamentals API suite effective 11 May 2026. The documented suite covers eight functions: company profile, balance sheet, cash flow, income statement, share holdings, key ratios, corporate actions and competitors. This can reduce third-party scraping dependency, but endpoint history depth, response completeness, access entitlement and source-attribution requirements must be validated in the pilot. |
| --- |


### 5.3 Upstox endpoint map

| Function | Documented route pattern | Use in Sirius Capital |
| --- | --- | --- |
| Instrument master | BOD JSON gzip downloads:<br>NSE: https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz<br>BSE: https://assets.upstox.com/market-quote/instruments/exchange/BSE.json.gz<br>Complete: https://assets.upstox.com/market-quote/instruments/exchange/complete.json.gz | Daily refresh and exchange-to-ISIN mapping; preserve mapping history; use instrument_key, not exchange_token, as the stable API identifier. |
| Historical candles | /v3/historical-candle/{instrument_key}/days/1/{to_date}/{from_date} | Daily OHLCV base series; weekly series may be derived or retrieved and cross-checked. |
| Company profile | /v2/fundamentals/{isin}/profile | Business description and sector context. |
| Balance sheet | /v2/fundamentals/{isin}/balance-sheet | Historical summary and detailed line items where returned. |
| Cash flow | /v2/fundamentals/{isin}/cash-flow | Operating, investing and financing flows; detailed line items where returned. |
| Income statement | /v2/fundamentals/{isin}/income-statement | Quarterly and yearly P&L history; detailed line items where returned. |
| Shareholdings | /v2/fundamentals/{isin}/share-holdings | Quarterly promoter/FII/DII/public ownership pattern. |
| Key ratios | /v2/fundamentals/{isin}/key-ratios | PE, PB, ROA, ROE, ROCE, EV/EBITDA and sector comparison. |
| Corporate actions | /v2/fundamentals/{isin}/corporate-actions | Dividend, bonus, split, rights event metadata. |
| Competitors | /v2/fundamentals/{isin}/competitors | Peer discovery and sector/market-cap context. |

Rate-limit note: the current Upstox documentation lists standard API limits of 50 requests/second, 500/minute and 2,000 per 30 minutes, per API and per user. The scheduler must enforce all windows and configure a lower safety budget. Do not estimate throughput from RPS alone.

Literal Upstox fundamentals request examples (the ampersand is the query-parameter separator and must be preserved):
GET https://api.upstox.com/v2/fundamentals/{isin}/balance-sheet?type=consolidated&fs=true
GET https://api.upstox.com/v2/fundamentals/{isin}/cash-flow?type=consolidated&fs=true
GET https://api.upstox.com/v2/fundamentals/{isin}/income-statement?type=consolidated&time_period=quarterly&fs=true
GET https://api.upstox.com/v2/fundamentals/{isin}/income-statement?type=consolidated&time_period=yearly&fs=true
The key-ratios route has no query parameters in the current documented request example. Build requests with a URL/query-parameter library rather than concatenating or rewriting parameter strings manually.


### 5.4 FilingAdapter processing path
1. Discover filing metadata: company, exchange, period end, filing/broadcast date, audited status, standalone/consolidated basis, original/revised state and source URL/file identity.

2. Download the exact source document/XBRL/CSV and store the bytes immutably before parsing.

3. Parse XBRL/CSV/PDF into raw facts while preserving source labels, units, contexts, dimensions and source references.

4. Normalize metric names without destroying original XBRL concepts or raw labels.

5. Validate period, unit, sign, statement basis, revision and key cross-statement relationships.

6. Only after a real source example passes the complete path may the FilingAdapter contract be frozen.


### 5.5 Scheduler, retries and egress (V3.2 frozen)

| Response / failure | Required behaviour |
| --- | --- |
| 403-challenge (JS interstitial / CAPTCHA / bot-score challenge) | FilingAdapter browser/HTML only: pause and record the challenge evidence. Do not bypass it and do not attempt alternate egress. A challenge manually solved by the user may persist cookie/storage state for that same supervised session. This class is not expected from the Upstox JSON MarketDataAdapter. |
| 403-IP-reputation or 403-ASN | Adapter-specific IP-reputation/ASN block: classify only when explicit headers, provider diagnostics or network evidence support it. Attempt one configured alternate fixed egress once where the source supports it; if still blocked, pause and preserve both attempts and evidence. |
| Unclassified 403 | Pause for review. Persist status, safe response headers, body-snippet SHA-256, any Akamai/reference ID, classifier version and the reason no narrower class could be established. |
| 429 | Retryable load signal for both adapter families. Honour Retry-After, per-user/per-API windows, bounded retries and the job budget. Do not treat it as a block requiring egress change. |
| 401 | Credential/session failure. Stop the affected job; permit renewal only through the source’s documented authentication flow. Never log or echo secrets. |
| Timeout / transient 5xx | Bounded exponential backoff with jitter and idempotency protection; circuit-break the source after the configured threshold. |
| Unexpected 200 body | Run response-quality checks for challenge text, zero-length or wrong file type, schema drift and content-hash anomalies. For MarketDataAdapter, record an unexpected intermediary/challenge body as unclassified unless explicit evidence supports a narrower class. |
| Adapter-family scope and evidence | The classifier receives adapter_family. `403-challenge` is a FilingAdapter/browser response class; it is not a generic Upstox API class. `fetch_events.classification_evidence` stores a redacted header allowlist, body-snippet hash, challenge markers, Akamai/reference ID when present, egress profile ID and classifier version. Never store authorization headers or raw secrets. |

Source-level controls: primary and at most one configured alternate fixed egress where supported; per-source rate budgets; source health; circuit breaker; adapter-family-specific response classification; manually solved session cookies may persist only within the same supervised session; bounded job attempts. No rotating proxy pool or fingerprint-spoofing layer. A challenge classification is principally reachable for FilingAdapter browser/HTML responses; MarketDataAdapter is an authenticated JSON/API family and its expected classes are 401, 403-IP-reputation, 403-ASN, unclassified 403, 429 and transient 5xx. Every classification must persist its supporting evidence in fetch_events.classification_evidence.


## 6. STORAGE, SCHEMA AND PROVENANCE MODEL

### 6.1 Stage 0 initial tables (eight)

| Table | Purpose / key constraints |
| --- | --- |
| companies | Canonical company identity anchored by ISIN where available; sector and stable identity metadata only. Do not store one authoritative company-wide readiness_state or missing_periods here. |
| instruments | Exchange-specific listing/instrument records, Upstox instrument_key, symbol history, active status, mapping snapshot and source. Preserve historical mappings; refresh the BOD master daily. |
| collection_jobs | Job type, source, adapter_family, scope, stable idempotency key, run window, attempts, status, next retry and immutable result-object references. |
| fetch_events | Request/response attempts, source, adapter_family, endpoint, dates, status, latency, response hash, error class, egress profile identifier and classification_evidence JSONB (redacted headers, body-snippet hash, reference ID, classifier version). |
| market_candles_raw | Immutable source observations only. Unique by instrument, timeframe, candle timestamp and source. Preserve raw OHLCV, source payload hash, fetched_at and instrument-master snapshot reference. No adjusted values in this table. |
| corporate_actions | Source-reported event type, ratio/details, announcement/ex/record dates, ISIN, source, raw event fingerprint, verification state and evidence object. Cash dividends are recorded but non-adjusting for split_bonus_adjusted; only unresolved split, bonus, rights or demerger events block adjusted-series publication. |
| market_candles_adjusted | Deterministic derivative of immutable raw candles. Unique key includes instrument, timeframe, timestamp, source, policy_version and input raw-series hash. Store adjustment-policy hash and corporate_actions_applied event fingerprints on each adjusted candle/series lineage. |
| company_dataset_readiness | One calculated record per company_id + dataset_family. Fields include state, derived missing_periods, requirement_policy_version, observed coverage and calculated_at. Company-level readiness is a projection/view over families, never an authoritative scalar column. |


### 6.2 Downstream analysis stores (later phases)
Do not pre-create every table before the first real adapter. The following logical entities are expected as the analysis engines become real; their exact schema should be created from tested interfaces and actual records:


| Logical entity | Purpose |
| --- | --- |
| market_features | Derived technical features keyed by instrument, timestamp, timeframe, feature name/version and input-series hash. Compute incrementally only for a new closed candle and affected tail window; do not materialize/recompute the full universe history every day. |
| scan_runs / pattern_detections | Scan scope, data-as-of, rulebook version, detected structures, measurements, chart annotations and evidence. |
| approval_batches / approval_decisions | Approval batches/decisions include the immutable included-ID snapshot, excluded-ID set, scan scope, user/actor, confirmation, timestamp and idempotent downstream job identity. IDs added after snapshot are excluded and persisted as excluded IDs on that batch. |
| fundamental_evaluations / metric_results | Enabled MVP only: Branch 1 classification plus revenue growth, earnings/EPS, profitability/returns and cash-flow/earnings-quality metrics. Cross-branch evaluator composes gates; deferred branches are not built in the first fundamental MVP. |
| transcript_segments / extracted_claims / management_guidance | Speaker-attributed transcript passages, topic sentiment and guidance claims. A management-guidance reliability indicator is suppressed until at least 8 resolved comparable claims across at least 6 distinct quarters are available; otherwise show insufficient_history. |
| outcome_observations / backtest_runs | Historical entry point, subsequent returns, target/stop event order, MAE/MFE, costs, market regime and model version. |
| source_documents (later FilingAdapter phase) | Original document identity, source URL, content hash, issuer, document type, period, filing_date, revision identity, immutable storage key and parse status. Excluded from Stage 0 market-data slice. |
| financial_facts (later FilingAdapter phase) | Source-reported facts only. Preserve raw label, XBRL concept QName, contextRef, unitRef, dimensions, value, unit, period, accounting basis, filing revision and source/document linkage. Idempotency uses XBRL concept + contextRef + unitRef + dimensions + filing/revision identity; raw label is provenance only. For non-XBRL sources, use canonical metric identity + context + period + basis + source document hash. |


### 6.3 Time, period and accounting discipline
period_end is a DATE and means the financial period covered; filing_date is a separate DATE; ingested_at is the timestamp when our system captured the source. Never substitute one for another.

Indian fiscal-year labels follow April–March. Store both the explicit period_end and an unambiguous FY/quarter label.

Standalone and consolidated facts are separate observations and are never merged. Keep audited/unaudited and original/revised status.

Revisions/restatements create new versions. Prior facts remain queryable for point-in-time testing.

For XBRL facts, idempotency uses company, filing/document identity, taxonomy concept QName, contextRef, unitRef, dimensions and revision identity; raw_label is retained for provenance but is never the primary identity key. For CSV/PDF facts without XBRL contexts, use a stable canonical metric ID plus period, basis, unit, dimensions/context and source-document hash.

Raw-candle uniqueness is instrument + timeframe + candle timestamp + source. Adjusted candles are stored separately and keyed by instrument + timeframe + candle timestamp + source + policy_version + raw-series input hash. A policy change creates a new adjusted series; it never collides with or mutates prior adjusted output.


### 6.4 Immutable object storage
Every original response/document is stored by SHA-256 content hash. An existing object is verified and never overwritten.

The object-store interface is defined now, while the initial implementation is a local directory. MinIO can be introduced later by replacing the storage implementation, not the callers.

Raw API payloads, original filings, parsed outputs, canonical raw candle series, adjusted series and validation reports are distinct objects with explicit lineage.

HTML snapshots, if later supported, have a configured retention window. Original filing documents and audit evidence follow a separate retention policy.

Attribution and redistribution: preserve source attribution and enforce source-specific storage, display and re-publication conditions before exposing or redistributing any collected content.


## 7. DATA QUALITY, COMPLETENESS AND READINESS
The system must distinguish HTTP success, source availability, parse success, normalized-data validity and analytical readiness. These are separate states.


### 7.1 Readiness state model

| State | Meaning | Downstream behaviour |
| --- | --- | --- |
| not_started | No required collection has run. | Do not scan/evaluate. |
| collecting | Required collection jobs are active. | Wait; show progress. |
| ready | Required datasets present and validation gates passed. | May be used by the relevant analysis module. |
| partial | Some periods/fields missing but the usable subset is known. | Use only if a rule explicitly tolerates the gap; display missing periods. |
| needs_review | Conflicting sources, ambiguous corporate action or parser uncertainty. | Block qualification until resolved. |
| failed | Required source job failed after retry budget. | Keep failed job details; allow manual retry. |

Readiness is a function of (company_id, dataset_family), not a scalar property of a company. The authoritative record is company_dataset_readiness(company_id, dataset_family, state, missing_periods, calculated_at, requirement_policy_version, observed_coverage). Example families include market_candles_raw, market_candles_adjusted, corporate_actions, financial_statements, ownership and documents. A company-level badge is a projection across family records and must not be stored as the source of truth.


### 7.2 Completeness model
Store readiness only in company_dataset_readiness, keyed by company_id + dataset_family. Any readiness_score is family-scoped and calculated; missing_periods is derived from the versioned requirement policy versus observed valid periods, never manually typed. Company-level summary is a query/view projection and is not stored as a scalar on companies.

The required-period policy is selected per dataset_family and depends on listing date, sector, instrument type, analysis branch and verified reporting/trading calendar. A company may be market-ready and fundamental-incomplete at the same time. Technical scanners consume market_candles_adjusted readiness; the fundamental evaluator consumes financial_statements and any required ownership/documents readiness. A newly listed company may be insufficient-history for a detector without being globally unready.

Financial completeness checks expected annual/quarterly periods, P&L, balance sheet, cash flow, basis, audited status and source revision.

Market completeness checks expected sessions against a versioned exchange calendar, missing candles, duplicate candles, date/timezone alignment, OHLC consistency and volume validity. If the calendar is not verified, mark the gap as calendar_unverified rather than declaring it missing. Phase 0 selects request to_date using a deterministic heuristic: the last weekday (Monday-Friday) strictly before the run date in Asia/Kolkata; never request the current IST date or a future date. This is not an exchange-holiday calendar. Persist requested_to_date and latest_returned_candle_date separately; if a weekday was an exchange holiday or cannot be confirmed, retain calendar_unverified until a verified calendar is introduced.

Document completeness checks whether the expected report/transcript type and period were found, downloaded and parsed. Availability and source coverage are recorded separately.


### 7.3 Reconciliation
When sources differ, store both source observations and a reconciliation issue. Compare company identity, period, units, currency, standalone/consolidated basis, audited status, revision, and accounting concept. The system may assign a preferred source for a specific field only through a versioned source-priority rule; it must never discard the alternative observation.


### 7.4 Corporate actions and adjusted candles
Raw candles remain immutable in market_candles_raw. market_candles_adjusted is a deterministic derivative of the exact raw-series hash, immutable corporate_actions events and a versioned adjustment policy. Its unique key includes policy_version and raw-series hash. Each adjusted candle records corporate_actions_applied event IDs/fingerprints. The Phase 0 adjustment basis is named split_bonus_adjusted. Cash dividends are recorded in corporate_actions with amount and event dates, but are non-adjusting for this price-only series: do not adjust historical OHLC prices or volume for cash dividends, and do not block publication because of a dividend. A total-return series that credits/reinvests dividends is a separate basis and is outside Phase 0. Only split, bonus, rights and demerger events can block adjusted-series publication when their transformation is unresolved or not approved. Rebuilding with the same raw bytes, event records and policy version must produce byte-identical canonical output. A corrected event or policy produces a new series version; no prior output is overwritten.


| Invariant | Required test |
| --- | --- |
| Non-event return | On adjusted close-to-close prices, no non-event daily return may exceed approximately 35% without an explicit reviewed explanation. A breach fails validation or is marked needs_review; it is not silently accepted. |
| Implied market-cap continuity | Phase 0 does not collect reliable dated shares-outstanding observations, and the initial eight-table schema has no such source field. Therefore this invariant is expected to be not_verifiable in Phase 0 and does not block the Phase 0 exit gate. Do not infer share counts from percentage shareholding. In a later phase, market-cap continuity becomes testable only after a reliable dated shares-outstanding source and lineage are added; then price × event-adjusted shares must remain continuous within a configured tolerance. |
| Volume factor | Adjusted volume / raw volume must equal the share multiplier, i.e. the inverse of the historical price adjustment factor, for every non-zero raw-volume candle. The ratio convention must be stored explicitly and tested per event type. |
| Byte-identical recomputation | Rebuild adjusted candles from immutable raw candle bytes + stored corporate-action events + policy_version. Canonical serialization, ordering, numeric precision and SHA-256 must match byte-identically. |
| Event linkage | Every adjusted candle/series references all corporate_actions_applied event IDs/fingerprints that changed it, plus the raw-series hash and adjustment-policy hash. |


| Adjustment safety<br>Bonus ratio convention is validated for the Reliance 1:1 Stage 0 event. Cash dividends are recorded but do not adjust OHLC or volume in the split_bonus_adjusted series and never block its publication; total-return adjustment is a separate future basis. Only split, bonus, rights and demerger events can block publication when unresolved or lacking an approved event-specific transformation.<br> |
| --- |


## 8. TECHNICAL DETECTION ENGINE
The technical system scans numerical OHLCV data. It does not scrape chart screenshots and does not ask an LLM to visually guess patterns. Pattern output is rendered as an annotated chart for human review.


### 8.1 Inputs and shared feature layer

| Input / feature | Purpose |
| --- | --- |
| Validated split/bonus-adjusted OHLCV | Consistent price structure across corporate actions; retain raw/tradable series in parallel. |
| Daily and weekly bars | Daily is the primary scanner input; weekly may be retrieved/derived and cross-checked. |
| Swing highs/lows | Identify pivots, base boundaries, impulse legs and pullbacks. |
| ATR / volatility / range statistics | Measure contraction, expansion and pullback depth. |
| Volume and relative volume | Compare volume through rallies, declines and consolidation. |
| Moving-average structure | Trend context such as 50-day / 200-day relationships; exact requirements belong to rulebooks. |
| Relative strength | Compare stock performance against NIFTY and, when available, a relevant sector benchmark. |
| 52-week range and liquidity | Context for proximity to highs, base quality and whether the candidate can be meaningfully traded. |
| Instrument history / corporate actions / calendar | Ensure sufficient pattern history, prevent false split gaps and avoid look-ahead errors. |

Incremental compute budget: process each newly closed daily candle once per instrument, compute/update shared features once, and rerun each detector only over the affected tail window required by its lookback. Do not recalculate or persist the full historical feature matrix for every instrument on every trading day. A rulebook/feature-engine version change or corporate-action correction may trigger a controlled full rebuild for the affected instrument. For a 5,000-instrument universe and two detectors, a normal EOD run is at most 10,000 detector invocations, with shared features computed once per instrument/timeframe; it is not a full-history feature-row rebuild. Record runtime, rows read/written and rebuild reason.


### 8.2 VCP detector
Workshop basis: price-and-volume study, a long-term trend, current price action, low-risk entry points, successive contractions, pivot points, supply/demand behaviour and confirmation from follow-through buying. The workshop describes the VCP template and contraction sequence but does not provide a complete machine-ready set of thresholds.

Prior uptrend / price advance context.

Swing-high and swing-low sequence; contraction depth and duration.

Whether successive contractions become progressively tighter under the eventual approved definition.

ATR/range contraction, volatility changes and overlap between price swings.

Volume behaviour during each contraction and during advances; dry-up versus heavy supply.

Pivot/resistance level and distance of latest close from pivot.

Breakout status and volume confirmation; distinguish setup-in-progress from confirmed breakout.

Record invalidation conditions and data-quality blockers. Assign the state only through the shared lifecycle enum in Section 8.4; preserve the reason and as-of candle.


### 8.3 Pole & Flag (Bull Flag) detector
Identify a qualifying impulse/pole move using the approved trend and magnitude rule.

Identify the consolidation/flag channel or orderly pullback after the impulse.

Measure retracement depth, duration, slope, price overlap and volatility.

Compare volume on the pullback with the impulse and prior normal volume.

Identify flag resistance/pivot and invalidation boundary.

Distinguish a controlled pullback from a broader trend failure or high-volatility decline. Assign the state through the shared lifecycle enum in Section 8.4; show distance to pivot and rule evidence.


### 8.4 Shared candidate lifecycle states
Use one shared enum for both detectors: Forming (pattern developing); Near Pivot (setup intact and close to its defined trigger); Breakout Triggered (approved trigger condition met); Extended / Late (price has moved beyond the configured acceptable entry zone); and Invalidated (pattern rules no longer hold). Store the enum value once per detection schema; do not duplicate or drift state definitions in individual detector modules. The scanner must separate pre-breakout candidates from triggered or extended moves.


### 8.5 Detection record and explainability

| Field | Required content |
| --- | --- |
| identity | Company ID, ISIN, exchange instrument, symbol and pattern type. |
| as_of | Scan timestamp, last closed candle date, timeframe, data series hash. |
| rule lineage | Pattern rulebook ID/version and feature-engine version. |
| geometry | Base start/end, swing points, contraction/impulse/pullback boundaries, pivot, invalidation, breakout level where applicable. |
| measurements | Percentages, durations, ATR/range, volume ratios, relative strength and values used by the actual rulebook. |
| explanation | Matched rules, failed/soft conditions, confidence/quality label only if empirically calibrated. |
| status | Detected, pending review, approved/rejected/deferred, invalidated or superseded. |


| Rulebook freeze boundary / VCP and Pole & Flag detector modules and their evidence schema are architectural components. Exact thresholds are data files, not code constants. Store YAML/JSON in the repository, schema-validate and content-hash every version, and make a referenced version immutable. If user rules are absent at Phase 5 start, use only explicit workshop material in experimental rulebook v0-unapproved; unspecified thresholds remain unconfigured and cannot qualify Potential Trade Candidates. |
| --- |


### 8.6 Rulebooks are versioned data, not code
Technical and fundamental thresholds must live in YAML or JSON rulebook files in the repository (for example, rulebooks/technical/vcp/, rulebooks/technical/pole_flag/ and rulebooks/fundamental/). Each version is validated against a schema, content-hashed, assigned an immutable version, and loaded by the engine as data. Once a detection or evaluation references a rulebook version/hash, that file is immutable; edits create a new version and hash. Persist rulebook ID, version and content hash on every detection/evaluation. Thresholds must not be hardcoded as Python constants.


## 9. TECHNICAL APPROVAL QUEUE AND BATCH SEMANTICS

### 9.1 Candidate creation and grouping
A scan produces pattern detections. Detections are grouped by company for the same scan batch. One company appears once in the queue, retaining all matching patterns and their individual evidence records.

Queue ordering may be configurable (newest, pattern type, liquidity, evidence completeness), but no hidden ranking or automatic approval should be introduced without specification.


### 9.2 Bulk approval algorithm
1. At click time, query the exact set of currently pending unique company IDs within the selected scan scope.

2. Display the count, scan timestamp, included pattern types, excluded/blocked candidates and next action.

3. Require explicit confirmation. The snapshot is authoritative and immutable: it contains the exact included unique company IDs, scan IDs, filters, pattern set and timestamp. Companies added after the snapshot are excluded from this commit; persist those excluded IDs (and exclusion reasons) on the approval batch. The displayed count cannot silently change before commit.

4. Create one approval batch and one decision row per included company; persist included_company_ids and excluded_company_ids on the batch (or normalized batch-membership rows), and use idempotency keys to prevent duplicate decisions/jobs.

5. Enqueue one fundamental research/evaluation workflow per approved company. The queue may process in controlled parallel batches while reporting progress.

6. If processing fails halfway, resume only unfinished jobs; never replay completed downstream work without an explicit reprocess version.


### 9.3 Human feedback
Rejected detections should retain a rejection reason and optional annotation. User decisions can later form a labelled dataset for detector evaluation, but the model/rulebook must not change itself. A change requires a new rulebook version and an offline test report.


## 10. FUNDAMENTAL INTELLIGENCE ENGINE — MVP AND DEFERRED TAXONOMY
Implementation scope is deliberately smaller than the full research taxonomy. Branch 1 (Business Quality and Company Classification) is accepted. The first metric MVP includes Branch 2 (Revenue Growth), Branch 3 (Earnings/EPS), Branch 4 (Profitability/Returns) and Branch 6 (Cash Flow/Earnings Quality). Section 10.12 is the evaluator/composition layer, not an independent analytical branch. Branches 5, 7, 8, 9, 10 and 11 remain reference-only and are deferred from the first fundamental implementation.


| Fundamental implementation boundary: Branch 1 — Business Quality and Company Classification is accepted. MVP metric calculations: Branches 2, 3, 4 and 6. The cross-branch evaluator composes their results; Branch 12 is not a peer module. Branches 5, 7, 8, 9, 10 and 11 are deferred reference material. |
| --- |


### 10.1 Branch 1 — Business quality and company classification (ACCEPTED)
The workshop identifies four useful company categories. The system should classify a company into one or more evidence-supported categories; categories are descriptive, not automatic passes.


| Category | Business questions | Evidence to collect |
| --- | --- | --- |
| Market leader | Is the company a leader in a growing market? Does it have scale, distribution, technology, brand or cost advantages? | Market share, segment/industry growth, pricing power, margins, ROIC, customer base and product position. |
| Top competitor | Is the company a strong second/third player with a credible path to gain share? | Relative growth, capacity, new products, competitor comparisons and customer wins. |
| Institutional favourite | Does the company demonstrate the quality, liquidity, governance and visibility that attract long-horizon institutions? | Quarterly shareholding, float/liquidity, disclosures, earnings quality and institutional ownership trend. |
| Turnaround situation | Is there evidence of operating recovery, changed management, restructuring, margin recovery or improving economics? | Historical losses, new management actions, restructuring costs, debt, cash flow, margin trend and subsequent execution. |

Workshop good-candidate attributes: growth; accelerating EPS and revenues; strong market position; sustainable trends; scalable business models. Workshop warning attributes: capital-intensive economics, limited pricing power, heavy regulation, margin pressure and eroding industry position. These are assessment dimensions; sector context determines interpretation.


### 10.2 Branch 2 — Revenue growth (MVP calculation module; thresholds pending)
Quarterly YoY growth for recent 2–3 quarters; compare with a longer history.

Sequential growth, seasonality and a two-quarter average; do not treat seasonal QoQ jumps as structural acceleration.

Annual 3–5-year revenue CAGR and current growth versus that baseline.

Segment, geography, product and customer concentration; identify which units drive growth.

Separate volume growth, price/mix growth, acquisitions and currency effects when data supports it.

Compare revenue growth with receivables, inventory and cash collection to assess revenue quality.


### 10.3 Branch 3 — Earnings and EPS (MVP calculation module; thresholds pending)
Quarterly EPS/PAT growth for the most recent 2–3 quarters; the workshop cites +20% or more as a favourable reference, not a universal law.

Sequential acceleration and current growth versus 3–5-year growth.

Annual earnings trend and possible breakout year; distinguish recurring operating gains from low-base effects.

Estimate revisions and upcoming 1–2 quarter expectations only where a licensed/verified consensus source exists.

Earnings maturity classification: early acceleration, strong growth, peak/plateau, deceleration, negative surprise or downward revisions.

Dilution, exceptional items, tax effects and non-operating income must be separated from recurring EPS.


### 10.4 Branch 4 — Profitability and returns (MVP calculation module; thresholds pending)
Gross margin, EBITDA/operating margin, EBIT margin and PAT margin: latest value, annual/quarterly trend and peer percentile.

ROE, ROCE, ROA and ROIC: current, multi-year history, direction and industry comparison.

Separate true operating leverage from one-off cost cuts or temporary input-price benefits.

Investigate margin expansion/contraction with pricing, utilization, commodity costs, product mix and wage/capacity data.

Workshop ROE reference of roughly 15–17% is a broad guide for many companies, not a universal threshold; compare within sector and business model.


### 10.5 Branch 5 — Balance sheet, leverage and liquidity (DEFERRED)
[DEFERRED — reference only; not implemented in the first fundamental MVP] Gross debt, net debt, debt/equity, net debt/EBITDA and interest coverage, with maturity and currency context.

Current/quick ratio where meaningful; working capital days; receivables and inventory build-up.

Capital work in progress, capex commitments, guarantees and contingent liabilities.

Equity dilution, warrants, convertibles and changes in share count.

Separate financial-sector models for banks/NBFCs/insurers; industrial leverage ratios must not be reused blindly.


### 10.6 Branch 6 — Cash flow and earnings quality (MVP calculation module; thresholds pending)
Operating cash flow versus PAT and EBITDA across multiple years and quarters.

Free cash flow, maintenance/growth capex, cash conversion and funding requirements.

Receivable days and inventory growth relative to revenue growth.

Accrual measures and cash-flow persistence; investigate profit growth without operating cash support.

Cash taxes versus reported tax expense; large or persistent differences trigger investigation, not automatic fraud conclusions.

One-time gains, asset sales, subsidies, exceptional items and non-operating income are isolated from recurring performance.


### 10.7 Branch 7 — Accounting quality and forensic indicators (DEFERRED)
[DEFERRED — reference only; not implemented in the first fundamental MVP] Revenue recognition policy changes and large period-end revenue/receivable movements.

Repeated exceptional income, capitalised operating costs or unexplained other income.

Auditor qualifications, resignations, restatements and accounting-policy revisions.

Related-party receivables, loans, guarantees and unusual transactions.

Inventory obsolescence, receivables ageing and impairment indicators.

Optional research indicators (e.g., accrual-based measures or Beneish-style red-flag models) may be included as warnings only after local validation; never present them as fraud determinations.


### 10.8 Branch 8 — Management quality, governance and capital allocation (DEFERRED)
[DEFERRED — reference only; not implemented in the first fundamental MVP] Management guidance accuracy and explanation of missed targets.

Capital allocation: capex returns, acquisitions, buybacks, dividends, debt reduction and reinvestment discipline.

Promoter pledging, insider trades where reliably disclosed, management compensation and share issuance.

Auditor changes, board/independent-director changes, related-party transactions and regulatory findings.

Track promises and decisions over time; no single management statement is treated as verified performance.


### 10.9 Branch 9 — Ownership and institutional trend (DEFERRED)
[DEFERRED — reference only; not implemented in the first fundamental MVP] Promoter, FII/FPI, DII, mutual-fund, insurance and public shareholding across quarters.

Absolute percentage-point change and trend across multiple quarters.

Promoter pledge changes, free float and concentration.

Compare ownership trend with price, liquidity, disclosures and operating fundamentals; rising institutional holding is not an automatic pass.


### 10.10 Branch 10 — Industry position and catalysts (DEFERRED)
[DEFERRED — reference only; not implemented in the first fundamental MVP] Sector/industry growth and cyclicality; peer group and market-share trends.

Competitive intensity, substitute threats, pricing power and customer/supplier concentration.

Order book, order inflow, cancellations and conversion to revenue, where disclosed.

Capacity utilization, expansion, capex, commissioning delays and expected returns.

Regulatory, policy, export, commodity, technology and demand catalysts.


### 10.11 Branch 11 — Valuation (DEFERRED)
[DEFERRED — reference only; not implemented in the first fundamental MVP] P/E, forward P/E where source exists, P/B, EV/EBITDA, EV/Sales, PEG and free-cash-flow yield as appropriate.

Compare with the company’s own historical range and relevant peer set.

Assess whether valuation is supported by durable growth, profitability and balance-sheet quality.

Do not apply one multiple to all sectors; banks, insurers, asset-heavy cyclicals and high-growth companies require different lenses.


### 10.12 Cross-branch evaluator and final decision composition (MVP evaluator; not an independent branch)
Compose outputs only from enabled MVP modules (Branch 1, 2, 3, 4 and 6), dataset-family readiness and explicit blocking data-quality flags. Do not compute a stand-alone Branch 12 metric module in V1.

Apply only separately approved hard gates that already exist in the V1 technical/universe configuration; broader liquidity and valuation models remain deferred until their rulebooks are approved.

Propagate missing/invalid source data, unresolved corporate actions and reconciliation conflicts as Needs Review or Insufficient Data; never convert them into a pass.

The evaluator is a composition layer over enabled module results. Mandatory gates are explicit, versioned configuration; weighted summaries may be added only after approval and must never hide a blocking failure.


### 10.13 Fundamental verdict semantics

| Verdict | Meaning |
| --- | --- |
| Meets benchmarks | All configured mandatory checks pass; no unresolved blocking risk; data readiness meets required scope. |
| Needs review | Mixed evidence, source conflict, material warning, unclear accounting item or human judgement required. |
| Fails benchmarks | One or more configured mandatory gates fail. |
| Insufficient data | Required metric/period/source is unavailable or unvalidated; missing is not treated as a pass. |

The final label “Potential Trade Candidate” requires an approved and still-valid VCP or Pole & Flag setup, dataset-family readiness for all required inputs, and all configured mandatory gates in the approved fundamental rulebook to pass. Rulebooks are YAML/JSON data files with schema validation, content hashes and immutable versions. If fundamental thresholds are not yet approved, calculations may be displayed as research-only, but the verdict must be needs_rulebook and must not emit Potential Trade Candidate. No thresholds or weights may be invented or hardcoded.


### 10.14 Workshop-derived earnings-report quality checklist
The workshop’s page 15 describes a “really great” earnings report using seven checks. These should be represented as evidence fields, not as a single sentiment label:

1. Actual results exceed analyst consensus; a result above the highest estimate is an even stronger surprise (consensus coverage/quality must be recorded).

2. Management raises guidance for the upcoming quarter and fiscal year materially.

3. Stock reacts positively and resists meaningful profit-taking over following days/weeks.

4. Analysts promptly raise estimates; the workshop cites a >5% change from 30 days earlier as meaningful.

5. Revenue exceeds consensus (preferably the highest estimate) and is revised upward.

6. Earnings quality comes from increased sales rather than one-off/non-operating income; cost cuts/productivity effects are evaluated for sustainability.

7. ROE is compared with industry peers; the workshop cites 15–17% as a general reference for many stocks, not a sector-neutral rule.


### 10.15 Workshop wording to resolve

| “Code 3 stocks”<br>The supplied workshop page 18 contains the phrase “Look for Code 3 stocks”. The intended meaning is not clear from the printed slide. Do not operationalise this phrase until the user clarifies it. |
| --- |


## 11. CONFERENCE-CALL AND MANAGEMENT GUIDANCE INTELLIGENCE
Management intelligence workflow: claims are tracked over time and compared with subsequent published outcomes.

This is more than positive/negative sentiment. The system should distinguish management tone from factual operating evidence and compare statements with later company disclosures.


### 11.1 Data ingestion and transcript structure
Capture the original transcript/audio/video URL, publication date, company, quarter, financial year and source-document hash.

Separate prepared remarks from analyst Q&A. Preserve speaker names/roles, timestamps or page/paragraph locations.

If only audio exists and a permitted transcription workflow is used, preserve original audio and label generated transcript confidence/verification status.

Segment transcript into speaker turns and paragraphs; map each segment to one or more topics.


### 11.2 Topic dimensions

| Topic | What the engine extracts |
| --- | --- |
| Demand / revenue | Demand direction, order inflow, volume, price/mix, customer commentary, cancellations and seasonality. |
| Margins / costs | Input costs, pricing power, utilization, product mix, wage/energy/freight costs, margin targets. |
| Order book / execution | Order book value, delivery schedule, cancellation, conversion, backlog age and execution risks. |
| Capacity / capex | Planned versus commissioned capacity, spend, timeline, utilization, payback assumptions. |
| Competition | Market share, competitive pricing, customer loss/win, technology/substitute pressure. |
| Guidance / outlook | Revenue/EPS/margin/order/capex targets, time horizon, assumptions and changes. |
| Debt / cash flow | Borrowing, repayment, working capital, cash conversion, funding and liquidity comments. |
| Governance / risks | Litigation, regulation, related-party matters, auditor/management changes and risk disclosures. |
| Management tone | Confidence, caution, uncertainty, emphasis and changes versus prior calls; tone is not a fact. |
| Analyst challenge | Question topic, directness of answer, evidence offered, unresolved questions and repeated concerns. |


### 11.3 Guidance ledger
Every material forward-looking statement should become a structured claim with a traceable source. Store speaker, exact passage, topic, metric, target value/range, unit, baseline period, target period/deadline, assumptions, confidence of extraction and whether guidance is new/maintained/raised/reduced/withdrawn. Do not display a management-guidance reliability score until the company has at least 8 resolved comparable claims spanning at least 6 distinct quarters; before that, display `insufficient_history` and show the claims without a reliability rating.


| Guidance status | Definition |
| --- | --- |
| Open | Claim exists but target period has not yet elapsed. |
| Met | Subsequent reported actual meets the defined target under the stated measurement basis. |
| Partially met | Some components met; others missed, or range outcome is partial. |
| Missed | Subsequent actual falls outside the target under pre-defined tolerance. |
| Revised | Management updates the target before the original target period ends. |
| Withdrawn / not comparable | Guidance withdrawn or measurement cannot be compared; preserve reason. |


### 11.4 Analytical controls
Do not use a single global sentiment score as the company verdict. Show topic-level positive/negative/uncertain tone and its supporting passage.

Compare current statements with previous calls and subsequent reported results. Detect changed wording, numerical target changes and unresolved contradictions.

A management statement such as “profit will grow next year” is a forward-looking claim, not confirmed growth. The system must examine current revenue, margins, cash conversion, capacity, order flow and assumptions.

Analyse Q&A separately: identify what analysts repeatedly challenge, whether answers are specific, and whether management provides evidence or a measurable timeline.

LLM outputs are candidate interpretations. Numerical claims, financial values and company facts must be checked against source text and structured financial records.

Store exact source passages, speaker, page/timestamp, model/version, extraction confidence and reviewer corrections.


### 11.5 Model stack (proposed, not frozen)
A hybrid approach is preferred: financial-domain sentiment model/dictionary for classification, deterministic parsers for numeric values and dates, and an LLM for structured claim extraction and cross-quarter synthesis. FinBERT and Loughran–McDonald are candidate research references; model selection, licence suitability, Indian-company transcript performance and evaluation set must be validated before adoption.


## 12. POTENTIAL TRADE CANDIDATES AND SHORT-HORIZON OUTCOME RESEARCH
End goal: surface companies with an approved VCP or Pole & Flag (Bull Flag) setup and the strongest qualifying fundamentals that appear close to a breakout, with a research objective of a possible +8% to +10% or greater upside move over the next one, two or three trading sessions. Fundamental strength and technical proximity alone do not establish this outcome. The platform must test comparable historical setups and report calibrated evidence, uncertainty and downside risk; it must never promise a return.


### 12.1 Candidate qualification
Technical: at least one approved VCP or Pole & Flag (Bull Flag) detection has been accepted by the user, remains valid under the current rulebook/data, and has a pre-breakout readiness state suitable for review (forming or near pivot; a triggered or extended setup is labelled separately).

Fundamental: required source data is ready and configured mandatory benchmark gates pass.

Risk: no blocking data-quality, accounting/governance or liquidity rule remains unresolved.

Research: company report exposes why it passed and what evidence/risk remains.


### V1 uses daily bars only. It evaluates +8%, +10% and any higher configured target over 1, 2 and 3 trading sessions from a precisely defined point-in-time entry. V1 reports horizon returns, target-touch frequency, MFE, MAE, time-to-target at daily resolution, gap behaviour, liquidity/slippage, costs and market/sector regime. V1 does NOT compute or display target-before-stop because daily OHLC cannot reliably establish intraday event ordering. If both a target and adverse threshold occur within the same daily candle, mark the path `intraday_order_unknown`; do not infer which happened first. Target-before-stop is deferred until a validated intraday data source and ordering test are available.

### 12.2 Historical outcome metrics

| Metric | Definition / use |
| --- | --- |
| 1 / 2 / 3-session return | Return measured from an explicitly defined entry timestamp/price to each horizon. |
| Target touch frequency | Fraction of comparable historical setups that touch +8%, +10% or a higher user-configured target within 1, 2 or 3 trading sessions. |
| Target-before-stop (DEFERRED in V1) | Not computed or displayed from daily bars. Requires validated intraday candles and an explicit event-ordering method. V1 retains horizon returns, target-touch, MAE and MFE only. |
| MAE / MFE | Maximum adverse and favourable excursion after the decision point. |
| Gap / liquidity / slippage | Opening gap, tradable volume, spread and realistic transaction-cost assumptions. |
| Market regime | NIFTY/sector trend, volatility regime and breadth at the decision time. |
| Sample size and confidence | Number of comparable historical examples; confidence interval and out-of-sample performance. |


### 12.3 Backtest integrity
Use point-in-time company universe and point-in-time financial publication dates. Do not include reports before they were actually public.

Use historical instrument/listing/delisting records to reduce survivorship bias.

Use only closed candles and the information available at the historical decision time.

No look-ahead from future swing confirmation, future revised filings or post-event corporate action knowledge not yet available.

Keep raw tradable price series for execution/outcome simulation and adjusted series for structural pattern continuity, with event-aware treatment.

Use walk-forward or time-ordered out-of-sample validation; do not randomly split future and past observations.

Include transaction costs, slippage, price bands, liquidity constraints, gaps and ambiguous target/stop ordering.


| Language on the website / Use “Potential Trade Candidate” or “Historical outcome profile”. State the +8% to +10% or greater objective as a research target, not a prediction. Do not say “will spike” or “guaranteed return”, and never present an unvalidated percentage as a probability. |
| --- |


## 13. COMPANY RESEARCH WORKSPACE
Company Research is the comprehensive company-level view reached from Screener results, Approval Queue, Fundamental Evaluation or Potential Trade Candidates. It consolidates financial analysis, documents and technical evidence in one place.


| Section | Key data and functions |
| --- | --- |
| Company header | Name, ISIN, exchange symbols, sector, listing status, latest verified price/date and separate dataset-family readiness badges; do not show one authoritative company readiness scalar. |
| Overview | Business description, category classification, segments, products, industry structure, growth drivers and risk summary. |
| Technical Setup | All detected patterns, latest approved/rejected decisions, chart with annotations, feature evidence, pivot/invalidation, data date. |
| P&L | Annual and quarterly income statement, revenue, operating profit, PAT, EPS when sourced, margins and YoY/sequence analysis. |
| Balance Sheet | Assets, liabilities, equity, debt, working capital, current/non-current structure and contingencies where disclosed. |
| Cash Flow | Operating/investing/financing cash flows, capex, cash conversion, free cash flow calculations and source facts. |
| Ratios | Source-reported key ratios plus separately calculated ratios with formulas, period, accounting basis and peer context. |
| Ownership | Promoter, FII/FPI, DII, MF and public shareholding by quarter; pledge and significant changes where data is available. |
| Documents & Calls | Original reports, investor presentations, transcripts, AI summaries, guidance ledger and source links. |
| Announcements | Result filings, corporate actions, orders, capex, acquisitions, management changes and regulatory disclosures. |

Each financial table must show currency/unit, period end, filing date, accounting basis, audited/unaudited status, source, source revision and retrieval time. Calculated ratios must display the formula and input provenance.


## 14. BACKEND API AND INTERNAL EVENT CONTRACTS
The UI communicates only with the Sirius Capital API. External source adapters are called by backend jobs, not from the browser. The following route families are proposed boundaries; exact endpoint naming can be finalized in the implementation prompt.


| Route family | Example operations |
| --- | --- |
| Dashboard | GET /api/v1/dashboard/summary; GET /api/v1/dashboard/market-overview |
| Screener | POST /api/v1/scans/{pattern}/run; GET /api/v1/scans/{scan_id}; GET /api/v1/scans/{scan_id}/results |
| Pattern detail | GET /api/v1/detections/{detection_id}; GET /api/v1/companies/{company_id}/technical-setup |
| Approval | GET /api/v1/approval-queue; POST /api/v1/approval-queue/approve; POST /api/v1/approval-queue/bulk-approve; POST /api/v1/approval-queue/reject |
| Fundamentals | POST /api/v1/fundamental-evaluations/run; GET /api/v1/fundamental-evaluations; GET /api/v1/fundamental-evaluations/{company_id} |
| Company Research | GET /api/v1/companies/{company_id}; GET /api/v1/companies/{company_id}/financials; GET /api/v1/companies/{company_id}/documents; GET /api/v1/companies/{company_id}/calls |
| Data Centre | GET /api/v1/data-centre/sources; GET /api/v1/data-centre/jobs; GET /api/v1/data-centre/quality; GET /api/v1/data-centre/readiness |
| Settings | GET/PUT /api/v1/settings/universe; GET/PUT /api/v1/settings/rulebooks; PUT /api/v1/settings/credentials/{source} (write-only secret); POST /api/v1/settings/credentials/{source}/test (returns status/last_tested only). Credential values are never returned. |


### 14.1 Job/result envelope
Every source job uses a shared envelope: job_id, idempotency_key, source_id, adapter_family, company_id/ISIN/instrument_id, requested scope (date range or document query), priority, attempt count, status, error class, timestamps, and immutable output-object references. Adapter-specific request/response schemas remain separate.


### 14.2 Key internal events
InstrumentMasterRefreshed

MarketCandlesFetched

CorporateActionsFetched

RawObjectStored

AdjustedSeriesBuilt

DataQualityCheckCompleted

CompanyReadinessUpdated

PatternScanCompleted

PatternDetectionCreated

ApprovalBatchCommitted

FundamentalResearchRequested

FinancialFactsParsed

ConferenceCallProcessed

FundamentalEvaluationCompleted

PotentialCandidateQualified

Events should be emitted after durable state changes and consumed idempotently. A replay must not duplicate candidate approvals, financial facts or research jobs.


## 15. SECURITY, RELIABILITY AND OBSERVABILITY

### 15.1 Security and access
Upstox access token remains server-side in a secret/environment store. No token appears in JS bundles, API responses, screenshots or logs.

Separate user-facing settings from secret values; show only configured/not-configured/last-tested status.

Validate all imported files by format, size, type and parser sandbox limits. Retain source hashes.

Audit manual approvals, bulk approvals, rulebook changes, source configuration and retries.

V1 is explicitly single-user, localhost-only and unauthenticated; bind the API to 127.0.0.1 and do not expose it on a LAN or public interface. Audit pre-auth actions with the fixed actor_id `local-single-user`. Introduce authentication and user identities in Phase 6 before any remote/network exposure; approvals after that gate must record the authenticated actor.


### 15.2 Observability

| Metric family | Examples |
| --- | --- |
| Ingestion | Jobs queued/completed/failed; records by source; bytes downloaded; parse success; retries. |
| Rate and latency | Requests per API/user/source window; 429 counts; p50/p95 latency; source response size. |
| Block/error | 403 challenge/IP/ASN/unclassified; 401; 429; 5xx; parser schema drift; circuit breaker state. |
| Data quality | Missing periods; stale candles; duplicate keys; OHLC violations; action review count; reconciliation conflicts. |
| Analysis | Scanned instruments; detections per pattern; unique candidates; approval rate; evaluation pass/review/fail counts. |
| Research NLP | Transcripts processed; claim extraction confidence; missing quarters; guidance claims open/met/missed. |


### 15.3 Retention and lineage
Content-addressed raw objects are immutable; parsed outputs reference exact raw hash and parser version.

Raw HTML snapshots have separate configurable TTL; original filings/documents and derived artifacts use explicit retention policy.

All derived analysis records retain input object/series hashes and rule/model versions so the result can be recomputed.

Attribution is retained from acquisition to UI display; source terms govern any republication or external redistribution.


## 16. DELIVERY PHASES AND GO / NO-GO GATES

### 16.1 Phase 0 build scope — hard cut line
The only implementation prompt authorized from this document is Phase 0: one company (Reliance Industries, NSE, ISIN INE002A01018), one MarketDataAdapter (Upstox), and one bounded daily-history window from 2023-07-21 through a run-time to_date. The start date is deliberately after the 2023-07-20 Reliance–JFSL demerger record date; do not widen the Phase 0 window. Compute to_date as the last weekday (Monday-Friday) strictly before the current run date in Asia/Kolkata. This heuristic does not know exchange holidays: store requested_to_date and latest_returned_candle_date separately and retain calendar_unverified where the exchange calendar is not verified.

Phase 0 creates only the eight Stage 0 tables in Section 6.1: companies, instruments, collection_jobs, fetch_events, market_candles_raw, corporate_actions, market_candles_adjusted and company_dataset_readiness. It uses the existing local content-addressed write-once object-store interface. After validation, it must create or upsert family-scoped readiness rows for market_candles_raw, corporate_actions and market_candles_adjusted; each state is derived from observed records and validation results, and missing_periods is calculated from the Phase 0 requirement policy (never manually entered). It implements no FilingAdapter, financial_facts, source_documents, Screener/MarketSmith integration, pattern detector, fundamental engine, conference-call analysis, full website UI or universe-scale job.

The vertical slice is instrument resolution → daily candle retrieval → corporate-action retrieval → immutable raw write → versioned adjusted-series build → validation report → family-scoped readiness write. Required Phase 0 invariants are: no unexplained non-event adjusted daily return beyond approximately 35%; adjusted-volume ratio equals the inverse price-adjustment factor (share multiplier); byte-identical replay from the same raw bytes, action events and policy version; and explicit corporate_actions_applied linkage. Implied market-cap continuity using dated shares outstanding is expected to be not_verifiable in Phase 0 because dated share-count inputs are not in scope; this one invariant is explicitly non-blocking for the Phase 0 exit gate and must not be guessed or represented as passed. Cash dividends are recorded but non-adjusting for split_bonus_adjusted and never block it. Unresolved split, bonus, rights or demerger events do block publication of a verified adjusted series.

Exit gate: a live authenticated Upstox response is stored, the instrument resolves unambiguously to the stated ISIN/listing, all applicable Phase 0 invariants pass, the market-cap continuity invariant is explicitly recorded as not_verifiable and non-blocking, the adjustment replay is byte-identical, the three required dataset-family readiness rows are written from validation output, and a rerun is idempotent. No later phase begins until the user reviews the validation report and explicitly approves progression. All other sections and phases in this document are reference architecture only and are excluded from the Phase 0 coding prompt.


| Phase | Build scope | Exit gate |
| --- | --- | --- |
| 0. Stage 0 market-data vertical slice | One company only: Reliance Industries (NSE, INE002A01018); one MarketDataAdapter (Upstox); daily candles from 2023-07-21 through a run-time to_date computed as the last weekday strictly before the run date in Asia/Kolkata. Store requested_to_date and latest_returned_candle_date separately; calendar_unverified remains visible because this is not an exchange-holiday calendar. Instrument resolution → candles → corporate actions → immutable raw write → policy-versioned adjusted series → validation report → readiness writes for market_candles_raw, corporate_actions and market_candles_adjusted. Exactly the eight Stage 0 tables in Section 6.1. No FilingAdapter or downstream analysis. | Live Upstox response saved; ISIN/listing resolved; applicable price/volume/replay/event-linkage invariants pass; cash dividends recorded and treated as non-adjusting; unresolved split/bonus/rights/demerger events block publication. Market-cap continuity is expected not_verifiable and is non-blocking in Phase 0 because dated shares outstanding are outside the schema. Three dataset-family readiness rows are written from validation results; byte-identical replay and idempotent rerun pass. User explicitly approves before Phase 1. |
| 1. Filing vertical slice | One real NSE or BSE filing: discovery → immutable download → XBRL/CSV/PDF parse → financial-fact validation. | FilingAdapter contract tested independently from MarketDataAdapter. |
| 2. Generalized ingestion core | Adapter registry, PostgreSQL scheduler, rate windows, retries, circuit breakers, idempotency, observability. | Jobs resume safely and duplicate runs do not duplicate facts/documents. |
| 3. Company data readiness | Period completeness, revisions, source reconciliation, statement basis, document inventory, company readiness. | Readiness states are deterministic and missing_periods is derived. |
| 4. Universe-scale market data | Refresh company/instrument universe; collect daily candles; scale 20 → 100 → 500 → full eligible universe. | Coverage and freshness targets met; unmapped instruments reported, not silently omitted. |
| 5. Technical detection | Shared feature engine and two detectors (VCP and Pole & Flag). If user rulebooks are not supplied by Phase 5 start, create YAML/JSON `rulebook v0-unapproved` using only explicit printed workshop rules/thresholds. Missing or unspecified thresholds remain unconfigured; do not invent values. Detections are labelled experimental and cannot qualify as Potential Trade Candidates until an approved rulebook version is supplied. | Rulebook files are content-hashed and immutable; the labelled-chart benchmark, no-look-ahead tests and explainable outputs pass. Experimental v0-unapproved results remain clearly labelled and cannot emit production qualification. |
| 6. Approval Queue | Introduce authentication and authenticated actor identity before any remote exposure; then implement manual, selected and approve-all batch operations, audit and idempotency. | Auth is in place before non-local use; batch snapshot and excluded-ID persistence are tested; large batch can be approved/resumed with correct unique-company count. |
| 7. Fundamental evaluation | First fundamental MVP only: Branch 1 company classification + Branch 2 revenue growth + Branch 3 earnings/EPS + Branch 4 profitability/returns + Branch 6 cash-flow/earnings-quality calculations, composed by one evaluator. Branches 5, 7, 8, 9, 10 and 11 are deferred. No qualified verdict until an approved YAML/JSON threshold rulebook exists. | Metric-level results, family-specific readiness, no false pass on missing data; threshold file is hashed/versioned; reviewer spot-check passes. Deferred branches are absent from the MVP implementation. |
| 8. Company Research / call intelligence | Document pack, transcript processing, topic analysis and guidance tracking. Guidance reliability UI remains `insufficient_history` until at least 8 resolved comparable claims across at least 6 distinct quarters. | Every conclusion traces to exact source passage and later outcome; reliability score is hidden below the minimum history floor. |
| 9. Outcome research | Point-in-time backtest, daily-bar 1–3 session horizon returns, target-touch, MFE/MAE, risk and out-of-sample studies. Target-before-stop is excluded until validated intraday data is available. | No look-ahead/survivorship leakage; execution/entry price is asserted to come from raw tradable candles; costs, sample size and uncertainty are disclosed. |


## 17. ACCEPTANCE CRITERIA AND TEST MATRIX

### 17.1 Data acquisition
Given a valid ISIN/instrument key, instrument resolution returns exactly the intended company/exchange listing or a clear ambiguity state.

Instrument-master refresh is idempotent and preserves historical instrument mappings.

Daily candle retrieval is date-bounded, typed, chronologically normalized and raw-payload backed.

Corporate-action events are captured by ISIN, have explicit event dates/ratios/source identity and are classified by adjustment policy. Cash dividends are retained as non-adjusting events for split_bonus_adjusted and do not block publication. Only unresolved split, bonus, rights and demerger events block adjusted-series verification.

Raw object writes are content-addressed and write-once; duplicate fetch produces the same object reference when bytes match.

Phase 0 readiness: after adjustment validation, the run writes company_dataset_readiness records for market_candles_raw, corporate_actions and market_candles_adjusted; state is computed from validation and missing_periods is derived from the requirement policy.

Phase 0 date selection: to_date is the last weekday strictly before the run date in Asia/Kolkata; requested_to_date and latest_returned_candle_date are stored separately, and unverified holidays remain calendar_unverified.

Phase 0 market-cap continuity: the invariant is explicitly not_verifiable and non-blocking because dated shares outstanding are not available in the Stage 0 schema; no proxy estimate may be labelled as a pass.

Adjusted-series invariants and byte-identical replay pass.


### 17.2 Filing and financial data
One real NSE or BSE XBRL/CSV/PDF filing is discovered, downloaded, hashed, parsed and reconciled end to end.

Financial facts preserve raw label, unit, period, filing date, ingested_at, standalone/consolidated basis and revision.

A revised filing creates a new version and leaves the previous fact accessible.

Different sources with different values create reconciliation issues; no silent overwrite.

Company readiness computes missing periods from the required-period policy and observed records.


### 17.3 Technical detection
Detector output can be reproduced from the same input-series hash and rulebook version.

No pattern is detected from a candle series that fails its required data-quality gate.

The system stores why a candidate matched and chart geometry for human review.

Historical replay does not use future candles or future-confirmed swing points.

Multiple pattern matches for one company create one unique queue item with multiple detection references.


### 17.4 Approval and fundamental evaluation
Manual approval, selected approval and Approve All require correct scope and write an audit record.

Bulk confirmation count is bound to the exact pending snapshot; retries do not create duplicate jobs.

Fundamental evaluation uses rulebook and sector-template versions and produces metric-level evidence.

Missing metric/period is Insufficient Data or Needs Review, never an implicit pass.

Potential Trade Candidate is only emitted when technical approval, data readiness and all mandatory fundamental gates pass.


### 17.5 Conference-call intelligence
Transcript is tied to company, quarter, publication date, source hash and speaker segments.

Every extracted numeric guidance item contains exact passage, unit, base period and target period.

Current statements are compared to previous calls and subsequent published results.

Sentiment is topic-specific and clearly separated from verified financial performance.

A user can open the original evidence for any material AI-generated finding.


### 17.6 Architecture correction acceptance tests
Readiness: one company can be market-ready and financial-incomplete simultaneously; readiness records are keyed by company_id + dataset_family; company-level UI state is a projection; missing_periods is recomputed from a versioned requirement policy.

Adjusted data: raw and adjusted candle tables are separate; adjusted uniqueness includes policy_version and raw-series hash; policy changes create new rows/series and never overwrite prior outputs.

Reliance Phase 0 range begins 2023-07-21; the request window does not include the 2023-07-20 JFSL demerger record date.

403 classification: MarketDataAdapter and FilingAdapter use family-specific classification; fetch_events persists classification_evidence sufficient to reproduce the classification without storing secrets.

Rulebooks: technical and fundamental YAML/JSON files are schema-validated, content-hashed, immutable once referenced, and their IDs/versions/hashes are persisted with detections/evaluations.

Fundamental MVP: only Branch 1, 2, 3, 4 and 6 plus the composition evaluator are implemented; branches 5, 7, 8, 9, 10 and 11 are not present in the MVP execution path.

Technical fallback: absent user rules produce a clearly labelled rulebook v0-unapproved from explicit workshop material only; unconfigured thresholds are not invented and experimental results cannot qualify a Potential Trade Candidate.

Daily-bar outcomes: V1 does not compute target-before-stop; it reports horizon return, target-touch, MAE and MFE, and labels same-bar path ambiguity without guessing event order.

Credentials: PUT /api/v1/settings/credentials/{source} accepts write-only secrets and POST /api/v1/settings/credentials/{source}/test reports test status without returning or logging the secret.

Authentication: V1 binds only to localhost and is unauthenticated; Phase 6 must add authentication before remote exposure and must attach the authenticated actor to approval decisions.

Approval snapshot: additions after the snapshot are excluded; included and excluded IDs are persisted on the batch; retries do not change the original snapshot.

Compute: daily scans only recompute the new closed candle and affected tail window; full-history recomputation occurs only for controlled version/correction rebuilds.

XBRL idempotency: concept QName + contextRef + unitRef + dimensions + filing/revision identity define fact identity; changing a display label alone does not create a duplicate fact.

Guidance history: no guidance-reliability score is shown before at least 8 resolved comparable claims across 6 distinct quarters.

Backtest entry: an automated assertion proves that simulated entry/exit prices are drawn from raw tradable candles available at the decision time, never from adjusted structural candles or future revised inputs.


## 18. OPEN DECISIONS AND EXPLICIT EXCLUSIONS
This section prevents the coding agent from silently filling gaps. These items should be decided or accepted as explicit defaults before their implementation phase begins.


| Open item | Why it matters | Required decision |
| --- | --- | --- |
| Eligible universe | NSE only first vs NSE+BSE; active equity types; market-cap/liquidity thresholds; exclude SME/ETF/REIT? | Freeze initial universe definition and exclusions. |
| Technical rulebooks | Exact VCP contraction/trend/volume/pivot/invalidation rules and Pole & Flag impulse/flag/retracement/volume/pivot/invalidation rules. | User supplies and approves VCP and Pole & Flag rules plus positive and negative chart examples. IPO Base remains deferred. |
| Fundamental branch thresholds | Exact formulas and thresholds for MVP metrics in Branch 2 (revenue), Branch 3 (earnings/EPS), Branch 4 (profitability/returns) and Branch 6 (cash flow/earnings quality) remain pending. Sector treatment and mandatory/soft status also require approval. Branches 5, 7, 8, 9, 10 and 11 are deferred. | Approve per-metric formula, threshold type/value, period, accounting basis, mandatory/soft status and sector exception for MVP modules only. The cross-branch evaluator composes these results; it is not a separate metric branch. |
| Workshop “Code 3 stocks” | The workshop page 18 contains the phrase “Look for Code 3 stocks”, but the printed material does not define what “Code 3” means. Implementing an assumed interpretation would add an unapproved screening rule. | User clarifies what “Code 3” means before it is operationalised. Until then, exclude it from the rulebooks and implementation. |
| Upstox Fundamentals API coverage | Documented suite exists but actual access, response depth, historical periods and field coverage require pilot. | Run the Reliance/company sample endpoint matrix; compare to official filings. |
| FilingAdapter | NSE/BSE page capability does not prove automated interface/parse completeness. | Pass one real filing per chosen exchange/source before freezing adapter. |
| Conference-call source coverage | Not every company provides equivalent transcript/audio history. | Set acceptable source coverage and missing-document policy. |
| Consensus/analyst estimates | The workshop’s surprise/revision checks require a reliable source for consensus/highest estimate. | Choose a licensed/available estimates source or mark these checks unavailable. |
| Scoring and weights | A single score can conceal critical failures. | Decide whether to use scorecards after hard gates; do not create weights without approval. |
| Data republication scope | Internal storage and public display/redistribution are separate decisions. | Confirm whether V1 is personal/internal only or will expose source-derived data publicly. |
| Outcome research target | The +8% to +10% or greater objective within 1–3 trading sessions is not a proven expectancy. | Freeze entry timestamp, +8%/+10% and higher target logic, stop path, costs, sample-size requirements and out-of-sample calibration criteria. |
| Readiness scope | Technical and fundamental consumers require different readiness answers. | Resolved in V3.2: company_dataset_readiness keyed by company_id + dataset_family; company summary is a projection; missing_periods is derived. |
| Adjusted series policy version | A policy change must not collide with or overwrite prior adjusted outputs. | Resolved in V3.2: separate raw/adjusted candle tables; adjusted uniqueness includes policy_version and raw-series hash. |
| Phase 0 Reliance window | The Reliance–JFSL demerger record date was 2023-07-20 and unresolved demergers block adjusted publication. | Resolved in V3.2: Phase 0 from_date is 2023-07-21; do not widen the window. |
| Adapter-family error classification | A JS challenge is a FilingAdapter/browser class, not an ordinary Upstox JSON API class. | Resolved in V3.2: per-family classifier and fetch_events.classification_evidence. |
| Outcome ordering granularity | Daily OHLC cannot establish target-before-stop ordering within the same session. | Resolved in V3.2: target-before-stop deferred; V1 reports horizon returns, target-touch, MAE and MFE only. |
| Credential and authentication boundary | Credentials need controlled setting/testing; approvals eventually need an actor identity. | Resolved in V3.2: write-only credential PUT/test POST; V1 localhost-only unauthenticated; auth before remote exposure in Phase 6. |
| Guidance reliability history floor | Four quarters can leave too few resolved claims for a reliable management score. | Resolved in V3.2: require at least 8 resolved comparable claims across at least 6 quarters; otherwise insufficient_history. |
| Incremental compute and point-in-time execution | Full-history daily recomputation is wasteful; adjusted prices must not leak into executable backtest prices. | Resolved in V3.2: update affected tail only; acceptance test binds entry/exit to raw tradable candles. |


### 18.1 Exclusions for the coding-agent prompt
Do not add extra pattern types or scanner categories.

Do not reintroduce standalone Chart Workspace.

Do not create a separate Financial Analysis page.

Do not create Redis, microservices or a vector database without an approved reason.

Do not use Screener/MarketSmith automated crawlers as critical dependencies.

Do not invent missing thresholds or silently change a pattern rulebook.

Do not execute broker orders, auto-trade or claim guaranteed returns.

Do not use future information in scan/research/backtest outputs.


### 18.2 Implementation cut line
Although the architecture records future phases for context, the next coding-agent prompt is authorized to implement Phase 0 only, as defined in Section 16.1. The prompt must not create tickets or code for later phases. Phase 0 exit evidence and explicit user approval are required before scope expands.


## 19. SOURCE REGISTER AND TRACEABILITY

### 19.1 User-supplied strategy source
VCP Workshop with watermark, 46 pages. The architecture preserves the workshop’s printed framework and page organization. Red pen markings visible in the supplied copy are not treated as binding rule changes; only printed slide content is used unless the user confirms the annotations.


| Workshop pages | Architecture use |
| --- | --- |
| 3–4 | Five key areas; company categories: market leader, top competitors, institutional favourites and turnaround situations. |
| 6–7 | Good versus bad business attributes; how a company can grow earnings through units/sales, prices and costs/margins. |
| 8–11 | Earnings maturity cycle, earnings surprise, “never trust story/numbers unless confirmed by price action”, quarterly acceleration and estimate review. |
| 14–16 | Breakout year, quality of earnings report, consensus surprise, guidance, price reaction, estimate revisions, revenue surprise, quality earnings and ROE peer comparison. |
| 17–18 | Profit margins; three fundamental priorities—earnings, sales and margins; growth versus 3–5-year baseline; warnings on deceleration/margins/tax. |
| 19–22 | Long-term trend, current price action, low-risk entry, market corrections, 52-week context, consolidation and supply-demand dynamics. |
| 24–28 | VCP template, pivot points, bullish confirmations including follow-through buying, more up days/good closes and volume behaviour. |
| 29–32 | Post-entry expectations, bearish violations and sell alerts. |
| 33–46 | Risk management, risk/reward, loss mathematics, position management, selling discipline and feedback-loop/trading review. |


### 19.2 Current official source documentation checked for this architecture

| Reference | URL | Why included |
| --- | --- | --- |
| Upstox Instruments | https://upstox.com/developer/api-documentation/instruments/ | BOD JSON instruments, use instrument_key, instrument files refresh around 6 AM. |
| Upstox Historical Candle V3 | https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/ | Daily history from January 2000; max one-decade daily retrieval window; candle structure. |
| Upstox Corporate Actions | https://upstox.com/developer/api-documentation/get-corporate-actions/ | Corporate action events by ISIN: dividend, bonus, split, rights and event details. |
| Upstox Rate Limits | https://upstox.com/developer/api-documentation/rate-limiting/ | Standard API per-user/per-API request limits, including 2,000 per 30 minutes. |
| Upstox Company Fundamentals API launch | https://upstox.com/developer/api-documentation/announcements/company-fundamentals-api/ | Announcement effective 11 May 2026; eight fundamentals endpoints. |
| Upstox Balance Sheet | https://upstox.com/developer/api-documentation/get-balance-sheet/ | Standalone/consolidated and optional full line-item statement. |
| Upstox Cash Flow | https://upstox.com/developer/api-documentation/get-cash-flow/ | Operating/investing/financing cash flow and optional full statement. |
| Upstox Income Statement | https://upstox.com/developer/api-documentation/get-income-statement/ | Quarterly/yearly P&L, standalone/consolidated and optional full statement. |
| Upstox Share Holdings | https://upstox.com/developer/api-documentation/get-share-holdings/ | Quarterly promoter, FII, DII, public/other ownership history. |
| Upstox Key Ratios | https://upstox.com/developer/api-documentation/get-key-ratios/ | P/E, P/B, ROA, ROE, ROCE, EV/EBITDA and sector values. |
| Upstox Competitors | https://upstox.com/developer/api-documentation/get-competitors/ | Competitor profiles, sectors and identifiers. |
| NSE Integrated Filing Financials | https://www.nseindia.com/companies-listing/corporate-integrated-filing | Visible filing metadata includes period, original/revised, audited, basis, broadcast/revised dates and XBRL/download links. |
| BSE Integrated Filing–Financial | https://www.bseindia.com/ | BSE circular states XBRL utility for Integrated Filing–Financial; validate an actual sample in the adapter. |
| Screener export support | https://support.screener.in/article/28-export-screen-results | Screener states it does not provide APIs; screen export is CSV and Premium feature. |
| MarketSmith legal agreement | https://tradesmart.marketsmithindia.com/mstool/legalagreement.jsp | Source-specific usage terms; MarketSmith not an automated crawler dependency in V1. |

External documentation was checked on 17 November 2026 for the purposes of this architecture draft. Endpoint availability, entitlement, request limits, response schemas and source terms should be re-verified in the coding phase before implementation.


### 19.3 Architecture decision summary

| Product navigation | Six sections confirmed: Dashboard, Screener, Approval Queue, Fundamental Evaluation, Company Research, Data Centre. Product name is SIRIUS CAPITAL. |
| --- | --- |
| Product navigation | Six sections confirmed: Dashboard, Screener, Approval Queue, Fundamental Evaluation, Company Research, Data Centre. |
| Chart Workspace | Removed; charts embedded in pattern details and Company Research Technical Setup. |
| Financial Analysis | Merged into Company Research. |
| Technical detectors | VCP and Pole & Flag (Bull Flag) only; automatic scan; exact rules pending. IPO Base is deferred. |
| Approval | Manual, approve selected, approve all pending; no order placement. |
| Adapter families | MarketDataAdapter and FilingAdapter with shared job/result envelope only. |
| Infrastructure | FastAPI modular monolith, PostgreSQL, local content-addressed object store, PostgreSQL job queue; Redis deferred. |
| Data integrity | Raw immutable, revised facts versioned, missing periods derived, corporate actions linked and reproducible. |
| Fundamental | Branch 1 accepted; first metric MVP is Branches 2, 3, 4 and 6 plus a cross-branch evaluator. Branches 5, 7, 8, 9, 10 and 11 deferred. Rulebook thresholds remain data files and require approval. |
| Company intelligence | Financials, ownership, documents, calls, guidance tracker and source-grounded interpretation. |
| Trading | No automated orders. End goal: identify fundamentally strong VCP / Pole & Flag candidates with empirically validated potential for +8% to +10% or greater over 1–3 trading sessions; never promise returns. |
| Readiness | company_dataset_readiness per company + dataset_family; company-wide state is a projection; missing_periods is derived. |
| Candles and adjustments | Separate immutable raw and adjusted tables; adjusted keys include policy_version and raw-series hash; corporate_actions_applied is explicit. Cash dividends are recorded but non-adjusting for split_bonus_adjusted; total-return is separate. |
| Phase 0 Reliance window | From 2023-07-21; excludes the JFSL demerger record date. Cash dividends within the window are recorded but non-adjusting. Only unresolved split, bonus, rights or demerger events block publication. |
| Phase 0 invariants | Market-cap continuity is explicitly not_verifiable and non-blocking because dated shares outstanding are outside the Phase 0 schema. Price/volume, replay and event-linkage invariants remain required. |
| V1 outcome metric scope | Daily-bar horizon returns, target-touch, MAE/MFE; target-before-stop deferred until validated intraday data is available. |
| Access boundary | V1 localhost-only unauthenticated; write-only credential PUT/test routes; authentication required before remote exposure in Phase 6. |
| Instrument master | Explicit Upstox BOD JSON gzip routes for NSE, BSE and complete instrument lists are documented in Section 5.3. |
| Fundamentals route examples | Four literal request examples are shown in Section 5.3 with ampersand query separators preserved: balance sheet, cash flow, quarterly income statement and yearly income statement. |
| Phase 0 readiness writes | The vertical slice writes readiness records for market_candles_raw, corporate_actions and market_candles_adjusted after validation. |
| Phase 0 date heuristic | to_date is the last weekday strictly before the run date in Asia/Kolkata; requested and latest returned dates are stored separately; unverified holidays remain calendar_unverified. |
| Code 3 stocks | User clarifies what Code 3 means; the phrase remains excluded from operational rules until clarified. |


## REVIEW CHECKPOINT

| What approval of this mega architecture means / Approval means the product flow, module boundaries, data lineage, analytical responsibilities and staged delivery plan are accepted as the reference baseline. The next coding-agent prompt is limited to the Phase 0 hard cut line in Section 16.1 only. Later phases are reference material and require explicit user approval before implementation. Current technical scope is VCP and Pole & Flag (Bull Flag) only; IPO Base is deferred. Exact numerical technical rules and fundamental thresholds remain versioned data rulebooks and must not be invented. |
| --- |

After this SIRIUS CAPITAL V3.2 document is reviewed and approved, the next artifact is a VS Code coding-agent prompt for Phase 0 only. It must use the one-company Reliance window and one MarketDataAdapter described in Section 16.1, implement only the eight Stage 0 tables, write the three Phase 0 dataset-family readiness rows, run the applicable adjustment invariants and stop at the validation report. Later phases remain reference-only until the user approves progression.
