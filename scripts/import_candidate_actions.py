"""Save observed public corporate-action rows for the November 2026 candidate review."""

import json

from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import CorporateAction
from app.services.canonical import canonical_json_bytes
from app.services.corporate_actions import corporate_action_identity_fingerprint, normalize_action
from app.storage.object_store import LocalObjectStore
from scripts.import_candidate_financials import verified_instrument


# The ex-dates are explicitly printed in the linked tables or circular, independent of record dates.
EVENTS = (
    ("HBLENGINE", "INE292B01021", "nse", "Dividend - INR 1 per share", None,
     "2026-09-11", "2026-09-11", "https://www.nseindia.in/companies-listing/corporate-filings-actions?symbol=HBLENGINE", None),
    ("POWERMECH", "INE211R01019", "nse", "Dividend - INR 1.50 per share", None,
     "2026-09-10", "2026-09-10", "https://www.nseindia.in/get-quote/equity/POWERMECH/Power-Mech-Projects-Limited",
     "https://nsearchives.nseindia.com/annual_reports/AR_30689_POWERMECH_2025_2026_A_8755229_26082026221745.pdf"),
    ("BEML", "INE258A01024", "secondary_corporate_actions", "Final dividend - INR 12.28 per share", None,
     "2026-09-22", "2026-09-22", "https://groww.in/stocks/beml-ltd",
     "https://nsearchives.nseindia.com/corporate/BEML_03092026181930_SE_Notice_signed_0309.pdf"),
    ("GESHIP", "INE017A01032", "secondary_corporate_actions", "Interim dividend - INR 14.40 per share", None,
     "2026-11-13", "2026-11-13", "https://stockanalysis.com/quote/nse/GESHIP/dividend/",
     "https://nsearchives.nseindia.com/corporate/GESHIP_06112026164828_bmoutcomelettertobefiled.pdf"),
    ("MANORAMA", "INE00VM01036", "secondary_corporate_actions", "Final dividend - INR 0.80 per share", None,
     "2026-09-11", "2026-09-14", "https://www.financialexpress.com/market/manorama-industries-ltd-share-price/dividend/",
     "https://nsearchives.nseindia.com/corporate/MANORAMA_22092026210937_signedscrutinizerreport.pdf"),
    ("CUPID", "INE509F01029", "bse", "Bonus issue - 4 bonus shares for every 1 existing share", "4:1",
     "2026-03-09", "2026-03-09", "https://ebs.publicnow.com/view/36AC1FCB7829979799AADEF6A41CD56194DC0A2F",
     "https://nsearchives.nseindia.com/corporate/CUPID_02032026165927_Record_Date_and_Deemed_Allotment_Date_Intimation.pdf"),
)


def main():
    store = LocalObjectStore(get_settings().data_objects_dir)
    outcomes = []
    with SessionLocal() as db:
        for symbol, isin, source, purpose, ratio, ex_date, record_date, url, issuer_filing_url in EVENTS:
            verified_instrument(db, symbol, isin)
            raw = {"symbol": symbol, "isin": isin, "name": purpose, "ratio": ratio,
                   "source_url": url, "issuer_filing_url": issuer_filing_url,
                   "evidence_kind": "public_source_excerpt",
                   "event_details": [{"name": "Ex Date", "value": ex_date},
                                     {"name": "Record Date", "value": record_date},
                                     {"name": "Purpose", "value": purpose}]}
            if source == "bse":
                raw.update(bse_scrip_code="530843", exchange_identity_source_url=
                           "https://nsearchives.nseindia.com/corporate/ixbrl/INTEGRATED_FILING_INDAS_212437_11112026184430_iXBRL_WEB.html")
            event = normalize_action(raw)
            if not event.ex_date or event.ex_date.isoformat() != ex_date:
                raise ValueError(f"Unusable corporate-action date for {symbol}")
            identity = corporate_action_identity_fingerprint(isin, source, raw)
            existing = db.scalar(select(CorporateAction.id).where(CorporateAction.event_fingerprint == identity))
            if existing is None:
                evidence = store.put_bytes(canonical_json_bytes(raw))
                db.add(CorporateAction(
                    company_isin=isin, source=source, event_fingerprint=identity,
                    raw_event_type=event.raw_event_type, event_type=event.event_type,
                    ratio_raw=event.ratio_raw, normalized_share_multiplier=event.share_multiplier,
                    ratio_convention=event.ratio_convention, ex_date=event.ex_date, record_date=event.record_date,
                    verification_state=event.verification_state, raw_event=raw, evidence_object_hash=evidence.sha256,
                ))
            outcomes.append({"symbol": symbol, "ex_date": ex_date, "source": source,
                             "event_type": event.event_type, "status": "persisted" if existing is None else "existed"})
        db.commit()
    print(json.dumps(outcomes, indent=2))


if __name__ == "__main__":
    main()
