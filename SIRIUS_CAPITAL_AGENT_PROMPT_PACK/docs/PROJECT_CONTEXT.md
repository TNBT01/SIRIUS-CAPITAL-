# SIRIUS CAPITAL — Persistent Project Context

## Product objective

SIRIUS CAPITAL is an Indian-equity breakout-discovery and company-intelligence platform. It automatically detects VCP and Pole & Flag (Bull Flag) patterns, lets the user approve detected companies for further analysis, evaluates approved companies against a versioned fundamental rulebook, and researches the company and management evidence. Its end objective is to identify strong pre-breakout candidates with an empirically validated possibility of +8% to +10% or more over 1–3 trading sessions. This is a research objective, not a promised return or an uncalibrated probability.

## Confirmed website information architecture

Six main sections:
1. **Dashboard** — market/index context, latest scan activity, approvals, fundamental passes, source health and data warnings.
2. **Screener** — only VCP and Pole & Flag tabs. Results show detection evidence and open an embedded annotated chart; there is no standalone Chart Workspace.
3. **Approval Queue** — approve one, approve selected, Approve All pending, reject/defer with auditable decisions. A company matching both patterns appears once per scan batch with both pattern records attached.
4. **Fundamental Evaluation** — technically approved companies, dataset-family readiness, metric-level results and verdicts. Potential Trade Candidates require technical approval, required readiness and all configured mandatory fundamental gates.
5. **Company Research** — Overview, Technical Setup, Financials (P&L, Balance Sheet, Cash Flow, Ratios), Ownership, Documents & Calls, Announcements.
6. **Data Centre** — source health, requests, instrument master, candle/action coverage, document jobs, parser failures, validation issues and readiness by dataset family.

Visual direction: clean light research interface inspired by the supplied SwingAlgo references; pale neutral background, restrained gold accents, compact financial panels, persistent left navigation and top status area.

## User and system workflow

Market universe → validated market data/readiness → automatic VCP and Pole & Flag detection → unique company candidates → manual/selected/Approve All technical approval → fundamental data acquisition → fundamental evaluation → Potential Trade Candidate list → Company Research and later outcome research.

Bulk approval only authorizes fundamental evaluation; it is not a trading decision. The approval snapshot is authoritative. Companies added after the snapshot are excluded and their IDs/reasons are persisted on the batch.

## Technical scope

- VCP and Pole & Flag (Bull Flag) only. IPO Base is explicitly deferred.
- Daily OHLCV is the primary scan input; weekly data may be derived/retrieved and cross-checked.
- Common derived features may include swing highs/lows, ATR/volatility/range, volume/relative volume, moving averages, relative strength, 52-week range and liquidity.
- Detector modules are architectural components, but exact numerical thresholds are not frozen. Store rulebooks in YAML/JSON, validate and hash them, and persist the referenced rulebook ID/version/hash with every detection.
- If explicit user rulebooks are still absent at the technical-detection phase, use only printed workshop thresholds/rules that are actually explicit in `VCP_WORKSHOP_ORIGINAL_46P.pdf`, label the experimental configuration `v0-unapproved`, leave unspecified thresholds unconfigured, and never use experimental detections to qualify Potential Trade Candidates. Do not infer handwritten/red-pen markings as binding user rules.
- One shared lifecycle enum: `Forming`, `Near Pivot`, `Breakout Triggered`, `Extended / Late`, `Invalidated`.
- Each detection stores company/instrument identity, as-of time, last closed candle date, timeframe, input-series hash, rulebook/version, geometry, measurements, explanation, matched/failed conditions and status.

## Approval queue

- One company row per scan batch, even if it matches multiple patterns.
- Actions: approve one, approve selected, approve all pending, reject/defer.
- Bulk approval binds to an immutable snapshot of unique company IDs, scan scope, patterns, filters and timestamp; later arrivals are excluded and persisted as excluded IDs/reasons.
- Idempotency prevents duplicate decisions and duplicate fundamental jobs. Partial failures resume unfinished jobs only.
- Rejected detections remain in history with reason/optional annotation; the detector never self-modifies from feedback.

## Fundamental intelligence scope

Accepted Branch 1: Business Quality and Company Classification, with one or more evidence-supported categories: market leader, top competitor, institutional favourite, turnaround. These labels are descriptive, not automatic passes.

First metric MVP:
- Branch 2 — Revenue growth: recent 2–3 quarter YoY, sequential/seasonal context, 3–5 year CAGR, segment/geography/product/customer contributions, volume vs price/mix/acquisition/currency where supported, receivables/inventory/cash collection comparison.
- Branch 3 — Earnings/EPS: recent 2–3 quarter EPS/PAT growth, sequential acceleration, current vs 3–5 year baseline, annual trend/breakout year, estimate revisions only from licensed/verified sources, earnings maturity, dilution/exceptional/tax/non-operating effects.
- Branch 4 — Profitability/returns: gross, EBITDA/operating, EBIT and PAT margins; ROE, ROCE, ROA, ROIC; trend and peer percentile; isolate sustainable operating leverage from one-offs. Workshop ROE 15–17% is a broad guide, not a universal sector threshold.
- Branch 6 — Cash flow/earnings quality: OCF vs PAT/EBITDA, FCF and capex, cash conversion, working capital, receivables and inventory, accrual measures, cash taxes vs reported tax, exceptional/non-operating gains.

The cross-branch evaluator composes these outputs. It is not a separate metric branch. Branches 5, 7, 8, 9, 10 and 11 are deferred from the first fundamental MVP. No fundamental pass until approved YAML/JSON threshold rules exist. Missing metrics/periods are never implicit passes. Sector handling must be explicit.

## Conference-call and management intelligence (later phase)

Collect company/quarter/source-hash/publication-date/speaker-linked transcripts and audio where available. Separate prepared remarks from Q&A. Extract topics including demand/revenue, margins/costs, order-book/execution, capacity/capex, competition, guidance/outlook, debt/cash flow, governance/risks, management tone and analyst challenges. Tone is not a fact.

Guidance claims must retain exact passage, unit, base period, target period and source. Track claims as Open, Met, Partially met, Missed, Revised, or Withdrawn/not comparable. Compare earlier promises with subsequently reported actuals. Do not show a management-guidance reliability score until at least 8 resolved comparable claims across at least 6 distinct quarters; otherwise show `insufficient_history`.

## Outcome research (later phase)

Daily-bar V1 studies 1/2/3-session horizon returns, +8%/+10%/higher target-touch frequency, MAE/MFE, gaps, liquidity/slippage, costs and market/sector regime. Target-before-stop is deferred until validated intraday data and ordering tests exist. Backtests must use point-in-time universe, publication dates and only information available at the decision time. Structural pattern continuity uses adjusted series; execution/outcome prices must be raw tradable candles. An automated assertion must enforce this boundary.

## Data platform architecture

- FastAPI modular monolith; PostgreSQL; PostgreSQL queue using `FOR UPDATE SKIP LOCKED`; Redis deferred until measured contention.
- Local content-addressed SHA-256 write-once object storage behind an interface; MinIO later by adapter replacement.
- Separate worker process(es) from API.
- Two adapter families: `MarketDataAdapter` (authenticated API, instrument resolution, time-series windows/paging, typed candles, corporate actions, error mapping, raw capture) and `FilingAdapter` (filing/document discovery, metadata, immutable download, XBRL/CSV/PDF parsing, parsed-fact validation, revision identity). Shared job/result envelope only.
- Upstox Market Data is the initial MarketDataAdapter. Daily BOD instrument-master refresh; use ISIN-first company identity and `instrument_key`, preserve instrument history.
- Upstox Company Fundamentals APIs are documented but pilot-required. NSE/BSE FilingAdapters remain provisional until real independent filing examples pass. Screener has no public API per current source register; Premium CSV can be manually imported. MarketSmith is a manual research reference, not an automated V1 crawler dependency.
- Collection is independent of analysis. Source facts/raw evidence only in the ingestion plane; no derived ratio or technical flag inside `financial_facts`/raw source-fact storage.

## Phase 0 market-data vertical slice (the only currently active coding scope)

- One company: Reliance Industries Limited, NSE, ISIN `INE002A01018`.
- One MarketDataAdapter: Upstox.
- Daily candle window: `from_date = 2023-07-21`; `to_date` is computed at run time as the last weekday strictly before the current run date in `Asia/Kolkata`. This intentionally starts after the 2023-07-20 JFSL demerger record date. Do not widen the window.
- Store `requested_to_date` and `latest_returned_candle_date` separately. The weekday heuristic is not an exchange-holiday calendar; retain `calendar_unverified` where the calendar isn't verified.
- Sequence: instrument resolution → daily candles → corporate actions → immutable raw write → policy-versioned adjusted series → validation report → readiness writes.
- Exactly eight Phase 0 tables: `companies`, `instruments`, `collection_jobs`, `fetch_events`, `market_candles_raw`, `corporate_actions`, `market_candles_adjusted`, `company_dataset_readiness`.
- Cash dividends are recorded but non-adjusting for `split_bonus_adjusted`; they never block. Total-return treatment is a separate future basis. Only unresolved split, bonus, rights or demerger events block adjusted-series publication.
- Required invariants: no unexplained non-event adjusted daily return beyond approximately 35%; adjusted volume ratio equals the share multiplier (inverse of the historical price-adjustment factor); byte-identical recomputation from immutable raw bytes + stored actions + policy version; explicit `corporate_actions_applied` linkage. Implied market-cap continuity is `not_verifiable` and non-blocking because dated shares outstanding are out of Phase 0 scope.
- Write readiness records for `market_candles_raw`, `corporate_actions`, `market_candles_adjusted`. `missing_periods` is derived from the Phase 0 requirement policy.
- Live authenticated Upstox response must be saved; mocks alone do not pass the exit gate. Rerun must be idempotent. User reviews the validation report and explicitly approves Phase 1.

## Data model rules carried into later phases

- Initial Phase 0 eight-table schema only; later entities are added against tested interfaces/real records.
- Raw candle uniqueness: instrument + timeframe + candle timestamp + source.
- Adjusted candle key: instrument + timeframe + candle timestamp + source + policy_version + raw-series input hash.
- `corporate_actions_applied` links event IDs/fingerprints and adjustment policy/hash.
- `company_dataset_readiness` is keyed by `company_id + dataset_family`; `missing_periods` is derived from versioned requirement policy; company-level summary is a projection.
- Financial facts: period_end is a DATE; filing_date is separate; ingested_at is timestamp; Indian FY April–March; standalone/consolidated distinct; original/revised distinct. XBRL idempotency uses company + filing/document identity + taxonomy concept QName + contextRef + unitRef + dimensions + revision identity; raw label is provenance only. Non-XBRL fallback uses canonical metric ID + context + period + basis + unit + source document hash.

## Security and operational boundaries

- API binds to `127.0.0.1`, single-user and unauthenticated for V1. Do not expose on LAN or public interfaces. Use fixed audit actor `local-single-user` until authentication is added in Phase 6.
- Credentials stay server-side in environment/secret storage. Never log, echo or commit tokens.
- Preserve V3.2 adapter-family-specific error classification, evidence capture, bounded retries, fixed-egress policy, 429 rate handling and circuit breaker. Do not implement stealth/fingerprint spoofing or rotating residential proxy pools.
- Preserve attribution and enforce source-specific storage/display/republication conditions.
