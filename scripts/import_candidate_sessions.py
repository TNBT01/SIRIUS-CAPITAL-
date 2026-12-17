"""Append one missing NSE session after exact overlap with the stored Upstox series."""

import argparse
import csv
import io
import json
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

import httpx
from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import CollectionJob, Company, MarketCandleRaw
from app.schemas import Candle
from app.services.canonical import canonical_json_bytes, digest_bytes
from app.services.exchange_calendar import latest_completed_session
from app.services.market_candles import persist_raw_candles
from app.storage.object_store import LocalObjectStore
from scripts.import_candidate_financials import verified_instrument


from app.services.market_session import NSE_ARCHIVE, _bhavcopy, _latest_upstox, import_session


def _valid_quote_url(exhibit, source):
    symbol = exhibit["symbol"]
    url = urlsplit(exhibit["url"])
    if url.scheme != "https" or url.fragment:
        return False
    path = url.path.rstrip("/").casefold()
    ticker = symbol.casefold()
    if source == "yahoo":
        return url.netloc == "finance.yahoo.com" and path == f"/quote/{ticker}.ns/history"
    if url.netloc == "www.equitypandit.com":
        return path == f"/historical-data/{ticker}"
    if url.netloc == "stockexact.com":
        return path == f"/stocks/{ticker}/share-price-history"
    if url.netloc == "markets.ft.markitdigital.com":
        return (path == "/data/equities/tearsheet/historical"
                and parse_qs(url.query) == {"s": [f"{symbol}:NSI"]})
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("identities", type=Path)
    parser.add_argument("--yahoo-extracts", type=Path)
    parser.add_argument("--secondary-extracts", type=Path)
    parser.add_argument("--archive-directory", type=Path, default=Path("data/imports/nse"))
    args = parser.parse_args()
    identities = {(x["symbol"], x["isin"]) for x in json.loads(args.identities.read_text(encoding="utf-8-sig"))}
    quote_sets = {}
    for source, path in (("yahoo", args.yahoo_extracts), ("secondary_eod", args.secondary_extracts)):
        if path:
            quotes = json.loads(path.read_text(encoding="utf-8-sig"))
            quote_sets[source] = {(x["symbol"], x["isin"]): x for x in quotes}
            identities |= quote_sets[source].keys()
    store = LocalObjectStore(get_settings().data_objects_dir)
    archives = {}
    with SessionLocal() as db:
        latest = latest_completed_session(db, exchange="NSE", segment="NSE_EQ")
        target = date.fromisoformat(latest["session_date"])

        def archive(day):
            if day not in archives:
                try:
                    archives[day] = _bhavcopy(day, store, args.archive_directory)
                except (BadZipFile, KeyError, httpx.HTTPError, OSError, ValueError) as exc:
                    archives[day] = ({}, None)
                    print(f"NSE bhavcopy {day}: {type(exc).__name__}: {exc}", flush=True)
            return archives[day]

        for symbol, isin in sorted(identities):
            instrument = verified_instrument(db, symbol, isin)
            overlap = _latest_upstox(db, instrument)
            if overlap is None or overlap.candle_date >= target:
                print(symbol, "current Upstox candle or no overlap", flush=True)
                continue
            key = symbol, isin
            today_rows, today_digest = archive(target)
            sources = []
            if key in today_rows:
                prior_rows, prior_digest = archive(overlap.candle_date)
                if key in prior_rows:
                    provenance = {"source": "NSE UDiFF", "session_archive": today_digest,
                                  "overlap_archive": prior_digest, "symbol": symbol, "isin": isin}
                    evidence = store.put_bytes(canonical_json_bytes(provenance)).sha256
                    url = f"{NSE_ARCHIVE}BhavCopy_NSE_CM_0_0_0_{target:%Y%m%d}_F_0000.csv.zip"
                    sources.append(("nse_bhavcopy", [prior_rows[key], today_rows[key]], evidence, url))
            for source, quotes in quote_sets.items():
                exhibit = quotes.get(key)
                if exhibit and _valid_quote_url(exhibit, source):
                    evidence = store.put_bytes(canonical_json_bytes(exhibit)).sha256
                    sources.append((source, exhibit["rows"], evidence, exhibit["url"]))
            for source, pair, evidence, url in sources:
                try:
                    count = import_session(db, instrument, target=target, overlap=overlap, pair=pair,
                                           source=source, evidence=evidence, source_url=url)
                    db.commit()
                    print(symbol, source, count, "new candle", flush=True)
                    break
                except ValueError as exc:
                    db.rollback()
                    print(symbol, source, str(exc), flush=True)
            else:
                print(symbol, "no compatible session source", flush=True)


if __name__ == "__main__":
    main()
