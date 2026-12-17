import csv
import io
import os
import zipfile
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app import models
from app.core.errors import DataValidationError
from app.config import Settings
from app.db import Base
from app.services.nse_reports import _decimal, _parse_members, import_nse_pr_archive
from app.services.universe import universe_snapshot
from app.storage.object_store import LocalObjectStore


CAP_HEADER = [
    "Trade Date", "Symbol", "Series", "Security Name", "Category", "Last Trade Date", "Face Value(Rs.)",
    "Issue Size", "Close Price/Paid up value(Rs.)", "Market Cap(Rs.)",
]
PRICE_HEADER = [
    "MKT", "SERIES", "SYMBOL", "SECURITY", "PREV_CL_PR", "OPEN_PRICE", "HIGH_PRICE", "LOW_PRICE",
    "CLOSE_PRICE", "NET_TRDVAL", "NET_TRDQTY", "IND_SEC", "CORP_IND", "TRADES", "HI_52_WK", "LO_52_WK",
]
ACTION_HEADER = [
    "SERIES", "SYMBOL", "SECURITY", "RECORD_DT", "BC_STRT_DT", "BC_END_DT", "EX_DT", "ND_STRT_DT",
    "ND_END_DT", "PURPOSE",
]


def _csv(headers, rows):
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=headers, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode()


def _archive(*, cap="60000000000", close="100", last_trade="23 NOV 2026"):
    cap_row = dict(zip(CAP_HEADER, [
        "23 NOV 2026", "INFY", "EQ", "INFOSYS LIMITED", "Listed", last_trade, "5", "1000",
        close, cap,
    ]))
    permitted = dict(zip(CAP_HEADER, [
        "23 NOV 2026", "FUND", "EQ", "A SAMPLE FUND", "Permitted", last_trade, "1", "1000", "10", cap,
    ]))
    price_row = dict(zip(PRICE_HEADER, [
        "N", "EQ", "INFY", "INFOSYS LIMITED", "99", "100", "105", "98", "102", "5000", "50",
        "Y", " ", "10", "120", "80",
    ]))
    action_row = dict(zip(ACTION_HEADER, [
        "EQ", "INFY", "INFOSYS LIMITED", "2026-11-25", "", "", "2026-11-25", "", "", "DIVIDEND",
    ]))
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mcap23112026.csv", _csv(CAP_HEADER, [cap_row, permitted]))
        archive.writestr("pd23112026.csv", _csv(PRICE_HEADER, [price_row]))
        archive.writestr("bc23112026.csv", _csv(ACTION_HEADER, [action_row]))
        archive.writestr("readme.txt", "market report")
    return output.getvalue()


def _add_infy(db):
    db.add(models.Company(isin="INE009A01021", legal_name="Infosys Limited"))
    db.flush()
    db.add(models.Instrument(
        instrument_key="NSE_EQ|INFY", company_isin="INE009A01021", exchange="NSE", segment="NSE_EQ",
        instrument_type="EQ", trading_symbol="INFY", name="INFOSYS LIMITED", active_in_latest_master=True,
        symbol_history=[], instrument_master_object_hash="a" * 64, source="upstox",
    ))
    db.flush()


def test_supplied_nse_report_matches_report_row_baseline():
    path = Path("data/imports/nse/2026-11-23/PR231126.zip")
    report_date, parsed, counts, inventory, missing = _parse_members(path.name, path.read_bytes())
    assert report_date == date(2026, 11, 23)
    assert counts["market_cap"]["security_rows"] == 3254
    assert counts["market_cap"]["listed_eq_rows"] == 2203
    assert counts["market_cap"]["rows_at_or_above_5000_crore"] == 840
    assert counts["market_cap"]["listed_eq_at_or_above_5000_crore"] == 802
    assert counts["market_cap"]["listed_eq_strictly_between_5000_and_100000_crore"] == 683
    assert counts["daily_price"]["security_rows"] == 3755
    assert counts["corporate_action"]["security_rows"] == 110
    assert not missing
    assert len(inventory) == 14
    assert all(item["sha256"] for item in inventory)
    cap_rows = {row["symbol"]: row["market_cap_inr"] / Decimal("10000000")
                for row in parsed["market_cap"] if row["market_cap_inr"] is not None}
    for symbol, crore in {
        "BHARTIARTL": "1328290.65", "HDFCBANK": "1260777.74", "INFY": "447785.37",
        "SUNPHARMA": "446276.30", "NTPC": "305881.33",
    }.items():
        assert cap_rows[symbol].quantize(Decimal("0.01")) == Decimal(crore)
    infosys = next(row["row_payload"] for row in parsed["daily_price"] if row["symbol"] == "INFY")
    assert (infosys["OPEN_PRICE"], infosys["HIGH_PRICE"], infosys["LOW_PRICE"], infosys["CLOSE_PRICE"], infosys["NET_TRDQTY"]) == (
        "1114.10", "1132.40", "1100.00", "1103.40", "12339881",
    )


def test_archive_persistence_maps_isin_preserves_raw_evidence_and_is_idempotent(db, tmp_path):
    _add_infy(db)
    archive = _archive()
    store = LocalObjectStore(tmp_path / "objects")
    result = import_nse_pr_archive(db, filename="PR231126.zip", archive=archive, store=store)
    repeated = import_nse_pr_archive(db, filename="PR231126.zip", archive=archive, store=store)
    assert result["status"] == "completed"
    assert result["mapped_row_count"] == 3
    assert repeated["status"] == "already_imported"
    assert repeated["archive_sha256"] == result["archive_sha256"]
    report = db.get(models.NSEReportImport, result["archive_sha256"])
    assert report.object_path
    assert store.read_bytes(result["archive_sha256"]) == archive
    rows = db.scalars(select(models.NSEReportRow).where(
        models.NSEReportRow.archive_sha256 == result["archive_sha256"],
    )).all()
    infy_cap = next(row for row in rows if row.family == "market_cap" and row.symbol == "INFY")
    permitted_cap = next(row for row in rows if row.family == "market_cap" and row.symbol == "FUND")
    assert infy_cap.company_isin == "INE009A01021"
    assert infy_cap.market_cap_inr == Decimal("60000000000")
    assert permitted_cap.market_cap_inr is None
    assert all(row.company_isin == "INE009A01021" for row in rows if row.family != "market_cap")


def test_nse_market_cap_gates_universe_and_stale_reports_do_not_qualify(db, tmp_path):
    _add_infy(db)
    import_nse_pr_archive(
        db, filename="PR231126.zip", archive=_archive(cap="60000000000"),
        store=LocalObjectStore(tmp_path / "objects"),
    )
    settings = Settings(data_objects_dir=tmp_path / "objects", nse_market_cap_max_age_days=7)
    fresh = universe_snapshot(
        db, isins=["INE009A01021"], now=datetime(2026, 11, 24, tzinfo=timezone.utc), settings=settings,
    )["items"][0]
    stale = universe_snapshot(
        db, isins=["INE009A01021"], now=datetime(2026, 12, 5, tzinfo=timezone.utc), settings=settings,
    )["items"][0]
    assert fresh["market_cap_inr"] == "60000000000.0000"
    assert fresh["market_cap_source"] == "nse_pr_market_cap"
    assert fresh["market_cap_report_date"] == "2026-11-23"
    assert fresh["eligible"] is True
    assert stale["market_cap_status"] == "stale"
    assert stale["market_cap_inr"] == "60000000000.0000"
    assert stale["eligible"] is False


def test_multiple_eligible_listing_rows_are_not_chosen_or_summed(db, tmp_path):
    _add_infy(db)
    db.add(models.Instrument(
        instrument_key="NSE_EQ|INFYB", company_isin="INE009A01021", exchange="NSE", segment="NSE_EQ",
        instrument_type="EQ", trading_symbol="INFYB", name="INFOSYS LIMITED CLASS B", active_in_latest_master=True,
        symbol_history=[], instrument_master_object_hash="b" * 64, source="upstox",
    ))
    original = _archive()
    source, output = zipfile.ZipFile(io.BytesIO(original)), io.BytesIO()
    with source, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as changed:
        for name in source.namelist():
            content = source.read(name)
            if name == "mcap23112026.csv":
                rows = list(csv.DictReader(io.StringIO(content.decode())))
                extra = dict(rows[0], **{"Symbol": "INFYB", "Security Name": "INFOSYS CLASS B"})
                content = _csv(CAP_HEADER, [*rows, extra])
            changed.writestr(name, content)
    import_nse_pr_archive(
        db, filename="PR231126.zip", archive=output.getvalue(), store=LocalObjectStore(tmp_path / "objects"),
    )
    result = universe_snapshot(
        db, isins=["INE009A01021"], now=datetime(2026, 11, 24, tzinfo=timezone.utc),
        settings=Settings(data_objects_dir=tmp_path / "objects"),
    )["items"][0]
    assert result["market_cap_status"] == "needs_review"
    assert result["market_cap_inr"] is None
    assert result["eligible"] is False


def test_market_cap_with_old_last_trade_date_is_stale(db, tmp_path):
    _add_infy(db)
    import_nse_pr_archive(
        db, filename="PR231126.zip", archive=_archive(last_trade="20 NOV 2026"),
        store=LocalObjectStore(tmp_path / "objects"),
    )
    result = universe_snapshot(
        db, isins=["INE009A01021"], now=datetime(2026, 11, 24, tzinfo=timezone.utc),
        settings=Settings(data_objects_dir=tmp_path / "objects"),
    )["items"][0]
    assert result["market_cap_status"] == "stale"
    assert result["market_cap_reason"] == "The capitalization is based on a price not traded on the report date."
    assert result["market_cap_last_trade_date"] == "2026-11-20"
    assert result["eligible"] is False


def test_same_date_source_revision_is_retained_separately(db, tmp_path):
    _add_infy(db)
    store = LocalObjectStore(tmp_path / "objects")
    first = import_nse_pr_archive(db, filename="PR231126.zip", archive=_archive(close="100"), store=store)
    second = import_nse_pr_archive(db, filename="PR231126.zip", archive=_archive(close="101"), store=store)
    assert first["archive_sha256"] != second["archive_sha256"]
    reports = db.scalars(select(models.NSEReportImport).order_by(models.NSEReportImport.archive_sha256)).all()
    assert len(reports) == 2
    assert {item.report_date for item in reports} == {date(2026, 11, 23)}


def test_rejects_unsafe_member_names_without_extracting(db, tmp_path):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("../PR23112026.csv", "bad")
    with pytest.raises(DataValidationError, match="unsafe member filename"):
        import_nse_pr_archive(
            db, filename="PR231126.zip", archive=output.getvalue(), store=LocalObjectStore(tmp_path / "objects"),
        )
    assert not (tmp_path / "PR23112026.csv").exists()


@pytest.mark.parametrize("filename", ["PR321126.zip", "PR231336.zip", "../PR231126.zip", "sample.zip"])
def test_rejects_invalid_archive_filename(filename):
    from app.services.nse_reports import report_date_from_filename

    with pytest.raises(DataValidationError):
        report_date_from_filename(filename)


def test_rejects_member_date_and_schema_mismatch(db, tmp_path):
    original = _archive()
    source = zipfile.ZipFile(io.BytesIO(original))
    output = io.BytesIO()
    with source, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as changed:
        for name in source.namelist():
            content = source.read(name)
            if name == "pd23112026.csv":
                content = content.replace(b"CLOSE_PRICE", b"CLOSE_BAD")
            changed.writestr(name, content)
    archive = output.getvalue()
    with pytest.raises(DataValidationError, match="schema"):
        import_nse_pr_archive(
            db, filename="PR231126.zip", archive=archive, store=LocalObjectStore(tmp_path / "objects"),
        )


def test_conflicting_duplicate_daily_price_rows_are_rejected(db, tmp_path):
    original, output = _archive(), io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(original)) as source, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as changed:
        for name in source.namelist():
            content = source.read(name)
            if name == "pd23112026.csv":
                row = dict(zip(PRICE_HEADER, [
                    "N", "EQ", "INFY", "INFOSYS LIMITED", "99", "100", "105", "98", "103", "5200", "51",
                    "Y", " ", "10", "120", "80",
                ]))
                content += _csv(PRICE_HEADER, [row]).split(b"\n", 1)[1]
            changed.writestr(name, content)
    with pytest.raises(DataValidationError, match="conflicting duplicate"):
        import_nse_pr_archive(
            db, filename="PR231126.zip", archive=output.getvalue(), store=LocalObjectStore(tmp_path / "objects"),
        )


def test_indian_grouping_is_parsed_without_rescaling():
    assert _decimal("1,23,456.78", "test") == Decimal("123456.78")


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_archive_import_persists_source_rows_once(tmp_path):
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"nse_archive_test_{uuid4().hex}"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        with sessions() as db:
            _add_infy(db)
            archive = _archive()
            store = LocalObjectStore(tmp_path / "objects")
            first = import_nse_pr_archive(db, filename="PR231126.zip", archive=archive, store=store)
            second = import_nse_pr_archive(db, filename="PR231126.zip", archive=archive, store=store)
            assert first["status"] == "completed"
            assert second["status"] == "already_imported"
            assert db.scalar(select(func.count()).select_from(models.NSEReportImport)) == 1
            assert db.scalar(select(func.count()).select_from(models.NSEReportRow)) == 4
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()

