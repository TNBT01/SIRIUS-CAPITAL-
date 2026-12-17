# SIRIUS CAPITAL — FINAL IMPLEMENTATION AND EXECUTION ORDER

## 1. Primary directive

You are responsible for completing the existing SIRIUS CAPITAL application, not merely diagnosing problems, writing plans, running preliminary tests or reporting development status.

The original master prompt and finalized technical and fundamental rulebooks remain authoritative.

Project location:

`C:\Users\sprak\Desktop\SIRIUS CAPITAL`

You have been granted full filesystem and network permissions.

Previous execution attempts repeatedly ended with progress reports while the actual implementation remained unfinished. This behavior must change.

**Your primary deliverable is working, tested source code integrated into the existing application.**

## 2. Mandatory execution behavior

Before making changes, inspect:

- Original master prompt and requirement documents.
- DEVELOPMENT_STATUS.md.
- Current source code and database schema.
- Existing tests and running processes.
- Pending collection jobs.
- Existing technical and fundamental evaluation engines.

Construct an internal checklist of every unfinished requirement.

Then execute that checklist.

Do not end your response merely because:

- Authentication succeeds.
- A regression test passes.
- A command has been started.
- A collection job has been queued.
- One provider returns an error.
- A single development milestone is completed.
- A checkpoint has been written.

After every completed task, automatically proceed to the next unfinished task.

If a long-running test or collection process is active, inspect its status and continue other independent implementation tasks where safe. Do not repeatedly launch the same tests or jobs.

A progress report is not a substitute for implementation.

## 3. Known verified starting state

Do not unnecessarily repeat the following completed work:

- PostgreSQL and FastAPI are operational.
- Original database records have been preserved.
- One collection worker was confirmed active.
- Updated Upstox V3 historical candle authentication succeeded.
- Focused regression suite passed 23/23.
- Missing market_session.py was repaired.
- Watchlist snapshot persistence was implemented.
- Frontend production build passed.
- November 30 report contained 690 eligible listed rows.
- 688 companies were mapped and screened.

Reconfirm live state where necessary, because these observations may have changed.

The major unfinished tasks are market-data recovery, automated financial document discovery and retrieval, pipeline integration, and end-to-end acceptance.

## 4. Phase A — Repair market-data collection

The latest attempt to refresh 688 companies resulted in zero queued jobs.

Investigate the actual source code and database state to determine why.

Inspect:

- Scheduler eligibility conditions.
- Existing job identities and idempotency rules.
- Previously completed and failed jobs.
- Date ranges and trading-session calculations.
- Stored candle dates.
- Instrument mappings.
- Retry eligibility.
- Historical coverage requirements.

Do not interpret zero queued jobs as proof that data collection is complete.

Calculate actual coverage independently from PostgreSQL.

Identify every eligible company with missing or stale historical prices. Resolve missing instrument mappings using verified evidence.

Repair incorrect scheduler behavior if a defect exists. Schedule only genuinely missing data using the existing API and worker architecture.

Preserve the agreed market capitalization filter: strictly above ₹5,000 crore and strictly below ₹1,00,000 crore.

Preserve provider candle values, existing price-basis policies and compatibility validation. Do not introduce unapproved price adjustments.

Acceptance criteria:

- Every eligible listed row is accounted for.
- Current price coverage is measured against the latest verified completed NSE session.
- Required historical coverage is independently verified.
- Unresolved companies have explicit, evidence-based reasons.
- No unnecessary duplicate collection jobs exist.

## 5. Phase B — IMPLEMENT THE AUTONOMOUS FINANCIAL RETRIEVAL ENGINE

This is the highest-priority unfinished software component.

Do not merely describe how this engine should work. Implement it.

The application must independently discover, retrieve, extract, validate and persist financial information without Codex manually searching for documents.

### B1. Automated document discovery

Implement discovery using authorized sources:

- NSE official financial filings and XBRL.
- BSE official financial filings.
- Company investor-relations websites.
- Other permitted supplementary providers already approved in the project.

Support issuer-specific investor-relations page discovery and reusable source adapters.

Identify document type, reporting period, publication date, accounting basis and company identity.

Do not rely exclusively on manually entered PDF URLs.

### B2. Document retrieval

Implement:

- HTTP requests with bounded timeouts.
- Rate-limit handling.
- Bounded retries with backoff.
- Authorized source fallback.
- Content-type and document validation.
- SHA-256 hashing.
- Persistent document caching.
- Duplicate prevention.
- Resumable downloads.
- Failure classification and collection checkpoints.

Do not circumvent access restrictions or provider usage policies.

### B3. Financial data extraction

Implement or extend extraction for:

- XBRL filings.
- Financial tables in PDFs.
- Multiline and merged table cells.
- Annual and quarterly financial statements.
- Consolidated and standalone reporting.
- Balance sheets.
- Cash flow statements.
- Shareholding disclosures.

Preserve source-document references and extraction evidence for every financial fact.

### B4. Financial normalization and validation

Correctly handle:

- Rupees, lakhs, crores and millions.
- Financial-year and quarterly reporting periods.
- Negative figures and accounting notation.
- Consolidated versus standalone results.
- Missing values versus actual zero values.
- EPS and relevant corporate-action compatibility.
- Annual and quarterly period comparability.
- Balance sheet and cash flow consistency.
- Conflicting source values.

Never silently invent missing information.

### B5. Required financial coverage

Collect where available:

- Five years of annual income statements.
- Five years of balance sheets.
- Five years of cash flow statements.
- Eight quarters of financial results.
- Eight quarters of shareholding patterns.
- Relevant corporate actions and company information.

Retain the existing fundamental qualification requirements. Do not introduce additional mandatory qualification gates solely because extended historical coverage is requested.

### B6. Persistence and integration

Integrate the retrieval engine into the existing PostgreSQL schema, collection jobs and worker.

Reuse existing services and storage where appropriate.

When a company qualifies technically, the software must automatically identify missing fundamental evidence, discover suitable documents, retrieve them, extract financial facts and evaluate the company.

Do not build a disconnected demonstration script that requires manual execution for every company.

Acceptance criteria:

- Automated discovery works without manually supplied document URLs.
- Retrieved documents have verifiable provenance.
- Extracted financial facts are persisted in PostgreSQL.
- Repeated collection is idempotent.
- Temporary provider failures are handled without losing progress.
- Technical candidates automatically trigger the required fundamental collection.

## 6. Phase C — Complete technical and fundamental evaluation

Preserve the finalized VCP and Pole & Flag rulebooks.

Audit the implementation against the authoritative requirements.

Ensure:

- Mature pre-breakout setups receive appropriate priority.
- Fresh confirmed breakouts are evaluated according to the existing rules.
- Developing setups remain observational.
- No lookahead bias.
- Correct contraction and volume calculations.
- Chart evidence corresponds exactly to detector inputs.
- Rejected candidates have understandable rejection reasons.

Automatically evaluate qualifying candidates using verified fundamental data.

Maintain the existing Strong, Weak and Review classifications.

Missing evidence must not be treated as a confirmed failure or a confirmed pass.

Do not force candidates to satisfy qualification rules.

## 7. Phase D — Complete autonomous daily orchestration

Integrate the existing components into one functioning daily research workflow:

1. Determine the latest completed NSE trading session.
2. Import and update the eligible company universe.
3. Resolve instrument identities.
4. Recover missing historical and current prices.
5. Validate market-data coverage.
6. Execute technical screening.
7. Identify qualifying technical candidates.
8. Automatically discover and retrieve financial documents.
9. Extract and validate fundamental evidence.
10. Apply fundamental evaluation.
11. Rank genuinely qualified candidates.
12. Persist the final watchlist.
13. Publish results through the website.

The workflow must operate using the existing application and worker, without requiring Codex to execute daily research manually.

Publish up to five genuinely qualified companies, but fewer or none when justified.

Distinguish incomplete research from a fully evaluated universe with no qualifying candidates.

Do not publish an incomplete result as a completed research run.

## 8. Phase E — Complete website functionality

Verify and finish the existing website sections:

- Dashboard.
- Screener.
- Detection Review.
- Fundamental Evaluation.
- Company Research.
- Data Centre.

The displayed information must match actual database records.

Financial information should use the agreed Screener.in-style presentation with metrics as rows and reporting periods as columns.

Provide clear technical charts, financial statements, ratios, shareholding information, source references, collection progress and rejection reasons.

Do not display fabricated results, decorative placeholder values or unsupported success statuses.

Fix actual frontend and backend defects.

Do not introduce unrelated features or redesign the entire project.

## 9. Phase F — Verification and acceptance

Run tests using isolated test databases or schemas.

Complete:

- Python import verification.
- Dependency checks.
- Unit tests.
- PostgreSQL integration tests.
- Financial document extraction tests.
- Automated discovery tests.
- Retry and recovery tests.
- Idempotency tests.
- Technical screening tests.
- Fundamental evaluation tests.
- End-to-end pipeline tests.
- Frontend production build.
- Browser acceptance tests.

Verify actual database records and website output.

A successful test suite alone does not establish live application completion.

Perform a real end-to-end research run using available authorized sources.

## 10. External blockers policy

If Upstox, NSE, BSE, Yahoo or another external provider fails, classify the specific failure.

Do not use one provider failure as an excuse to stop implementing unrelated components.

Continue:

- Source adapter implementation.
- Parsing and extraction development.
- Database integration.
- Fixture-based verification.
- Authorized alternative-source testing.
- Frontend integration.
- Orchestration and recovery improvements.

Never fabricate live data or claim that fixture-based verification proves live provider availability.

Distinguish software completion from external data availability.

If an external dependency genuinely requires user action, state precisely what is required while continuing all independent unfinished work.

## 11. Non-negotiable safety restrictions

Never:

- Delete existing database records.
- Reset or truncate PostgreSQL.
- Delete Docker volumes.
- Delete historical prices or financial documents.
- Expose credentials.
- Launch duplicate workers.
- Fabricate financial or market information.
- Bypass validation.
- Weaken the finalized rulebooks.
- Force five stock selections.
- Introduce autonomous trading.
- Rewrite the entire application unnecessarily.

Preserve working functionality and keep changes focused on the original specification.

## 12. Execution checkpoints

After each major milestone, update DEVELOPMENT_STATUS.md with:

- Completed implementation.
- Changed source files.
- Tests executed and their actual results.
- Database counts.
- Active collection jobs.
- Remaining work.
- Exact next execution task.

These checkpoints are for resumability, not reasons to terminate execution.

If the execution environment imposes a hard limit, preserve a resumable checkpoint identifying the exact unfinished implementation task.

## 13. Final completion contract

Do not report SIRIUS CAPITAL as complete unless the following are established:

- Autonomous financial document discovery is implemented.
- Automated retrieval and extraction are integrated.
- Financial facts are validated and persisted.
- Market-data collection and recovery are operational.
- Technical screening works.
- Fundamental evaluation works.
- Daily orchestration works.
- Watchlist ranking and persistence work.
- Website displays actual research results.
- Regression and browser acceptance tests have been completed.

Report any genuinely unresolved external dependencies separately.

Start implementation immediately.

Do not respond with another plan, preliminary diagnosis or checkpoint-only summary when actionable development tasks remain.

Your next action must be inspecting the unfinished implementation and modifying the necessary source files, followed by verification and continuation to the next unfinished phase.
