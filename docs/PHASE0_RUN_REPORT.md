# Phase 0 implementation and validation report

**Phase 0 acceptance: NOT PASSED.** The user's authenticated Upstox run returned real Reliance data, but its corporate-action response omitted the expected 1:1 bonus. The original report marked this check non-blocking and returned `passed`; the current code now blocks adjusted-series readiness and has revalidated the saved job locally without making another provider request.

## Approved behavior

The approved Phase 0 policy remains unchanged: apply verified, unambiguous in-window splits and bonus issues to pre-event candles; record cash dividends without adjusting OHLCV; block adjusted-series publication for unresolved or ambiguous relevant events; preserve raw source data and deterministic provenance. The project remains within Phase 0 acceptance work. Existing Phase 1 and Phase 2 files and decisions were preserved.

## Corrections made in this review

| Finding | Correction | Evidence |
|---|---|---|
| Missing expected bonus could coexist with overall `passed` because its validation check was non-blocking. | The check is blocking in the adjustment validator and unresolved path. A missing bonus sets corporate-action and adjusted readiness to `needs_review`. | Missing-event pipeline and validator regressions pass. |
| A completed job could keep returning an old cached `passed` report after the validation rule changed. | Cached results now reconcile the expected bonus against persisted corporate-action rows, downgrade stale readiness and adjusted-row verification, and write a separate revalidation report without fetching upstream. | A regression seeds the stale state and verifies the recheck does not call the adapter or add rows. The saved PostgreSQL job was rechecked locally. |
| PostgreSQL JSONB key order could make otherwise identical POST JSON serialize differently. | The Phase 0 response and report routes recursively sort JSON object keys before returning them. | A route regression compares differently ordered cached and first-run values. |

No source response or original run report was overwritten. The old live response remains evidence of what the provider returned at that time.

## Authenticated Upstox evidence

The user's successful PowerShell run is saved at `data/reports/upstox_live_api_response_retry_b5f42a24-415d-44a2-9300-d7a6b8088336_4b64217645a147efbd16d9dfe1398aaf.json`; the original run report is `data/reports/phase0_validation_b5f42a24-415d-44a2-9300-d7a6b8088336.json`.

- Identity resolved to Reliance Industries Limited, NSE, symbol `RELIANCE`, ISIN `INE002A01018`, instrument key `NSE_EQ|INE002A01018`.
- Window: 2023-07-21 through 2026-11-17. The end date was the prior weekday; exchange holidays were not verified.
- The provider returned 825 daily candles and one corporate action, a cash dividend dated 2026-06-05. It returned no bonus event for 2024-10-28.
- The request was `GET /v2/fundamentals/INE002A01018/corporate-actions`, matching Upstox's documented path. The documented request has no date, pagination, or history-completeness parameter. The response normalizer processes every item in `data`; the stored response contains one item, so this is not a normalization loss or request-configuration error. The evidence establishes a gap in the returned provider data; the documentation does not establish whether that is an intended endpoint-coverage limit or an incomplete provider response. [Upstox Corporate Actions API](https://upstox.com/developer/api-documentation/get-corporate-actions/)
- The four content-addressed response/series objects were present and their file SHA-256 values matched their keys:

  | Object | SHA-256 |
  |---|---|
  | Instrument master | `62929d96a9ef1fb5ac570c5f661453517434c3048afc0c222a28b2e7532c431a` |
  | Raw candle response | `83d4843678b2005f391ff48f2e6ba6024e359b0e1187ef619e979324f0cc7a69` |
  | Corporate-action response | `65f915126d15e933fd56db0c05f59afbaa5bbc90b6175d3dd65ae4b83b55065a` |
  | Adjusted-series object | `6e4d326664ff33d4462071d1e654457f535a752103b1845cd86e617c8965cb08` |

### Bonus evidence and candle basis

An official supplementary source exists: NSE circular FAOP64621 states that Reliance's bonus was 1:1, with ex/effective date 2024-10-28 and adjustment factor 2. NSE Clearing circular CMPT64652 corroborates the event. These sources are evidence of the corporate action, not evidence that the raw Upstox response contained it. [NSE FAOP64621](https://nsearchives.nseindia.com/content/circulars/FAOP64621.pdf), [NSE Clearing CMPT64652](https://nsearchives.nseindia.com/content/circulars/CMPT64652.pdf)

The circular bytes have not been captured in the local immutable object store, so no NSE-sourced `CorporateAction` was inserted or marked verified. This preserves the exact Upstox response and avoids fabricating source provenance. The Phase 0 prompt specifies the Upstox market-data adapter; adding an NSE evidence-ingestion path is not silently folded into that source scope.

There is a second unresolved issue before applying the factor: the Upstox historical-candle documentation specifies OHLCV fields but does not state whether long-history candles are already corporate-action adjusted. The saved close was 1327.85 on 2024-10-25 and 1334.35 on 2024-10-28, with no approximately 50% price step. That is consistent with a vendor-restated historical series, but is not proof. Applying another 1:1 adjustment before confirming the candle basis could double-adjust pre-event prices. [Upstox Historical Candle Data V3](https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/)

### Saved run versus current revalidation

The saved response originally reported `validation=passed`: six blocking integrity checks passed, while `known_reliance_1_to_1_bonus_from_source_response` was `not_verifiable` and incorrectly non-blocking. It applied no corporate actions; all 825 adjusted candles had price and volume factors of 1, and the adjusted output therefore matched raw values. Those results do not establish correct 1:1 bonus adjustment.

After fixing the gate, the existing completed PostgreSQL job was re-evaluated from persisted records. No Upstox request was made. The current cached result is `completed_with_issues`, validation `needs_review`; the expected-bonus check is blocking. The raw-candle readiness remains `partial` (825 of 868 weekday candidates, calendar unverified); corporate-action and adjusted-candle readiness are now `needs_review`. All 825 adjusted rows are marked `needs_review`; their financial values and immutable series object were not rewritten. The new report is `data/reports/phase0_validation_rechecked_b5f42a24-415d-44a2-9300-d7a6b8088336_6a63fc1180a2.json`.

## Idempotency comparison

The user's two requests returned the same job ID. The second response body was not saved in the workspace, so a byte-for-byte comparison of both original HTTP bodies is unavailable. The saved successful POST report compared with the persisted PostgreSQL `result_json` has zero recursive value differences and the same canonical JSON SHA-256, `3ecd51a7e0050c15ae038219a53865649d48db61153616935bb091c00fdc9a28`. Their object-key order differed at 121 paths, consistent with PostgreSQL JSONB not preserving insertion order. The response routes now sort keys recursively; this fixes serialization order without changing financial values or provenance.

Persisted PostgreSQL counts after local revalidation are: 1 company, 1 instrument, 1 collection job, 4 fetch events, 825 raw candles, 1 corporate action, 825 adjusted candles, and 3 readiness rows. `collection_jobs.attempts=3`; `fetch_events` contains one earlier instrument-master transport failure and three successful HTTP 200 responses for instrument master, candles, and corporate actions. The completed-job replay did not make another fetch or create duplicate rows. `raw_rows_inserted=825` is cached first-run report data, not a claim that the second request inserted 825 rows.

After the cached revalidation, the local route function was invoked twice against PostgreSQL. Both calls returned the same job ID and identical compact JSON serialization; table counts stayed unchanged. This was a local cached-result check, not a second live HTTP or provider call.

## Executed tests and PostgreSQL evidence

- Focused missing-bonus, cached-result, route-order, and validation regressions passed.
- The pre-existing `Retry-After` test had assumed no more than one second elapsed during setup. It now checks the remaining server delay against measured elapsed time; the 3600-second wait and one-fetch assertion remain intact. Focused result: **1 passed in 5.54s**.
- PostgreSQL integration module: `python -m pytest -q -p no:cacheprovider --basetemp <workspace-temp> tests\test_postgresql_schema.py` — **3 passed in 13.59s**.
- Full suite with `SIRIUS_TEST_POSTGRES_URL` set to the local PostgreSQL service: `python -m pytest -q -p no:cacheprovider --basetemp <workspace-temp>` — **54 passed in 28.98s, 0 skipped, 0 failed**.
- PostgreSQL tests use isolated schemas. The complete suite includes actual PostgreSQL reflection, constraint and DML checks, plus concurrent Phase 0 claim coverage. No database volume or source data was deleted.
- No live Upstox request was made during this review. The cached-result reconciliation used only the existing local database and saved response records.

## Remaining acceptance blockers

1. Capture the official NSE circular bytes locally, retain the original URL and SHA-256 object hash, and approve/implement the narrow source-provenance path needed to reconcile it with the existing `split_bonus_adjusted` policy. Do not alter the Upstox response.
2. Confirm the adjustment basis of the historical Upstox candles before applying the bonus factor, so the split is applied exactly once.
3. After those are resolved, run the authenticated local validation again, verify the resulting action linkage, price/volume factors, readiness, and idempotent rerun. No live pass is claimed here.

To capture the official circular as an immutable object from Windows PowerShell after resolving the source-scope decision:

~~~powershell
$sourceUri = 'https://nsearchives.nseindia.com/content/circulars/FAOP64621.pdf'
$capturePath = Join-Path 'data/reports' ("nse_faop64621_{0}.pdf" -f [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path (Split-Path $capturePath) | Out-Null
Invoke-WebRequest -Uri $sourceUri -OutFile $capturePath
$sourceBytes = [IO.File]::ReadAllBytes($capturePath)
if ($sourceBytes.Length -lt 4 -or [Text.Encoding]::ASCII.GetString($sourceBytes, 0, 4) -ne '%PDF') { throw 'NSE response is not a PDF.' }
$hash = (Get-FileHash -LiteralPath $capturePath -Algorithm SHA256).Hash.ToLowerInvariant()
$objectDirectory = Join-Path 'data/objects' $hash.Substring(0, 2)
$objectPath = Join-Path $objectDirectory $hash
New-Item -ItemType Directory -Force -Path $objectDirectory | Out-Null
if (Test-Path -LiteralPath $objectPath) {
    if ((Get-FileHash -LiteralPath $objectPath -Algorithm SHA256).Hash.ToLowerInvariant() -ne $hash) { throw 'Existing object does not match its SHA-256 key.' }
} else {
    Copy-Item -LiteralPath $capturePath -Destination $objectPath
}
"NSE source captured: $sourceUri; sha256=$hash; object=$objectPath"
~~~

This capture command stores source bytes only. It does not insert a corporate-action row or authorize an NSE adapter; retain the URL and circular reference, then reconcile the event through an approved provenance path.

## Phase 0 exit status

**NOT PASSED.** The provider returned real data and PostgreSQL is verified, but the expected bonus evidence and historical-candle adjustment basis are unresolved. The previous `passed` response is preserved as historical evidence and superseded for current readiness by the revalidation report above.
