"""Append one missing NSE session after exact overlap with the stored Upstox series."""

from collections import Counter
import csv
import io
from functools import lru_cache
from datetime import date, datetime, timezone
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

import httpx
from sqlalchemy import select

from app.models import CollectionJob, Company, Instrument, MarketCandleRaw
from app.schemas import Candle
from app.services.canonical import canonical_json_bytes, digest_bytes
from app.services.market_candles import persist_raw_candles


FIELDS = ("open", "high", "low", "close", "volume")
UDIFF_FIELDS = dict(zip(FIELDS, ("OpnPric", "HghPric", "LwPric", "ClsPric", "TtlTradgVol")))
NSE_ARCHIVE = "https://archives.nseindia.com/content/cm/"
OPERATION = "collect_compatible_session_candles"
BASIS = "exact_ohlcv_overlap_with_upstox"
FALLBACK_SOURCES = {"yahoo", "nse_bhavcopy", "secondary_eod"}


def _bhavcopy(day, store, directory, *, retained_hash=None):
    filename = f"BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv"
    local = directory / f"{filename}.zip"
    receipt = store.root / "nse-session-index" / (day.isoformat() + ".sha256")
    if local.is_file():
        if local.stat().st_size > 5_000_000:
            raise ValueError("NSE archive exceeds size limit")
        raw = local.read_bytes()
    elif receipt.is_file():
        raw = store.read_bytes(receipt.read_text(encoding="ascii"))
    elif retained_hash:
        raw = store.read_bytes(retained_hash)
    else:
        url = NSE_ARCHIVE + local.name
        with httpx.stream("GET", url, timeout=12, follow_redirects=False) as response:
            response.raise_for_status()
            raw = bytearray()
            for chunk in response.iter_bytes():
                raw.extend(chunk)
                if len(raw) > 5_000_000:
                    raise ValueError("NSE archive exceeds size limit")
        raw = bytes(raw)
    with ZipFile(io.BytesIO(raw)) as archive:
        member = archive.getinfo(filename)
        if member.file_size > 12_000_000:
            raise ValueError("NSE session CSV exceeds size limit")
        with archive.open(member) as stream:
            rows = {}
            for row in csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8-sig", newline="")):
                if row["SctySrs"] != "EQ" or row["TradDt"] != day.isoformat():
                    continue
                key = (row["TckrSymb"], row["ISIN"])
                if key in rows:
                    raise ValueError(f"Ambiguous NSE bhavcopy row: {key}")
                rows[key] = {"date": row["TradDt"], **{k: row[v] for k, v in UDIFF_FIELDS.items()}}
    digest = store.put_bytes(raw).sha256
    if not receipt.is_file():
        receipt.parent.mkdir(exist_ok=True, parents=True)
        temporary = receipt.with_suffix(f".{uuid4().hex}.tmp")
        temporary.write_text(digest, encoding="ascii")
        temporary.replace(receipt)
    return rows, digest


def _latest_upstox(db, instrument):
    return db.scalar(select(MarketCandleRaw).where(
        MarketCandleRaw.instrument_key == instrument.instrument_key,
        MarketCandleRaw.source == "upstox", MarketCandleRaw.timeframe == "1D",
    ).order_by(MarketCandleRaw.candle_date.desc(), MarketCandleRaw.candle_timestamp.desc()).limit(1))


def import_session(db, instrument, *, target, overlap, pair, source, evidence, source_url):
    if source not in FALLBACK_SOURCES or overlap is None or overlap.candle_date >= target:
        raise ValueError("Source or overlap is not eligible for session append")
    by_date = {date.fromisoformat(row["date"]): row for row in pair}
    if len(pair) != 2 or set(by_date) != {overlap.candle_date, target}:
        raise ValueError("Source does not cover both the overlap and target session")
    validation = Candle(timestamp=overlap.candle_timestamp, candle_date=overlap.candle_date,
                        **{key: by_date[overlap.candle_date][key] for key in FIELDS})
    mismatches = [name for name in FIELDS if getattr(validation, name) != getattr(overlap, name)]
    if mismatches:
        raise ValueError(f"Upstox overlap differs in {', '.join(mismatches)}")
    from app.services.vcp_screening import _research_candle_admitted
    existing = db.scalar(select(MarketCandleRaw.id).where(
        MarketCandleRaw.instrument_key == instrument.instrument_key, MarketCandleRaw.timeframe == "1D",
        MarketCandleRaw.candle_date == target,
        _research_candle_admitted(),
    ).limit(1))
    if existing:
        return 0
    candle = Candle(timestamp=overlap.candle_timestamp + (target - overlap.candle_date),
                    candle_date=target, **{key: by_date[target][key] for key in FIELDS})
    now = datetime.now(timezone.utc)
    isin = instrument.company_isin
    result = {"source": source, "target_date": target.isoformat(), "overlap_date": overlap.candle_date.isoformat(),
              "price_basis": BASIS, "raw_response_hash": evidence, "overlap_payload_hash": overlap.payload_hash,
              "source_url": source_url}
    identity = digest_bytes(canonical_json_bytes({"operation": OPERATION, "isin": isin, **result}))
    inserted = persist_raw_candles(
        db, [candle], company=db.get(Company, isin), instrument=instrument, raw_hash=evidence,
        master_hash=instrument.instrument_master_object_hash, now=now, source=source,
    )
    db.add(CollectionJob(
        id=str(uuid4()), idempotency_key=identity, company_isin=isin, source=source, adapter_family="market_data",
        operation=OPERATION, scope={"instrument_key": instrument.instrument_key, "timeframe": "1D"},
        status="completed", attempts=0, requested_from_date=overlap.candle_date, requested_to_date=target,
        latest_returned_candle_date=target, output_refs={"source_evidence": evidence}, result_json=result,
    ))
    db.flush()
    return inserted



def supplement_session(db, store, day, members, directory):
    """Fetch a market-wide session once and persist only identity- and overlap-matched candles."""
    from app.services.vcp_screening import _research_candle_admitted

    members_by_isin = {item["company_isin"]: item["symbol"] for item in members}
    existing = set(db.scalars(select(MarketCandleRaw.company_isin).join(
        Instrument, Instrument.instrument_key == MarketCandleRaw.instrument_key,
    ).where(MarketCandleRaw.candle_date == day, MarketCandleRaw.timeframe == "1D",
            Instrument.company_isin == MarketCandleRaw.company_isin,
            Instrument.exchange == "NSE", Instrument.active_in_latest_master.is_(True),
            _research_candle_admitted())))
    pending = members_by_isin.keys() - existing
    issues = {}
    failures = (BadZipFile, KeyError, httpx.HTTPError, OSError, ValueError)

    @lru_cache(maxsize=4)
    def archive(session):
        try:
            retained = db.scalar(select(MarketCandleRaw.raw_response_hash).where(
                MarketCandleRaw.source == "nse_udiff", MarketCandleRaw.candle_date == session,
                MarketCandleRaw.timeframe == "1D",
            ).limit(1))
            return _bhavcopy(session, store, directory, retained_hash=retained)
        except failures as exc:
            issues[session.isoformat()] = (f"http_{exc.response.status_code}"
                if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__)
            return {}, None

    inserted = 0
    target_hash = None
    reasons = Counter()
    rejected = {}
    def reject(isin, reason):
        rejected[isin] = reason
        reasons[reason] += 1
    if pending:
        target, target_hash = archive(day)
        if target_hash is None:
            return {"status": "unavailable", "archive_errors": issues, "missing": len(pending)}
        instruments = db.scalars(select(Instrument).where(
            Instrument.company_isin.in_(pending), Instrument.exchange == "NSE",
            Instrument.segment == "NSE_EQ", Instrument.instrument_type == "EQ",
            Instrument.active_in_latest_master.is_(True),
        )).all()
        for instrument in instruments:
            key = instrument.trading_symbol, instrument.company_isin
            if members_by_isin[key[1]] != key[0] or key not in target:
                reject(key[1], "symbol_and_isin_absent_from_session_eq_archive")
                continue
            overlap = db.scalar(select(MarketCandleRaw).where(
                MarketCandleRaw.instrument_key == instrument.instrument_key,
                MarketCandleRaw.company_isin == instrument.company_isin,
                MarketCandleRaw.source == "upstox", MarketCandleRaw.timeframe == "1D",
                MarketCandleRaw.candle_date < day,
            ).order_by(MarketCandleRaw.candle_date.desc()).limit(1))
            if overlap is None:
                if _latest_upstox(db, instrument) is not None:
                    reject(key[1], "no_prior_upstox_overlap_for_historical_gap")
                    continue
                from app.services.exchange_calendar import INDIA
                try:
                    candle = Candle(timestamp=datetime.combine(day, datetime.min.time(), tzinfo=INDIA),
                                    candle_date=day, **{field: target[key][field] for field in FIELDS})
                    with db.begin_nested():
                        count = persist_raw_candles(db, [candle], company=db.get(Company, key[1]),
                            instrument=instrument, raw_hash=target_hash, master_hash=instrument.instrument_master_object_hash,
                            now=datetime.now(timezone.utc), source="nse_udiff")
                    inserted += count
                except ValueError:
                    reject(key[1], "invalid_nse_candle")
                continue
            prior, prior_hash = archive(overlap.candle_date)
            if key not in prior:
                reject(key[1], "missing_overlap_quote")
                continue
            evidence = store.put_bytes(canonical_json_bytes({
                "session_archive": target_hash, "overlap_archive": prior_hash,
                "symbol": key[0], "isin": key[1],
            })).sha256
            try:
                with db.begin_nested():
                    count = import_session(db, instrument, target=day, overlap=overlap,
                        pair=[prior[key], target[key]], source="nse_bhavcopy", evidence=evidence,
                        source_url=f"{NSE_ARCHIVE}BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip")
                inserted += count
            except ValueError as exc:
                reject(key[1], str(exc).splitlines()[0][:100])
        db.commit()
    return {"status": "complete" if len(pending) == inserted else "partial",
            "archive_sha256": target_hash,
            "eligible": len(members), "already_current": len(members) - len(pending),
            "inserted": inserted, "missing": len(pending) - inserted,
            "archive_errors": issues, "rejections": dict(reasons), "company_rejections": rejected}


def refresh_market_history(db, store, day, members, directory):
    from app.services.exchange_calendar import latest_sessions
    from app.services.listing_dates import latest_register, listed_since
    from app.services.vcp_screening import _research_candle_admitted
    from app.config import get_settings
    current = supplement_session(db, store, day, members, directory)
    if current["status"] == "unavailable" or not members:
        return current
    pending = members
    sessions = latest_sessions(db, exchange="NSE", segment="NSE_EQ", to_date=day,
                               count=get_settings().daily_initial_candle_sessions)
    if not sessions:
        return current
    register = latest_register(db)
    listed = {m["company_isin"]: listed_since(register, m["company_isin"], m["symbol"]) for m in pending}
    present = set(db.execute(select(MarketCandleRaw.company_isin, MarketCandleRaw.candle_date).join(
        Instrument, Instrument.instrument_key == MarketCandleRaw.instrument_key,
    ).where(MarketCandleRaw.company_isin.in_([m["company_isin"] for m in pending]), MarketCandleRaw.timeframe == "1D",
            MarketCandleRaw.candle_date.between(date.fromisoformat(sessions[0]), day),
            Instrument.exchange == "NSE", Instrument.active_in_latest_master.is_(True),
            Instrument.company_isin == MarketCandleRaw.company_isin, _research_candle_admitted())))
    processed = 0
    failures = []
    rejected = {}
    archives = {}
    consecutive_errors = 0
    for session in reversed(sessions[:-1]):
        session_day = date.fromisoformat(session)
        missing = [m for m in pending if (m["company_isin"], session_day) not in present and
                   (not listed[m["company_isin"]] or listed[m["company_isin"]] <= session)]
        if not missing:
            continue
        result = supplement_session(db, store, session_day, missing, directory)
        if result["status"] == "unavailable":
            failures.append(session)
            consecutive_errors += 1
            if consecutive_errors >= 2:
                break
        else:
            consecutive_errors = 0
            processed += result["inserted"]
            if result.get("archive_sha256"):
                archives[session] = result["archive_sha256"]
            for isin, reason in result.get("company_rejections", {}).items():
                rejected.setdefault(isin, {}).setdefault(reason, []).append(session)
    return {**current, "historical_candles_added": processed, "unavailable_archives": failures,
            "historical_company_rejections": rejected, "historical_archive_sha256": archives}
