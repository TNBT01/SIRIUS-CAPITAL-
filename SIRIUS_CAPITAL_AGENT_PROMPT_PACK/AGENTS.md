# SIRIUS CAPITAL — Persistent Coding-Agent Instructions

You are working on **SIRIUS CAPITAL**, a staged Indian-equity research and screening platform.

## 1. Read the project context before changing code

Before every task, read:

1. `docs/PROJECT_CONTEXT.md` — concise persistent product and architecture context.
2. `docs/architecture/SIRIUS_CAPITAL_MEGA_ARCHITECTURE_V3_2.md` — searchable copy of the complete 19-section approved architecture.
3. `docs/architecture/SIRIUS_CAPITAL_MEGA_ARCHITECTURE_V3_2.docx` — authoritative formatted architecture document. Use this to resolve layout/figure/table context.
4. `docs/PHASED_ROLLOUT.md` — phase sequence and approval gates.
5. The one current phase prompt in `prompts/` named by the user. The active phase prompt is the implementation scope; later phases are reference only.

The supplied VCP Workshop source is preserved at `docs/research/VCP_WORKSHOP_ORIGINAL_46P.pdf`. Use it only when a later approved phase explicitly requires strategy-rule extraction. Do not implement future-phase material during Phase 0.

## 2. Source-of-truth and conflict rules

Apply this precedence:

1. The latest explicit user decision in the current conversation.
2. The approved architecture V3.2 and any later user-approved amendment/decision log.
3. The active phase prompt, which narrows the current implementation to one phase.
4. Existing repository code and tests as implementation evidence, not as authority to change product requirements.

If two approved sources conflict or a required detail is missing, do not silently choose. Stop at the smallest relevant boundary, document the conflict, and ask for a decision. Never invent trading thresholds, fundamental cutoffs, data entitlements, API response fields, or source coverage.

## 3. Global product scope (preserve for all phases)

- Product name: **SIRIUS CAPITAL**.
- Indian listed-equity research platform.
- Current technical pattern scope: **VCP and Pole & Flag (Bull Flag) only**. IPO Base is deferred and excluded until separately approved.
- Technical discovery is automatic. The user controls progression through individual approval, selected approval, or Approve All pending. Bulk approval advances candidates to fundamental evaluation; it never places an order.
- Fundamental evaluation follows technical approval. MVP: accepted Branch 1 business-quality/company classification plus metric modules Branch 2 revenue growth, Branch 3 earnings/EPS, Branch 4 profitability/returns, and Branch 6 cash flow/earnings quality. The cross-branch evaluator composes those results; it is not a peer metric branch. Branches 5, 7, 8, 9, 10 and 11 remain deferred until separately authorized.
- Company Research combines Overview, Technical Setup, Financials, Ownership, Documents & Calls, and Announcements. There is no standalone Chart Workspace or separate Financial Analysis page.
- End objective: find fundamentally strong VCP/Pole & Flag companies approaching a potential breakout with an empirically validated possibility of +8% to +10% or more over 1–3 trading sessions. This is a research objective, not a guarantee or an uncalibrated probability.
- No broker order placement or auto-trading.

## 4. Architecture boundaries

- FastAPI modular monolith; React + TypeScript + Vite frontend in later UI phases.
- PostgreSQL for structured data and a PostgreSQL job queue (`FOR UPDATE SKIP LOCKED`); Redis is deferred until measured contention justifies it.
- Local filesystem object storage behind a storage interface. Objects are SHA-256 content-addressed, write-once and immutable. MinIO may later replace the adapter without changing callers.
- Separate `MarketDataAdapter` and `FilingAdapter` contracts. They share only a job/result envelope. Never force a filing workflow into an API-shaped market-data contract.
- Data acquisition stores source facts and raw evidence. It must not calculate technical patterns, investment ratios, scores or recommendations.
- Raw and adjusted market candles are separate datasets/tables. Adjusted candles are deterministic derivatives keyed by `policy_version` and raw-series input hash.
- Readiness is keyed by `(company_id, dataset_family)`. A company-level badge is only a projection. `missing_periods` is derived from a versioned requirement policy, never manually typed.
- Rulebooks are YAML/JSON data files, schema-validated and content-hashed. A referenced rulebook version is immutable. Thresholds must not be hardcoded in Python constants.
- Preserve source labels, source URLs/IDs, filing dates, period ends, ingested timestamps, accounting basis, revisions and object hashes.

## 5. Data and reliability invariants

- No analysis consumes stale, unvalidated, incomplete or incorrectly adjusted data.
- No silent overwrite of conflicting source observations or revised filings.
- Idempotency is mandatory for jobs, raw objects, facts, documents, approvals and downstream work.
- Indian FY follows April–March. `period_end`, `filing_date` and `ingested_at` are distinct.
- Standalone and consolidated facts are separate observations.
- Cash dividends are recorded but non-adjusting for the `split_bonus_adjusted` series. Total-return adjustment is a separate future basis. Unresolved split, bonus, rights or demerger events block publication of a verified adjusted series.
- Preserve the V3.2 egress/error policy. Use bounded retries, rate budgets and circuit breakers. A source challenge is recorded and handled according to its adapter family; do not bypass CAPTCHA/interstitial or evade an explicit block using stealth/fingerprint spoofing or rotating proxies.
- Upstox credentials remain backend-only. Never expose them in frontend code, logs, API responses, reports, screenshots or Git.
- V1 is localhost-only and unauthenticated. Bind only to `127.0.0.1`; do not expose on LAN/public interfaces. Authentication is required before remote exposure in the later approval-queue phase.
- Preserve source attribution. Source-specific storage, display and redistribution restrictions must be checked before public display or republication.

## 6. Strict phase discipline

Only implement the phase explicitly named by the user and its active prompt. Later phases listed in `docs/PHASED_ROLLOUT.md` are architectural context, not current tickets.

At phase start:
- Inspect the existing repository before modifying it.
- Run the existing tests and record the baseline.
- Reuse working code where it meets the approved contract.
- Do not rewrite the repository merely to match personal preferences.

At phase end:
- Run tests and relevant static checks.
- Distinguish fixture/mock results from live external validation.
- Produce a concise implementation report: files changed, tests run, commands to run, evidence produced, known gaps, and explicit pass/fail against the phase exit gate.
- Stop. Do not start the next phase without explicit user approval and a separate phase prompt.

## 7. Prohibited scope creep

Do not add unapproved pattern types, scanner categories, indicators, scores, thresholds, agents, data providers, microservices, Redis, vector databases, portfolio management, chatbot, F&O tools, broker execution or autonomous trading. Do not reintroduce the removed Chart Workspace or separate Financial Analysis section. Do not use AI to guess patterns from screenshots. Do not let a model modify a rulebook by itself.
