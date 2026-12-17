# SIRIUS CAPITAL completion status

## Original laptop recovery, 2026-12-01

The original Docker volume was reopened using `docker compose start postgres`. Before recovery PostgreSQL held 163,180 Upstox candles, 12 supplements and 40 source documents. The calendar selected November 30. The prior November 27 report was a partial run. The official archives.nseindia.com host returned the November 30 PR ZIP and UDiFF archives over verified HTTPS. Upstox profile returned 401, Yahoo returned 429, BSE and ABDL returned 200, and the NSE website timed out. An NSE archive success does not verify filing-list access.

The worker previously imported a missing market_session module. The restored module uses symbol and ISIN, compares all five OHLCV fields at an overlapping date, stores archive hashes, and records company-specific rejections. Four missing November 26 candles were appended, reaching 683/683 for that session's working universe. A new additive research_watchlists table stores the full-screen output for fast reads. Historical records are preserved. Later-session coverage, document discovery, publication and browser acceptance require live verification.


The project remains incomplete. Laptop recovery findings as of 2026-12-01 are recorded in the Development Status checkpoint.

## Operational check ? 2026-11-30

On 30 November the API health endpoint connected to PostgreSQL. The collection worker had a stale heartbeat and zero active processes. One worker was started with `python -m app.worker --loop`; the next health check showed one active process in `running` state. This confirms a heartbeat, not completion of a daily collection.

DNS resolved `www.nseindia.com`, `nsearchives.nseindia.com`, `www.bseindia.com`, `query1.finance.yahoo.com`, `api.upstox.com`, and `www.abdindia.com`. HTTPS attempts from the application Python environment for all six failed with `ConnectError [WinError 10013]`, meaning the socket was forbidden by the execution environment. Provider authentication was not established by these requests. The coding environment disallows sandbox approval requests, so a network exception could not be requested here.

The latest raw candle reported by health was 2026-11-27. The latest recorded daily run was 2026-11-27 `completed_with_issues`. Dashboard and watchlist requests timed out during the check. The preserved [Nov 27 scoped refresh](../data/reports/research_refresh_2026-11-27.json) covered 12 candidates, not the complete eligible universe. Automatic multi-source filing retrieval, current full-universe data and end-to-end browser data loading remain unfinished. These observations do not establish the latest completed NSE session or a current shortlist.

No database migration or source-data deletion was performed in this check. Existing tests and browser results belong to the earlier scoped run and do not establish current full-universe coverage. See [development status](DEVELOPMENT_STATUS.md) and [prior MVP report](COMPLETE_MVP_IMPLEMENTATION_REPORT.md) for earlier evidence.
