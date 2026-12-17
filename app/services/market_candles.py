from datetime import datetime, timezone

from sqlalchemy import select

from app.core.errors import DataValidationError
from app.models import MarketCandleRaw
from app.schemas import Candle
from app.services.canonical import canonical_json_bytes, digest_bytes


def utc_timestamp(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(timezone.utc)


def stored_utc_timestamp(value: datetime) -> datetime:
    # SQLite drops timezone info when reading timezone-aware columns written as UTC.
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else utc_timestamp(value)


def persist_raw_candles(db, candles: list[Candle], *, company, instrument, raw_hash: str, master_hash: str, now,
                        source="upstox"):
    existing_rows = db.scalars(select(MarketCandleRaw).where(
        MarketCandleRaw.instrument_key == instrument.instrument_key,
        MarketCandleRaw.source == source,
        MarketCandleRaw.candle_date >= min(c.candle_date for c in candles),
        MarketCandleRaw.candle_date <= max(c.candle_date for c in candles),
    )).all()
    existing = {stored_utc_timestamp(row.candle_timestamp): row for row in existing_rows}
    inserted = 0
    for candle in candles:
        timestamp = utc_timestamp(candle.timestamp)
        payload_hash = digest_bytes(canonical_json_bytes({
            "timestamp": candle.timestamp.isoformat(),
            "candle_date": candle.candle_date.isoformat(),
            "open": format(candle.open.normalize(), "f"),
            "high": format(candle.high.normalize(), "f"),
            "low": format(candle.low.normalize(), "f"),
            "close": format(candle.close.normalize(), "f"),
            "volume": format(candle.volume.normalize(), "f"),
            "open_interest": None if candle.open_interest is None else format(candle.open_interest.normalize(), "f"),
        }))
        row = existing.get(timestamp)
        if row is not None:
            if row.payload_hash != payload_hash:
                raise DataValidationError(f"Source candle changed for {candle.candle_date}; immutable observation conflict")
            continue
        db.add(MarketCandleRaw(
            company_isin=company.isin,
            instrument_key=instrument.instrument_key,
            timeframe="1D",
            candle_timestamp=timestamp,
            candle_date=candle.candle_date,
            open=candle.open,
            high=candle.high,
            low=candle.low,
            close=candle.close,
            volume=candle.volume,
            open_interest=candle.open_interest,
            source=source,
            payload_hash=payload_hash,
            raw_response_hash=raw_hash,
            instrument_master_snapshot_hash=master_hash,
            fetched_at=now,
        ))
        inserted += 1
    db.flush()
    return inserted
