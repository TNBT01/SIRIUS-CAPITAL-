# Structured financial recovery

The collector now discovers official BSE historical results, integrated financial results and shareholding catalogs as JSON, plus NSE annual/quarterly results and shareholding catalogs. It resolves request identities against retained instrument masters, retains index hashes, and queues allowlisted XBRL/HTML attachments through the existing worker. Exchange catalogs and XML jobs precede PDFs. PDF validation failures retain their reasons and schedule idempotent authorized source alternatives. Access denials are never bypassed.

## Repository evaluation

- [Ananke](https://github.com/prizrakresearch/ananke): useful BSE historical-registry and period-context reference. No explicit repository license was established; no implementation was copied. SIRIUS retains its own provenance and validation engines and does not adopt the project's derived-row or unmapped-total aggregation behavior.
- [NSE/BSE extraction](https://github.com/Jayadityas/Financial-results-extraction-using-NSE-BSE-APIs): MIT-licensed discovery reference for financial and ownership XBRL endpoints. Public field layouts informed the adapters; browser impersonation, cookie bootstrapping and access-restriction escalation were not adopted.
- [Arelle](https://github.com/Arelle/Arelle): Apache-2.0 XBRL validation platform, supporting inline XBRL and OIM JSON/CSV. It is a potential taxonomy-validation dependency, not a source of filings. The existing bounded instance parser remains in use; no untrusted remote taxonomy resolution was enabled.
- [TejHQ](https://github.com/tejhq/tej-bazaar): market-price and corporate-action pipeline. It does not supply the missing company statements. No TejHQ adjusted prices or adjustment policy was imported.

## Evidence alignment

Some Upstox summary revenue rows match explicit total income rather than detailed sales. The normalizer excludes such a summary from sales qualification only when the same source job, basis and exact reporting period contain unique detailed revenue, total income and other income records, with exact arithmetic proving the relationship. Values and records are preserved; the summary is marked needs_review with input-record IDs and the formula. Conflicting values without this proof remain unresolved. Numeric qualification thresholds are unchanged.

## Current external limitation

Direct outbound source and GitHub API requests from this execution environment returned WinError 10013 before HTTP. This establishes a local socket-permission failure, not provider unavailability. Repository inspection used the web tool. Live availability of the new adapters and increased filing-fact counts remain unverified. New source code needs a normal application deployment to be used by already-running processes; no worker was restarted or duplicated for this change.
