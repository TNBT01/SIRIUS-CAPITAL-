"""Verified first NSE listing dates used to bound historical requests."""
import csv
import io
import re
from datetime import datetime

import httpx
from sqlalchemy import select

from app.core.errors import DataValidationError
from app.models import NSEListingRegister
from app.services.instruments import _insert_for_dialect

URL = "https://archives.nseindia.com/content/equities/EQUITY_L.csv"


def parse_register(body):
    rows = csv.DictReader(io.StringIO(body.decode("utf-8-sig")))
    rows.fieldnames = [name.strip() for name in rows.fieldnames or []]
    if not {"SYMBOL", "ISIN NUMBER", "SERIES", "DATE OF LISTING"} <= set(rows.fieldnames):
        raise DataValidationError("NSE listing register lacks required columns")
    listings = {}
    for row in rows:
        if row["SERIES"].strip() != "EQ":
            continue
        isin = row["ISIN NUMBER"].strip()
        symbol = row["SYMBOL"].strip()
        if not re.fullmatch(r"IN[A-Z0-9]{10}", isin) or not symbol:
            raise DataValidationError("Invalid NSE equity register identity")
        if isin in listings:
            raise DataValidationError("Ambiguous NSE listing register ISIN")
        listed = datetime.strptime(row["DATE OF LISTING"].strip(), "%d-%b-%Y").date()
        listings[isin] = {"symbol": symbol, "listed": listed.isoformat()}
    if not listings:
        raise DataValidationError("Empty NSE listing register")
    return listings


def refresh_register(db, store):
    try:
        body = bytearray()
        with httpx.stream("GET", URL, timeout=15, follow_redirects=False) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes(chunk_size=65536):
                if len(body) + len(chunk) > 2_000_000:
                    raise DataValidationError("Oversized NSE listing register")
                body.extend(chunk)
        listings = parse_register(bytes(body))
        digest = store.put_bytes(bytes(body)).sha256
        db.execute(_insert_for_dialect(db, NSEListingRegister.__table__).values(
            content_sha256=digest, source_url=URL, listings=listings,
        ).on_conflict_do_nothing(index_elements=["content_sha256"]))
        db.commit()
        return {"status": "available", "sha256": digest, "rows": len(listings)}
    except (httpx.HTTPError, DataValidationError, ValueError, OSError) as exc:
        return {"status": "unavailable", "error": type(exc).__name__,
                "http_status": exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None}


def latest_register(db):
    return db.scalar(select(NSEListingRegister).order_by(NSEListingRegister.observed_at.desc()).limit(1))


def listed_since(register, isin, symbol):
    row = register.listings.get(isin) if register else None
    return row["listed"] if row and row["symbol"] == symbol else None
