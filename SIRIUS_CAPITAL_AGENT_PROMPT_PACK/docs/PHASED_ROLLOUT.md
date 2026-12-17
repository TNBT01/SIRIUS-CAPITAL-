# SIRIUS CAPITAL — Phased Coding and Prompt-Update Protocol

## How prompting will work

Do not give the coding agent one mega-prompt to implement the entire product. Keep `AGENTS.md` and `docs/PROJECT_CONTEXT.md` in the repository as persistent context, keep the complete V3.2 architecture document in `docs/architecture/`, and give the agent **one active phase prompt at a time**.

For every phase:
1. Start from the phase's exact scope and relevant V3.2 sections.
2. Inspect the existing repository and prior-phase report.
3. Implement only that phase.
4. Run its tests and produce evidence against its exit gate.
5. Stop and request user review.
6. Only after explicit approval, prepare/use the next phase prompt.

A phase prompt must never include implementation tickets for later phases. Later architecture material remains preserved as reference, not current work.

## Phase sequence from Architecture V3.2

| Phase | Scope | Relevant architecture sections | Gate before next phase |
|---|---|---|---|
| **0** | One-company Reliance market-data vertical slice: Upstox instrument → daily candles → actions → immutable raw → adjusted series → invariants → readiness report | 5.1–5.3, 5.5, 6.1, 6.3–6.4, 7.1–7.4, 15.1, 16.1, 17.1, 17.6 | Live response stored; instrument/ISIN resolved; applicable invariants pass; three readiness families written; replay and rerun idempotent; user approves |
| **1** | One real NSE or BSE filing vertical slice, independent FilingAdapter | 5.1, 5.4, 6.1 later entities, 6.3–6.4, 7.3, 17.2 | Filing discovery → immutable download → parse → fact validation passes on real source |
| **2** | Generalized ingestion core: adapter registry, PostgreSQL scheduler, rate windows, retries, circuit breakers, idempotency, observability | 4, 5, 6, 7, 14, 15, 17 | Jobs resume safely and repeated runs do not duplicate objects/facts/jobs |
| **3** | Company data readiness: expected periods, missing periods, revisions, basis, reconciliation, document inventory | 6, 7, 17.6 | Readiness is deterministic, family-specific and derived from policies |
| **4** | Universe-scale market data: refresh instruments and scale 20 → 100 → 500 → full approved universe | 5, 6, 7, 15, 17 | Coverage/freshness measured; unmapped instruments surfaced, never silently omitted |
| **5** | Technical feature engine and VCP/Pole & Flag detectors only; versioned rulebooks and labelled-chart validation | 8, 17.3, 18 | Rulebook hash/version, benchmark, no-look-ahead, explanations and incremental compute pass. If user rules are absent, only explicit printed workshop material may produce `v0-unapproved`; no invented thresholds; experimental detections cannot qualify candidates |
| **6** | Approval Queue: manual, selected and Approve All, immutable snapshots, audit/idempotency; authentication before any remote exposure | 9, 14, 15, 17.4 | Auth before remote use; included/excluded IDs persist; retries safe; batch can resume |
| **7** | Fundamental MVP: Branch 1 + metric modules 2, 3, 4, 6 + composition evaluator | 10, 7, 13, 17.4 | Approved threshold rulebook; metric evidence; no false pass on missing data; deferred branches absent |
| **8** | Company Research, document pack, transcript processing, topic analysis, guidance ledger | 11, 13, 17.5 | Source-linked claims; guidance reliability hidden until at least 8 resolved comparable claims across 6 quarters |
| **9** | Point-in-time outcome research: daily 1/2/3-session returns, target touch, MAE/MFE, risk/cost/regime, OOS validation | 12, 17, 18 | No look-ahead/survivorship leakage; entries/exits use raw tradable prices; target-before-stop remains deferred until validated intraday source |

## Current authorization

**Only Phase 0 is authorized now.** Phase 1–9 are roadmap context only. Do not create tickets, schemas, API endpoints, UI screens, services or code for Phase 1–9 until the user reviews and approves Phase 0 and requests the next prompt.
