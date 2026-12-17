import csv
import hashlib
import io
import json
import re
import sys
import zipfile
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import models
from app.config import get_settings
from app.core.errors import DataValidationError
from app.db import SessionLocal, init_db
from app.services.canonical import canonical_json_bytes
from app.storage.object_store import LocalObjectStore


MAX_ARCHIVE_BYTES = 50_000_000
MAX_EXPANDED_BYTES = 100_000_000
MAX_MEMBER_BYTES = 25_000_000
MAX_MEMBERS = 1_000
MAX_COMPRESSION_RATIO = 300
MINIMUM_MARKET_CAP_INR = Decimal("50000000000")
MAXIMUM_MARKET_CAP_INR = Decimal("1000000000000")
ARCHIVE_NAME = re.compile(r"^PR(?P<day>\d{2})(?P<month>\d{2})(?P<year>\d{2})\.zip$", re.I)
PRICE_HEADER = {
    "MKT", "SERIES", "SYMBOL", "SECURITY", "PREV_CL_PR", "OPEN_PRICE", "HIGH_PRICE", "LOW_PRICE",
    "CLOSE_PRICE", "NET_TRDVAL", "NET_TRDQTY", "IND_SEC", "CORP_IND", "TRADES", "HI_52_WK", "LO_52_WK",
}
CAP_HEADER = {
    "Trade Date", "Symbol", "Series", "Security Name", "Category", "Last Trade Date", "Face Value(Rs.)",
    "Issue Size", "Close Price/Paid up value(Rs.)", "Market Cap(Rs.)",
}
ACTION_HEADER = {
    "SERIES", "SYMBOL", "SECURITY", "RECORD_DT", "BC_STRT_DT", "BC_END_DT", "EX_DT", "ND_STRT_DT",
    "ND_END_DT", "PURPOSE",
}


def report_date_from_filename(filename: str) -> date:
    match = ARCHIVE_NAME.fullmatch(Path(filename).name)
    if not match or Path(filename).name != filename:
        raise DataValidationError("NSE report filename must match PRddMMyy.zip")
    year = int(match["year"])
    year += 2000 if year <= 69 else 1900
    try:
        return date(year, int(match["month"]), int(match["day"]))
    except ValueError as exc:
        raise DataValidationError("NSE report filename contains an invalid date") from exc


def _decimal(value: str, label: str) -> Decimal:
    raw = value.strip().replace("₹", "")
    if not raw or not re.fullmatch(r"-?(?:\d+|\d{1,3}(?:,\d{2})*,\d{3}|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", raw):
        raise DataValidationError(f"NSE report contains an invalid numeric {label}")
    try:
        result = Decimal(raw.replace(",", ""))
    except InvalidOperation as exc:
        raise DataValidationError(f"NSE report contains an invalid numeric {label}") from exc
    if not result.is_finite():
        raise DataValidationError(f"NSE report contains a non-finite {label}")
    return result


def _read_csv(body: bytes, expected_headers: set[str], member_name: str) -> list[dict[str, str]]:
    try:
        text = body.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text, newline=""))
        headers = [header.strip() if header else "" for header in (reader.fieldnames or [])]
    except (UnicodeDecodeError, csv.Error) as exc:
        raise DataValidationError(f"NSE member {member_name} is not a valid UTF-8 CSV") from exc
    if len(headers) != len(set(headers)) or set(headers) != expected_headers:
        raise DataValidationError(f"NSE member {member_name} has an unsupported or ambiguous header schema")
    rows = []
    try:
        for row in reader:
            if not row or all(not (value or "").strip() for value in row.values() if value is not None):
                continue
            if None in row or any(value is None for value in row.values()):
                raise DataValidationError(f"NSE member {member_name} has a malformed row width")
            rows.append({headers[index]: (row.get(reader.fieldnames[index]) or "").strip() for index in range(len(headers))})
    except csv.Error as exc:
        raise DataValidationError(f"NSE member {member_name} contains malformed CSV quoting") from exc
    return rows


def _member_report_date(name: str, prefix: str, expected: date) -> None:
    match = re.fullmatch(rf"{prefix}(\d{{2}})(\d{{2}})(\d{{4}})\.csv", name, re.I)
    if not match:
        raise DataValidationError(f"NSE member {name} has an invalid date-based filename")
    try:
        actual = date(int(match[3]), int(match[2]), int(match[1]))
    except ValueError as exc:
        raise DataValidationError(f"NSE member {name} contains an invalid report date") from exc
    if actual != expected:
        raise DataValidationError(f"NSE member {name} report date does not match its archive")


def _parse_members(filename: str, archive: bytes):
    report_date = report_date_from_filename(filename)
    if not archive or len(archive) > MAX_ARCHIVE_BYTES:
        raise DataValidationError("NSE report archive is empty or exceeds the 50 MB limit")
    try:
        zipped = zipfile.ZipFile(io.BytesIO(archive))
    except (zipfile.BadZipFile, OSError) as exc:
        raise DataValidationError("NSE report is not a readable ZIP archive") from exc
    with zipped:
        infos = zipped.infolist()
        if not infos or len(infos) > MAX_MEMBERS:
            raise DataValidationError("NSE report has an invalid member count")
        if sum(item.file_size for item in infos) > MAX_EXPANDED_BYTES:
            raise DataValidationError("NSE report exceeds the 100 MB expanded size limit")
        seen_names = set()
        for item in infos:
            name = item.filename
            if (not name or name in {".", ".."} or "/" in name or "\\" in name or ":" in name
                    or name.startswith(".") or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name)):
                raise DataValidationError("NSE report contains an unsafe member filename")
            if name.casefold() in seen_names:
                raise DataValidationError("NSE report contains duplicate member filenames")
            seen_names.add(name.casefold())
            if item.is_dir() or item.flag_bits & 1 or item.file_size > MAX_MEMBER_BYTES:
                raise DataValidationError("NSE report contains a directory, encrypted, or oversized member")
            if item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise DataValidationError("NSE report uses an unsupported compression method")
            if item.file_size > max(item.compress_size, 1) * MAX_COMPRESSION_RATIO:
                raise DataValidationError("NSE report member exceeds the decompression ratio limit")
        corrupt = zipped.testzip()
        if corrupt is not None:
            raise DataValidationError("NSE report failed member CRC validation")
        raw_members = {}
        inventory = []
        for item in infos:
            content = zipped.read(item)
            raw_members[item.filename] = content
            inventory.append({
                "name": item.filename, "size": item.file_size,
                "sha256": hashlib.sha256(content).hexdigest(), "status": "inventoried_only",
            })

    selected = {}
    for prefix in ("mcap", "pd", "bc"):
        found = [name for name in raw_members if name.lower().startswith(prefix)]
        if len(found) > 1:
            raise DataValidationError(f"NSE report contains multiple {prefix} members")
        if found:
            _member_report_date(found[0], prefix, report_date)
            selected[prefix] = found[0]
    parsed = {"market_cap": [], "daily_price": [], "corporate_action": []}
    counts = {
        "market_cap": {"source_rows": 0, "security_rows": 0, "summary_rows": 0, "listed_eq_rows": 0,
                        "rows_at_or_above_5000_crore": 0, "listed_eq_at_or_above_5000_crore": 0,
                        "rows_strictly_between_5000_and_100000_crore": 0,
                        "listed_eq_strictly_between_5000_and_100000_crore": 0,
                        "last_trade_date_unavailable_rows": 0, "duplicate_rows": 0},
        "daily_price": {"source_rows": 0, "security_rows": 0, "unsupported_rows": 0, "duplicate_rows": 0},
        "corporate_action": {"source_rows": 0, "security_rows": 0, "duplicate_rows": 0},
    }
    member_family = {"mcap": "market_cap", "pd": "daily_price", "bc": "corporate_action"}

    if "mcap" in selected:
        name = selected["mcap"]
        rows = _read_csv(raw_members[name], CAP_HEADER, name)
        counts["market_cap"]["source_rows"] = len(rows)
        hashes = set()
        for row in rows:
            try:
                trade_date = datetime.strptime(row["Trade Date"], "%d %b %Y").date() if row["Trade Date"] else None
            except ValueError as exc:
                raise DataValidationError(f"NSE member {name} contains an invalid trade date") from exc
            if trade_date != report_date:
                raise DataValidationError(f"NSE member {name} contains a row with a mismatched trade date")
            last_trade_raw = row["Last Trade Date"]
            try:
                last_trade_date = (datetime.strptime(last_trade_raw, "%d %b %Y").date()
                                   if last_trade_raw and last_trade_raw.casefold() != "not traded" else None)
            except ValueError as exc:
                raise DataValidationError(f"NSE member {name} contains an invalid last trade date") from exc
            if last_trade_date is None:
                counts["market_cap"]["last_trade_date_unavailable_rows"] += 1
            if last_trade_date is not None and last_trade_date > report_date:
                raise DataValidationError(f"NSE member {name} contains a future last trade date")
            symbol, series = row["Symbol"].strip(), row["Series"].strip()
            if not series and symbol.casefold() in {"listed", "permitted", "total"} and not row["Security Name"].strip():
                counts["market_cap"]["summary_rows"] += 1
                continue
            if not symbol or not series or not row["Security Name"].strip():
                raise DataValidationError(f"NSE member {name} contains a security row without identity fields")
            cap = _decimal(row["Market Cap(Rs.)"], "market capitalization")
            face_value = _decimal(row["Face Value(Rs.)"], "face value")
            issue_size = _decimal(row["Issue Size"], "issue size")
            close = _decimal(row["Close Price/Paid up value(Rs.)"], "close price")
            if min(cap, face_value, issue_size, close) < 0:
                raise DataValidationError(f"NSE member {name} contains a negative security value")
            if row["Category"] not in {"Listed", "Permitted"}:
                raise DataValidationError(f"NSE member {name} contains an unsupported capitalization category")
            identity = hashlib.sha256(canonical_json_bytes(row)).hexdigest()
            if identity in hashes:
                counts["market_cap"]["duplicate_rows"] += 1
                continue
            hashes.add(identity)
            if row["Category"] == "Listed" and series == "EQ":
                counts["market_cap"]["listed_eq_rows"] += 1
                if cap >= MINIMUM_MARKET_CAP_INR:
                    counts["market_cap"]["listed_eq_at_or_above_5000_crore"] += 1
                if MINIMUM_MARKET_CAP_INR < cap < MAXIMUM_MARKET_CAP_INR:
                    counts["market_cap"]["listed_eq_strictly_between_5000_and_100000_crore"] += 1
            if cap >= MINIMUM_MARKET_CAP_INR:
                counts["market_cap"]["rows_at_or_above_5000_crore"] += 1
            if MINIMUM_MARKET_CAP_INR < cap < MAXIMUM_MARKET_CAP_INR:
                counts["market_cap"]["rows_strictly_between_5000_and_100000_crore"] += 1
            parsed["market_cap"].append({
                "symbol": symbol, "series": series, "company_isin": None, "mapping_status": "unresolved",
                "market_cap_inr": cap if row["Category"] == "Listed" and series == "EQ" else None,
                "last_trade_date": last_trade_date,
                "row_sha256": identity, "row_payload": row,
            })
            counts["market_cap"]["security_rows"] += 1

    if "pd" in selected:
        name = selected["pd"]
        rows = _read_csv(raw_members[name], PRICE_HEADER, name)
        counts["daily_price"]["source_rows"] = len(rows)
        hashes = set()
        securities = {}
        for row in rows:
            symbol, series = row["SYMBOL"].strip(), row["SERIES"].strip()
            if not symbol or not series:
                counts["daily_price"]["unsupported_rows"] += 1
                continue
            values = {key: _decimal(row[key], key) for key in ("OPEN_PRICE", "HIGH_PRICE", "LOW_PRICE", "CLOSE_PRICE", "NET_TRDVAL", "NET_TRDQTY")}
            if (min(values[key] for key in ("OPEN_PRICE", "HIGH_PRICE", "LOW_PRICE", "CLOSE_PRICE")) <= 0
                    or min(values["NET_TRDVAL"], values["NET_TRDQTY"]) < 0
                    or values["HIGH_PRICE"] < max(values["OPEN_PRICE"], values["CLOSE_PRICE"], values["LOW_PRICE"])
                    or values["LOW_PRICE"] > min(values["OPEN_PRICE"], values["CLOSE_PRICE"], values["HIGH_PRICE"])):
                raise DataValidationError(f"NSE member {name} contains invalid OHLCV values")
            identity = hashlib.sha256(canonical_json_bytes(row)).hexdigest()
            if identity in hashes:
                counts["daily_price"]["duplicate_rows"] += 1
                continue
            security_key = (row["MKT"], series, symbol)
            if security_key in securities:
                raise DataValidationError(f"NSE member {name} has conflicting duplicate daily-price identities")
            hashes.add(identity)
            securities[security_key] = identity
            parsed["daily_price"].append({
                "symbol": symbol, "series": series, "company_isin": None, "mapping_status": "unresolved",
                "market_cap_inr": None, "row_sha256": identity, "row_payload": row,
            })
            counts["daily_price"]["security_rows"] += 1

    if "bc" in selected:
        name = selected["bc"]
        rows = _read_csv(raw_members[name], ACTION_HEADER, name)
        counts["corporate_action"]["source_rows"] = len(rows)
        hashes = set()
        for row in rows:
            if not row["SYMBOL"] or not row["SERIES"] or not row["SECURITY"] or not row["PURPOSE"]:
                raise DataValidationError(f"NSE member {name} contains a corporate-action row without identity or purpose")
            for key in ("RECORD_DT", "BC_STRT_DT", "BC_END_DT", "EX_DT", "ND_STRT_DT", "ND_END_DT"):
                if row[key]:
                    try:
                        date.fromisoformat(row[key])
                    except ValueError as exc:
                        raise DataValidationError(f"NSE member {name} contains an invalid {key} date") from exc
            identity = hashlib.sha256(canonical_json_bytes(row)).hexdigest()
            if identity in hashes:
                counts["corporate_action"]["duplicate_rows"] += 1
                continue
            hashes.add(identity)
            parsed["corporate_action"].append({
                "symbol": row["SYMBOL"], "series": row["SERIES"], "company_isin": None,
                "mapping_status": "unresolved", "market_cap_inr": None,
                "row_sha256": identity, "row_payload": row,
            })
            counts["corporate_action"]["security_rows"] += 1

    missing = [family for prefix, family in member_family.items() if prefix not in selected]
    for item in inventory:
        if item["name"] in selected.values():
            item["status"] = "validated_and_imported"
    return report_date, parsed, counts, inventory, missing


def import_nse_pr_archive(db, *, filename: str, archive: bytes, store: LocalObjectStore):
    report_date = report_date_from_filename(filename)
    if not archive or len(archive) > MAX_ARCHIVE_BYTES:
        raise DataValidationError("NSE report archive is empty or exceeds the 50 MB limit")
    archive_hash = hashlib.sha256(archive).hexdigest()
    existing = db.get(models.NSEReportImport, archive_hash)
    if existing is not None:
        return {"status": "already_imported", "archive_sha256": archive_hash,
                "report_date": existing.report_date.isoformat(), "family_counts": existing.family_counts}
    report_date, parsed, counts, inventory, missing = _parse_members(filename, archive)
    object_ref = store.put_bytes(archive)
    mappings = db.scalars(select(models.Instrument).where(
        models.Instrument.exchange == "NSE", models.Instrument.active_in_latest_master.is_(True),
    )).all()
    by_symbol = {}
    for instrument in mappings:
        by_symbol.setdefault(instrument.trading_symbol.upper(), []).append(instrument)
    records = []
    for family, rows in parsed.items():
        for row in rows:
            matches = {item.company_isin: item for item in by_symbol.get(row["symbol"].upper(), [])}
            if not matches:
                mapping_status = "unmapped"
            elif len(matches) > 1:
                mapping_status = "ambiguous"
            else:
                match = next(iter(matches.values()))
                if family == "market_cap" and match.instrument_type.upper() != "EQ":
                    mapping_status = "unsupported_instrument_type"
                else:
                    row["company_isin"] = match.company_isin
                    mapping_status = "mapped"
            row["mapping_status"] = mapping_status
            records.append(models.NSEReportRow(
                archive_sha256=archive_hash, report_date=report_date, family=family,
                row_sha256=row["row_sha256"], company_isin=row["company_isin"], symbol=row["symbol"],
                series=row["series"], mapping_status=mapping_status,
                market_cap_inr=row["market_cap_inr"], market_cap_last_trade_date=row.get("last_trade_date"),
                row_payload=row["row_payload"],
            ))
    issues = [f"missing_{family}_member" for family in missing]
    duplicate_total = sum(value.get("duplicate_rows", 0) for value in counts.values())
    if duplicate_total:
        issues.append(f"duplicate_source_rows_skipped:{duplicate_total}")
    unsupported_prices = counts["daily_price"]["unsupported_rows"]
    if unsupported_prices:
        issues.append(f"daily_price_rows_without_symbol_or_series:{unsupported_prices}")
    status = "completed" if not issues else "completed_with_issues"
    report = models.NSEReportImport(
        archive_sha256=archive_hash, report_date=report_date, filename=filename,
        object_path=object_ref.path, status=status, family_counts=counts,
        member_inventory=inventory, import_issues=issues,
    )
    try:
        db.add(report)
        db.add_all(records)
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.get(models.NSEReportImport, archive_hash)
        if existing is None:
            raise
        return {"status": "already_imported", "archive_sha256": archive_hash,
                "report_date": existing.report_date.isoformat(), "family_counts": existing.family_counts}
    except Exception:
        db.rollback()
        raise
    return {
        "status": status, "archive_sha256": archive_hash, "report_date": report_date.isoformat(),
        "family_counts": counts, "member_inventory": inventory, "import_issues": issues,
        "imported_row_count": len(records), "mapped_row_count": sum(row.company_isin is not None for row in records),
    }


def fetch_session_report(db, day, store):
    filename = f"PR{day:%d%m%y}.zip"
    url = "https://archives.nseindia.com/archives/equities/bhavcopy/pr/" + filename
    try:
        with httpx.stream("GET", url, timeout=12, follow_redirects=False) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes():
                if len(body) + len(chunk) > MAX_ARCHIVE_BYTES:
                    raise DataValidationError("NSE daily report exceeds archive size limit")
                body.extend(chunk)
        result = import_nse_pr_archive(db, filename=filename, archive=bytes(body), store=store)
        return {"url": url, "status": result["status"], "sha256": result["archive_sha256"]}
    except (httpx.HTTPError, OSError, DataValidationError, zipfile.BadZipFile) as exc:
        return {"url": url, "status": "unavailable", "error": type(exc).__name__,
                "http_status": exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None}


def import_nse_report_folder(folder: Path | None = None, *, session_factory=None, store=None):
    settings = get_settings()
    folder = Path(folder or settings.nse_report_imports_dir)
    session_factory = session_factory or SessionLocal
    store = store or LocalObjectStore(settings.data_objects_dir)
    if not folder.is_dir():
        return {"status": "folder_missing", "folder": str(folder), "reports": []}
    results = []
    for path in sorted(folder.rglob("*.zip")):
        if path.is_symlink():
            results.append({"filename": path.name, "status": "rejected", "error": "symbolic-link archive is not accepted"})
            continue
        try:
            if path.stat().st_size > MAX_ARCHIVE_BYTES:
                results.append({"filename": path.name, "status": "rejected", "error": "archive exceeds the 50 MB limit"})
                continue
            body = path.read_bytes()
            with session_factory() as db:
                result = import_nse_pr_archive(db, filename=path.name, archive=body, store=store)
            results.append({"filename": path.name, **result})
        except (DataValidationError, OSError, zipfile.BadZipFile) as exc:
            results.append({"filename": path.name, "status": "rejected", "error": str(exc)})
    return {"status": "completed" if all(row["status"] in {"completed", "already_imported"} for row in results) else "completed_with_issues",
            "folder": str(folder), "reports": results}


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] != "import-folder":
        raise SystemExit("usage: python -m app.services.nse_reports import-folder")
    init_db()
    print(json.dumps(import_nse_report_folder(), indent=2))
