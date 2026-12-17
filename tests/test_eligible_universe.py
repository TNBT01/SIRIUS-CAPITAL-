import gzip
import json
from datetime import date, datetime, timezone
from decimal import Decimal

from app.config import Settings
from app.models import CollectionJob, Company, NSEReportImport, NSEReportRow
from app.services.universe import activate_eligible_universe, eligible_company_directory, universe_snapshot
from app.storage.object_store import LocalObjectStore


NOW = datetime(2026, 11, 23, 12, tzinfo=timezone.utc)


def _setup(db, tmp_path):
    report_hash = "a" * 64
    master_rows = [
        {"isin": "INE000A01010", "exchange": "NSE", "segment": "NSE_EQ", "instrument_type": "EQ",
         "instrument_key": "NSE_EQ|INE000A01010", "trading_symbol": "LOW", "name": "LOW COMPANY"},
        {"isin": "INE001A01011", "exchange": "NSE", "segment": "NSE_EQ", "instrument_type": "EQ",
         "instrument_key": "NSE_EQ|INE001A01011", "trading_symbol": "MID", "name": "MID COMPANY"},
        {"isin": "INE002A01012", "exchange": "NSE", "segment": "NSE_EQ", "instrument_type": "EQ",
         "instrument_key": "NSE_EQ|INE002A01012", "trading_symbol": "CEIL", "name": "CEILING COMPANY"},
    ]
    store = LocalObjectStore(tmp_path / "objects")
    master_ref = store.put_bytes(gzip.compress(json.dumps(master_rows).encode()))
    db.add(Company(isin="INE000A01010", legal_name="Existing low company"))
    db.add(NSEReportImport(
        archive_sha256=report_hash, report_date=date(2026, 11, 23), filename="PR231126.zip",
        object_path="reports/" + report_hash, status="completed",
        family_counts={"market_cap": {"security_rows": 4, "listed_eq_rows": 4}},
        member_inventory=[], import_issues=[],
    ))
    db.flush()
    caps = [
        ("LOW", "INE000A01010", "LOW COMPANY", "50000000000"),
        ("MID", "INE001A01011", "MID COMPANY", "50000000001"),
        ("CEIL", "INE002A01012", "CEILING COMPANY", "1000000000000"),
        ("MISSING", None, "MISSING COMPANY", "90000000000"),
    ]
    db.add_all(NSEReportRow(
        archive_sha256=report_hash, report_date=date(2026, 11, 23), family="market_cap",
        row_sha256=str(index + 1).zfill(64), company_isin=isin, symbol=symbol, series="EQ",
        mapping_status="unmapped", market_cap_inr=Decimal(cap), market_cap_last_trade_date=None,
        row_payload={"Category": "Listed", "Security Name": name, "Last Trade Date": "23 NOV 2026"},
    ) for index, (symbol, isin, name, cap) in enumerate(caps))
    db.add(CollectionJob(
        id="master-job", idempotency_key="b" * 64, company_isin="INE000A01010", source="upstox",
        adapter_family="market_data", operation="refresh_instrument_mappings", scope={"company_isin": "INE000A01010"},
        requested_from_date=date(2026, 11, 23), requested_to_date=date(2026, 11, 23), attempts=1,
        status="completed", output_refs={}, result_json={"instrument_masters": {"NSE": {
            "object_hash": master_ref.sha256, "collected_at": NOW.isoformat(),
        }}}, created_at=NOW, updated_at=NOW,
    ))
    db.commit()
    return Settings(data_objects_dir=tmp_path / "objects")


def test_activation_maps_local_evidence_and_enforces_exclusive_cap_bounds(db, tmp_path):
    settings = _setup(db, tmp_path)

    result = activate_eligible_universe(db, settings=settings)
    snapshot = universe_snapshot(
        db, isins=["INE001A01011"], now=NOW, settings=settings,
        market_cap_report_date=date(2026, 11, 23),
    )

    assert result["listed_eq_security_count"] == 4
    assert result["mapped_listed_eq_security_count"] == 3
    assert result["unresolved_listed_eq_identity_count"] == 1
    assert result["eligible_security_count"] == 2
    assert result["eligible_company_count"] == 1
    assert result["eligible_unresolved_identity_count"] == 1
    assert result["created_company_count"] == 2
    assert result["created_instrument_mapping_count"] == 3
    assert db.get(Company, "INE000A01010").legal_name == "Existing low company"
    assert snapshot["items"][0]["capitalization_eligible"] is True
    assert snapshot["items"][0]["collection_ready"] is True
    assert snapshot["items"][0]["technical_screening_ready"] is False


def test_eligible_directory_is_unique_searchable_and_paginated(db, tmp_path):
    settings = _setup(db, tmp_path)
    activate_eligible_universe(db, settings=settings)

    page = eligible_company_directory(db, limit=1, offset=0, settings=settings, now=NOW)
    next_page = eligible_company_directory(db, limit=1, offset=1, settings=settings, now=NOW)
    searched = eligible_company_directory(db, limit=10, search="MID", settings=settings, now=NOW)
    absent = eligible_company_directory(db, limit=10, search="NO MATCH", settings=settings, now=NOW)

    assert page["source_report_date"] == "2026-11-23"
    assert page["eligible_security_count"] == 2
    assert page["eligible_company_count"] == 1
    assert page["registered_mapped_company_count"] == 3
    assert page["eligible_registered_mapped_company_count"] == 1
    assert page["unresolved_identity_count"] == 1
    assert page["market_cap_coverage_count"] == 4
    assert page["total"] == 1 and page["items"][0]["symbol"] == "MID"
    assert page["items"][0]["historical_data_status"] == "not_collected"
    assert page["items"][0]["screening_readiness"] == "not_verified"
    assert next_page["items"] == []
    assert searched["total"] == 1 and searched["items"][0]["company_isin"] == "INE001A01011"
    assert absent["total"] == 0 and absent["items"] == []
