"""Import exact, source-linked figures read from published results.

The hashed object is the captured extract. It is not the original filing bytes.
Structured NSE documents can instead use the existing filing collector.
"""

import argparse
import json
from calendar import monthrange
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import CollectionJob, Company, Instrument, SourceDocument
from app.services.canonical import canonical_json_bytes, digest_bytes
from app.services.financial_normalization import NORMALIZATION_POLICY_VERSION, _store_record
from app.storage.object_store import LocalObjectStore


EXCHANGE_HOSTS = {
    "nse": {"nsearchives.nseindia.com", "archives.nseindia.com", "nsearchives.nseindia.in"},
    "bse": {"www.bseindia.com", "bseindia.com"},
}
ISSUER_HOSTS = {
    "ABDL": {"www.abdindia.com", "abdindia.com", "cms.abdindia.com"},
    "BEML": {"www.bemlindia.in", "bemlindia.in"},
    "GESHIP": {"www.greatship.com", "greatship.com"},
    "SUNDARMFIN": {"sundaramfinance.in", "www.sundaramfinance.in"},
}
UNITS = {"INR crore": 10_000_000, "INR lakh": 100_000, "INR": 1, "INR/share": 1, "percent": 1}
SECTOR_PERCENTAGES = {"gross_non_performing_assets", "net_non_performing_assets", "capital_adequacy_ratio"}
CONCEPTS = {
    "revenue_from_operations", "net_profit", "profit_attributable_to_parent", "profit_before_tax",
    "eps_basic", "eps_diluted", "shareholders_equity", "total_assets", "current_liabilities",
    "total_debt", "long_term_debt", "short_term_debt", "cash_and_cash_equivalents",
    "operating_cash_flow", "ebitda", "ebit", "finance_costs", "depreciation_and_amortization", "other_income",
} | SECTOR_PERCENTAGES
BALANCE_CONCEPTS = {"shareholders_equity", "total_assets", "current_liabilities", "total_debt",
                    "long_term_debt", "short_term_debt", "cash_and_cash_equivalents"} | SECTOR_PERCENTAGES


def verified_instrument(db, symbol, isin, exchange="NSE"):
    if not isinstance(symbol, str) or symbol != symbol.strip().upper():
        raise ValueError("Use the exact exchange symbol")
    instruments = db.scalars(select(Instrument).where(
        Instrument.exchange == exchange, Instrument.segment == f"{exchange}_EQ",
        Instrument.instrument_type == "EQ", Instrument.active_in_latest_master.is_(True),
        Instrument.trading_symbol == symbol,
    )).all()
    if len(instruments) != 1 or instruments[0].company_isin != isin or db.get(Company, isin) is None:
        raise ValueError(f"{exchange} mapping does not uniquely verify {symbol} / {isin}")
    return instruments[0]


def _period(row):
    end = date.fromisoformat(row["period_end"])
    kind = row.get("period_type", "quarterly")
    if end.day != monthrange(end.year, end.month)[1] or end.month not in (3, 6, 9, 12):
        raise ValueError("Expected a fiscal quarter end")
    if kind == "annual" and end.month == 3:
        return date(end.year - 1, 4, 1), end, kind
    if kind == "point_in_time" and row["concept"] in BALANCE_CONCEPTS:
        return None, end, kind
    if kind == "quarterly":
        return date(end.year, end.month - 2, 1), end, kind
    raise ValueError("Expected an individual quarter or a March fiscal year")


def import_extract(db, store, exhibit):
    symbol, isin, url = (exhibit[key] for key in ("symbol", "isin", "url"))
    verified_instrument(db, symbol, isin)
    source = exhibit.get("source", "nse")
    parsed_url = urlsplit(url)
    hosts = ISSUER_HOSTS.get(symbol, set()) if source == "issuer" else EXCHANGE_HOSTS.get(source, set())
    if (parsed_url.scheme != "https" or parsed_url.netloc not in hosts
            or not parsed_url.path.strip("/") or parsed_url.query or parsed_url.fragment):
        raise ValueError(f"Unapproved source URL for {symbol}")
    if source == "bse":
        verified_instrument(db, exhibit["bse_symbol"], isin, "BSE")
    published = date.fromisoformat(exhibit["published"])
    basis = exhibit.get("basis", "consolidated")
    audit = exhibit.get("audit", "unaudited")
    if basis not in {"standalone", "consolidated"} or audit not in {"audited", "unaudited"}:
        raise ValueError("Invalid statement basis or audit status")

    values = {}
    for row in exhibit["rows"]:
        concept, label, unit = (row[key] for key in ("concept", "label", "unit"))
        start, end, kind = _period(row)
        value = Decimal(row["value"])
        is_eps = concept in {"eps_basic", "eps_diluted"}
        if (concept not in CONCEPTS or not label.strip() or unit not in UNITS
                or (unit == "INR/share") != is_eps or not value.is_finite()
                or (unit == "percent") != (concept in SECTOR_PERCENTAGES)
                or end > published or published > date.today()):
            raise ValueError(f"Invalid source fact for {symbol}: {concept}, {end}")
        key = concept, start, end, kind
        if key in values:
            raise ValueError(f"Duplicate source fact for {symbol}: {concept}, {end}")
        values[key] = label, unit, value
    if not values:
        raise ValueError("No extract rows")

    evidence = store.put_bytes(canonical_json_bytes(exhibit)).sha256
    identity = digest_bytes(canonical_json_bytes({"operation": "import_filing_extract", "evidence": evidence}))
    if db.scalar(select(CollectionJob.id).where(CollectionJob.idempotency_key == identity)):
        return 0
    latest_end = max(row[2] for row in values)
    job = CollectionJob(
        id=str(uuid4()), idempotency_key=identity, company_isin=isin, source=source,
        adapter_family="filing", operation="import_filing_extract", status="completed", attempts=0,
        scope={"source_url": url, "accounting_basis": basis, "symbol": symbol},
        requested_from_date=min(row[1] or row[2] for row in values), requested_to_date=latest_end,
        output_refs={"source_excerpt": evidence}, result_json={"row_count": len(values)},
    )
    db.add(job)
    db.flush()
    document = SourceDocument(
        id=str(uuid4()), collection_job_id=job.id, company_isin=isin,
        exchange="BSE" if source == "bse" else "NSE", source=source,
        source_document_id=f"excerpt:{evidence}", source_url=url, document_type="financial_filing_excerpt",
        reporting_period_label=f"Financial results to {latest_end}", period_end=latest_end,
        filing_date=published, audited_status=audit, accounting_basis=basis, revision_identity="original",
        content_sha256=evidence, storage_key=evidence, content_type="application/json", parse_status="parsed",
        metadata_json={"evidence_kind": "public_filing_excerpt", "issuer_identity_verified": True},
    )
    db.add(document)
    db.flush()
    for (concept, start, end, kind), (label, unit, value) in values.items():
        scale = Decimal(UNITS[unit])
        _store_record(db, {
            "company_isin": isin, "source": source, "financial_concept": concept, "original_concept": label,
            "original_value_raw": str(value), "original_numeric_value": value, "original_unit": unit,
            "scale_to_canonical": scale, "canonical_value": value * scale,
            "canonical_unit": unit if unit in {"INR/share", "percent"} else "INR",
            "currency": None if unit == "percent" else "INR",
            "accounting_basis": basis, "period_start": start, "period_end": end, "period_type": kind,
            "source_document_id": document.id, "source_fact_id": None, "source_job_id": job.id,
            "source_evidence_hash": evidence, "source_available_at": document.ingested_at,
            "source_publication_date": published, "revision_identity": "original",
            "source_dimensions": {"period_type": kind}, "validation_state": "normalized", "validation_issues": [],
            "source_ref": url, "normalization_policy_version": NORMALIZATION_POLICY_VERSION,
        })
    return len(values)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("extracts", type=Path, nargs="+")
    args = parser.parse_args()
    store = LocalObjectStore(get_settings().data_objects_dir)
    with SessionLocal() as db:
        for path in args.extracts:
            for exhibit in json.loads(path.read_text(encoding="utf-8-sig")):
                count = import_extract(db, store, exhibit)
                db.commit()
                print(exhibit["symbol"], exhibit["url"], count, "new rows", flush=True)


if __name__ == "__main__":
    main()
