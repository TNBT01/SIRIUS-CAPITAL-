# CODING-AGENT PROMPT — SIRIUS CAPITAL PHASE 0 ONLY

You are implementing **Phase 0 — the one-company market-data vertical slice** for SIRIUS CAPITAL.

## 0. Mandatory context read

Before touching code, read these repository files:

- `AGENTS.md`
- `docs/PROJECT_CONTEXT.md`
- `docs/architecture/SIRIUS_CAPITAL_MEGA_ARCHITECTURE_V3_2.md`
- `docs/architecture/SIRIUS_CAPITAL_MEGA_ARCHITECTURE_V3_2.docx` if a visual/table clarification is needed
- `docs/PHASED_ROLLOUT.md`

Use the original VCP workshop PDF only as a preserved later-phase strategy reference. Phase 0 does not implement pattern rules.

The full V3.2 architecture contains the long-term product. It is context, **not authorization to build the whole product now**. The only authorized scope is Section 16.1 and the corresponding Phase 0 acceptance criteria in Sections 17.1 and 17.6.

## 1. Absolute scope boundary

Implement exactly one vertical slice:

**Reliance Industries Limited (NSE; ISIN `INE002A01018`) → Upstox instrument resolution → daily historical candles → corporate actions → immutable raw storage → split/bonus-adjusted series → validation report → three dataset-family readiness writes.**

Date range:
- `from_date`: exactly `2023-07-21`.
- `to_date`: computed at runtime as the last weekday (Monday–Friday) strictly before the current run date in `Asia/Kolkata`.
- This start date is deliberate: it is after the 2023-07-20 Reliance–JFSL demerger record date. **Do not widen or move the start date earlier.**
- The last-weekday rule is not an exchange-holiday calendar. Persist `requested_to_date` and `latest_returned_candle_date` separately. Keep `calendar_unverified` wherever an exchange holiday/session cannot be verified.

Only one source adapter is implemented in this phase: **MarketDataAdapter backed by Upstox**.

## 2. Explicitly excluded from this prompt

Do not implement or create scaffolding/tickets for:
- FilingAdapter, NSE/BSE filing discovery, Screener, MarketSmith or company-website crawlers.
- Upstox Company Fundamentals endpoints.
- Financial facts, annual/quarterly statements, shareholding, documents, transcripts or sentiment analysis.
- Universe-scale ingestion, 20/100/500/5,000-company jobs or general bulk backfill.
- VCP or Pole & Flag detectors, technical feature calculations, pattern rulebooks, approval queue or fundamental evaluation.
- Frontend, website pages, Chart Workspace, charting library or dashboard.
- Authentication, user management, Redis, microservices, vector database or MinIO.
- Market-cap continuity calculation from inferred share counts.
- Total-return/dividend-adjusted candles.

Do not add more than the eight Phase 0 tables specified below. Do not start Phase 1 when Phase 0 code is complete.

## 3. Repository-first procedure — do not rewrite blindly

1. Inspect the existing repository, its files, migrations, configuration, tests and README.
2. Run the existing test suite and record the baseline before edits.
3. If this repository already contains the earlier Stage 0 starter, inspect and reuse sound code. The prompt-pack reference archive is `starter/PREVIOUS_STAGE0_STARTER_REFERENCE.zip`; it is a comparison/reference only, not an instruction to overwrite the current repository.
4. Produce a short gap list against this prompt before changing files.
5. Preserve working modules and history. Make only the changes needed for the Phase 0 contract. Do not rename the entire codebase or introduce a new stack without an explicit reason.

## 4. Required runtime and architecture

Follow the architecture baseline:
- Python + FastAPI modular monolith for the backend.
- PostgreSQL for the eight Stage 0 tables and the job record.
- PostgreSQL job claiming with `SELECT ... FOR UPDATE SKIP LOCKED` if a worker queue is needed; do not add Redis.
- Local filesystem object storage behind an interface. Object keys are content-addressed by SHA-256; writes are write-once and immutable. A repeated identical byte sequence returns the same object reference; a different byte sequence receives a different key.
- API process and worker logic remain cleanly separated where practical, but do not overbuild a distributed job system for one company.
- Bind the API to `127.0.0.1` only. Phase 0 is single-user and unauthenticated. Do not expose it on a LAN or public interface.
- Keep `UPSTOX_ACCESS_TOKEN` in a local `.env`/environment secret. Never return or log it. Never commit `.env`.
- Use typed Pydantic models for adapter requests/responses and validation output.

## 5. Adapter contract — MarketDataAdapter only

Implement/test the MarketDataAdapter as an authenticated, typed market-data integration. It must support:
- Instrument-master retrieval and parsing.
- Instrument resolution by ISIN first, then confirm NSE exchange and expected symbol `RELIANCE`.
- Historical daily candles for the explicit Phase 0 date window.
- Corporate actions by ISIN.
- Raw response capture and error classification/evidence.
- A shared job/result envelope only where useful. Do not invent or implement a FilingAdapter now.

Use the official Upstox routes documented in V3.2 and re-check current official documentation before implementation:
- NSE BOD instrument master: `https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz`
- Historical candles V3: `/v3/historical-candle/{instrument_key}/days/1/{to_date}/{from_date}`
- Corporate actions: `/v2/fundamentals/{isin}/corporate-actions`

Use `instrument_key`, not `exchange_token`, as the API identifier. Preserve the instrument-master snapshot/hash and the resolved listing metadata. Do not hardcode an instrument key if it can be resolved from the current BOD file.

Respect the documented Upstox per-user/per-API rate windows (50 requests/sec, 500/minute, 2,000/30 minutes as recorded in V3.2), but configure a conservative pilot budget. The 30-minute window must be enforced; do not rate-limit only by requests/second.

### Error handling

Keep the V3.2 adapter-family-specific classifier and `fetch_events.classification_evidence`:
- MarketDataAdapter expected classes: 401, 403-IP-reputation, 403-ASN, unclassified 403, 429, transient 5xx/timeout.
- `403-challenge` is principally a FilingAdapter browser/HTML class, not an expected Upstox JSON API class.
- 429 is retryable load: honour `Retry-After`, apply bounded retry/backoff and the configured rate budget. Do not change egress for 429.
- 401 is credential failure; stop the job and report it without exposing the token.
- IP/ASN classification requires explicit evidence. If a permitted, configured alternate fixed egress is supported, make at most one alternate attempt; otherwise pause and record. Never implement stealth, fingerprint spoofing, CAPTCHA bypass or rotating proxy pools.
- Save a redacted allowlist of useful response headers, response/body-snippet hash, reference ID if provided, egress profile ID and classifier version. Never store authorization headers or raw secrets.

## 6. Exactly eight Stage 0 tables

Create only these eight initial tables, consistent with Section 6.1 of V3.2:

1. `companies` — canonical company identity anchored by ISIN; stable identity metadata only. No scalar company-wide readiness field.
2. `instruments` — exchange-specific listing/instrument records, Upstox `instrument_key`, symbol history, active status, BOD mapping snapshot and source.
3. `collection_jobs` — job type, source, adapter family, scope, stable idempotency key, requested date window, attempts, status and immutable output references.
4. `fetch_events` — request/response attempts, source, adapter family, endpoint, dates, status, latency, response hash, error class, egress profile identifier and redacted `classification_evidence` JSONB.
5. `market_candles_raw` — immutable source OHLCV observations, unique by instrument + timeframe + candle timestamp + source; preserve payload hash, fetched time and instrument-master snapshot reference. No adjusted values here.
6. `corporate_actions` — raw event type, event ratio/details, announcement/ex/record dates, ISIN, source, raw event fingerprint, verification state and evidence-object reference.
7. `market_candles_adjusted` — deterministic derivative; unique key includes instrument + timeframe + candle timestamp + source + `policy_version` + raw-series input hash. Store adjustment-policy hash and `corporate_actions_applied` event IDs/fingerprints in candle/series lineage.
8. `company_dataset_readiness` — one calculated record per company + dataset family; include state, derived missing periods, requirement-policy version, observed coverage and calculation timestamp. No authoritative company-level scalar readiness.

Do not pre-create downstream analysis tables. Do not put derived technical indicators or financial ratios in raw source-fact tables.

## 7. Corporate-action policy — exact Phase 0 behaviour

Use the `split_bonus_adjusted` basis and a named/versioned policy (for example, a stable `split_bonus_adjusted_v1`; if an existing project policy ID is already defined, preserve it and document it).

- **Cash dividends:** record each returned event and its source evidence, but do not adjust OHLC or volume. Cash dividends never block publication of `split_bonus_adjusted`. Total-return adjustment is a separate future basis and is out of scope.
- **Split and bonus:** apply only when the event is relevant to the stored candle window and its ratio convention is unambiguous and verified. For events after the start and within the requested window, adjust pre-ex-date historical candles according to the verified event factor; do not adjust candles on/after the ex-date for that event. Preserve source ratios exactly and store the normalized factor/convention used.
- **Rights and demergers:** unresolved events that affect the requested series block publication. Do not invent event-specific transformations. The Phase 0 window deliberately starts after the JFSL demerger record date; do not widen it.
- Events outside the requested candle window must not be applied to that window merely because the API returns them. Preserve them as source events if collected, but record their applicability/scope explicitly.
- If an event's ratio or direction cannot be interpreted unambiguously, mark the adjusted series `needs_review` and do not publish it as verified. Do not guess.
- The known Reliance 1:1 bonus event in the selected history is a key test case. Confirm it from the actual source response and persist the event fingerprint/evidence; do not synthesize it into live data.
- Preserve raw candles unchanged. Adjustment output is a separate immutable derivative.

## 8. Required Phase 0 validation invariants

Implement automated tests and a per-run validation report for all applicable invariants:

1. **Non-event daily return:** on adjusted close-to-close data, no non-event daily return should exceed approximately 35% without explicit reviewed explanation. Any breach must fail validation or set `needs_review`; never silently accept it.
2. **Market-cap continuity:** this is expected `not_verifiable` in Phase 0 because dated shares-outstanding inputs are explicitly out of scope. Record `not_verifiable`, state the reason, and mark it non-blocking. Do not infer shares outstanding from ownership percentages and do not claim the invariant passed.
3. **Volume factor:** for every non-zero raw-volume candle affected by a split/bonus, adjusted volume divided by raw volume must equal the share multiplier (inverse of the historical price-adjustment factor), using an explicitly stored ratio convention. Test the Reliance 1:1 bonus.
4. **Byte-identical recomputation:** regenerate the adjusted series from immutable raw candle bytes + stored corporate-action events + the same policy version. Canonical serialization, ordering and numeric precision must reproduce the exact same bytes and SHA-256.
5. **Event linkage:** every adjusted candle/series must reference all `corporate_actions_applied` event IDs/fingerprints that changed it, as well as the raw-series hash and adjustment-policy hash.

Cash dividends are recorded and non-adjusting; they never block the split/bonus-adjusted series. Only unresolved split, bonus, rights or demerger events block publication of a verified adjusted series.

## 9. Readiness writes

After collection and validation, write/upsert three `company_dataset_readiness` records for Reliance:
- `market_candles_raw`
- `corporate_actions`
- `market_candles_adjusted`

Use the documented state taxonomy: `not_started`, `collecting`, `ready`, `partial`, `needs_review`, `failed`.

`missing_periods` must be derived from the Phase 0 requirement policy and observed validated periods. It must not be manually typed. Because Phase 0 does not have a verified exchange holiday calendar, preserve `calendar_unverified` where a weekday request date may have been an exchange holiday. Store requested and latest-returned dates separately.

## 10. Idempotency and immutability

- Re-running the same Phase 0 request must not duplicate company/instrument mappings, raw candles, corporate actions, fetch/job identities or readiness rows.
- Job identity must be stable from company/instrument, source, adapter, requested date range and operation/version.
- Raw data objects are write-once and SHA-256 content-addressed.
- Adjusted series include the policy version and raw-series hash in their identity. A policy change creates a new derivative; never update an old adjusted series in place.
- A repeated identical raw response must resolve to the same object hash/reference.

## 11. Minimal API and run interface

Inspect existing routes first. Keep or add only the minimum local operations required to run and inspect this vertical slice, such as:
- Start the Reliance Phase 0 collection job.
- Get job status/result.
- Get the validation report/readiness rows.
- Health/configured status without returning credentials.

A CLI command is acceptable as an additional local run interface. Do not build the full Settings UI or the future credential PUT/test routes in Phase 0 unless the current repository already has a minimal compatible implementation and it is necessary for this slice. Use `.env` for local token setup in this phase.

## 12. Required tests

At minimum, test:
- Instrument master parsing and unambiguous ISIN-first Reliance resolution.
- Date heuristic on weekdays/weekends and run-date boundaries in `Asia/Kolkata`.
- Candle typing, ordering, OHLC validity and volume non-negativity.
- Raw write-once storage and SHA-256 identity.
- Corporate-action classification: cash dividend non-adjusting; 1:1 bonus factor; unresolved split/bonus/rights/demerger blocks; out-of-window events not applied.
- Adjusted volume multiplier.
- Approximately 35% non-event-return check and `needs_review` behaviour.
- Market-cap invariant explicitly `not_verifiable` and non-blocking.
- `corporate_actions_applied` linkage.
- Byte-identical replay using canonical serialization.
- Idempotent rerun.
- Readiness rows and derived `missing_periods`.
- No secret leakage in logs, API responses or reports.

Use fixtures for repeatable automated tests. Clearly label fixture/mock tests. They do not satisfy the live exit gate.

## 13. Live validation and honest reporting

A live Phase 0 pass requires a real authenticated Upstox response from the user's configured local token, saved raw response object(s), resolved NSE/ISIN identity, fetched candles, corporate-action response, immutable raw storage, adjusted-series object, all applicable invariants, three readiness writes, and idempotent rerun.

If no token is configured, authentication fails, an endpoint entitlement is absent, an event is ambiguous or a live request is blocked, report the exact blocker and stop. Do not fabricate live records, substitute fixtures as live data, silently skip corporate actions, widen the date window or claim success.

Produce:
- `data/reports/phase0_validation_<run_id>.json` — machine-readable evidence.
- `docs/PHASE0_RUN_REPORT.md` — human-readable report with requested/returned date bounds, data counts, object hashes, event classifications, invariant results, readiness rows, tests, live-vs-fixture distinction and remaining blockers.
- Update the README with exact local setup/run/test commands.

## 14. Required completion report to the user

At the end, report:
1. What existed before and what was changed.
2. Files/modules/migrations added or changed.
3. Tests run and results.
4. Whether a real live Upstox run occurred (yes/no; never imply it did if only fixtures were used).
5. Location of the JSON validation report and human run report.
6. Exact commands the user must run locally if live validation is still pending.
7. Pass/fail against every Phase 0 exit-gate item.

Then STOP. Do not implement Phase 1 or any later feature. Wait for the user's explicit review and approval.
