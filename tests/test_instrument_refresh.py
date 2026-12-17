import gzip
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from app.adapters.upstox import ProviderPayload, UpstoxMarketDataAdapter
from app.core.errors import DataValidationError
from app.models import CollectionJob, Company, Instrument
from app.services.canonical import digest_bytes
from app.services.instruments import (
    enqueue_instrument_refresh,
    process_claimed_instrument_refresh,
    refresh_instrument_mappings,
)
from app.storage.object_store import LocalObjectStore


ISIN = "INE002A01018"
NOW = datetime(2026, 11, 23, tzinfo=timezone.utc)


def _listing(exchange, symbol):
    segment = f"{exchange}_EQ"
    return {
        "isin": ISIN,
        "exchange": exchange,
        "segment": segment,
        "instrument_type": "EQ" if exchange == "NSE" else "A",
        "instrument_key": f"{segment}|{ISIN}",
        "trading_symbol": symbol,
        "name": "Reliance Industries Limited",
    }


class MasterAdapter:
    parse_instrument_master = staticmethod(UpstoxMarketDataAdapter.parse_instrument_master)
    resolve_equity_listing = staticmethod(UpstoxMarketDataAdapter.resolve_equity_listing)

    def __init__(self, store, masters):
        self.store = store
        self.masters = masters
        self.exchanges = []

    async def fetch_instrument_master(self, db, job_id, *, exchange):
        self.exchanges.append(exchange)
        body = gzip.compress(json.dumps(self.masters.get(exchange, [])).encode())
        ref = self.store.put_bytes(body)
        return ProviderPayload(body, ref, f"https://example.test/{exchange}", digest_bytes(body))


def _job(db, job_id="instrument-refresh", *, add_company=True, day=date(2026, 11, 23)):
    if add_company:
        db.add(Company(isin=ISIN, legal_name="Reliance Industries Limited"))
    db.add(CollectionJob(
        id=job_id, idempotency_key=("d" if job_id == "instrument-refresh" else "e") * 64, company_isin=ISIN,
        source="upstox", adapter_family="market_data", operation="refresh_instrument_mappings",
        scope={"company_isin": ISIN, "exchanges": ["BSE", "NSE"]},
        requested_from_date=day, requested_to_date=day,
        status="running", output_refs={}, attempts=1,
        lease_owner_id=f"owner-{job_id}", lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    ))
    db.commit()


async def test_refresh_persists_exchange_mappings_and_source_hashes(db, tmp_path):
    _job(db)
    store = LocalObjectStore(tmp_path / "objects")
    adapter = MasterAdapter(store, {
        "NSE": [_listing("NSE", "RELIANCE")],
        "BSE": [_listing("BSE", "500325")],
    })

    result = await refresh_instrument_mappings(
        db, company_isin=ISIN, job_id="instrument-refresh", exchanges=("NSE", "BSE"),
        adapter=adapter, store=store, lease_owner_id="owner-instrument-refresh", now=NOW,
    )

    rows = db.query(Instrument).order_by(Instrument.exchange).all()
    assert adapter.exchanges == ["BSE", "NSE"]
    assert result["status"] == "complete"
    assert result["unmapped_exchanges"] == []
    assert {row.exchange for row in rows} == {"NSE", "BSE"}
    job = db.get(CollectionJob, "instrument-refresh")
    assert job.status == "completed"
    assert job.result_json == result
    assert set(job.output_refs["instrument_master_hashes"]) == {"NSE", "BSE"}
    assert job.lease_owner_id is None and job.lease_expires_at is None
    for row in rows:
        assert row.active_in_latest_master is True
        assert row.instrument_master_object_hash == result["mappings"][row.exchange]["instrument_master_object_hash"]
        assert store.read_bytes(row.instrument_master_object_hash)
        assert row.symbol_history == [{"symbol": row.trading_symbol, "observed_at": NOW.isoformat()}]


async def test_refresh_reuses_same_day_immutable_master_from_another_company(db, tmp_path):
    _job(db)
    other_isin = "INE040A01034"
    db.add(Company(isin=other_isin, legal_name="HDFC Bank Limited"))
    store = LocalObjectStore(tmp_path / "objects")
    body = gzip.compress(json.dumps([{
        **_listing("NSE", "RELIANCE"), "isin": other_isin,
        "instrument_key": f"NSE_EQ|{other_isin}", "name": "HDFC Bank Limited",
        "trading_symbol": "HDFCBANK",
    }]).encode())
    ref = store.put_bytes(body)
    db.add(CollectionJob(
        id="shared-master-job", idempotency_key="1" * 64, company_isin=ISIN,
        source="upstox", adapter_family="market_data", operation="refresh_instrument_mappings",
        scope={"company_isin": ISIN, "exchanges": ["NSE"]},
        requested_from_date=date(2026, 11, 23), requested_to_date=date(2026, 11, 23),
        attempts=1, status="completed", output_refs={"instrument_master_hashes": {"NSE": ref.sha256}},
        result_json={"instrument_masters": {"NSE": {
            "object_hash": ref.sha256, "source_url": "https://example.test/NSE.json.gz",
            "collected_at": NOW.isoformat(),
        }}}, created_at=NOW, updated_at=NOW,
    ))
    db.add(CollectionJob(
        id="instrument-refresh-hdfc", idempotency_key="2" * 64, company_isin=other_isin,
        source="upstox", adapter_family="market_data", operation="refresh_instrument_mappings",
        scope={"company_isin": other_isin, "exchanges": ["NSE"]},
        requested_from_date=date(2026, 11, 23), requested_to_date=date(2026, 11, 23),
        attempts=1, status="running", output_refs={}, lease_owner_id="owner-hdfc",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(days=1), created_at=NOW, updated_at=NOW,
    ))
    db.commit()
    adapter = MasterAdapter(store, {})

    result = await refresh_instrument_mappings(
        db, company_isin=other_isin, job_id="instrument-refresh-hdfc", exchanges=("NSE",),
        adapter=adapter, store=store, lease_owner_id="owner-hdfc", now=NOW,
    )

    assert adapter.exchanges == []
    assert result["mappings"]["NSE"]["trading_symbol"] == "HDFCBANK"
    assert result["instrument_masters"]["NSE"]["source_job_id"] == "shared-master-job"
    assert result["instrument_masters"]["NSE"]["reused_immutable_object"] is True
    assert result["instrument_masters"]["NSE"]["object_hash"] == ref.sha256


async def test_refresh_records_symbol_history_and_deactivates_unmapped_exchange(db, tmp_path):
    _job(db)
    store = LocalObjectStore(tmp_path / "objects")
    adapter = MasterAdapter(store, {"NSE": [_listing("NSE", "OLD")], "BSE": [_listing("BSE", "500325")]})
    await refresh_instrument_mappings(
        db, company_isin=ISIN, job_id="instrument-refresh", exchanges=("NSE", "BSE"),
        adapter=adapter, store=store, lease_owner_id="owner-instrument-refresh", now=NOW,
    )

    _job(db, "instrument-refresh-2", add_company=False, day=date(2026, 11, 24))
    adapter.masters = {"NSE": [_listing("NSE", "NEW")]}
    later = NOW.replace(day=24)
    result = await refresh_instrument_mappings(
        db, company_isin=ISIN, job_id="instrument-refresh-2", exchanges=("NSE", "BSE"),
        adapter=adapter, store=store, lease_owner_id="owner-instrument-refresh-2", now=later,
    )

    nse = db.get(Instrument, f"NSE_EQ|{ISIN}")
    bse = db.get(Instrument, f"BSE_EQ|{ISIN}")
    assert result["status"] == "partial"
    assert result["unmapped_exchanges"] == ["BSE"]
    assert nse.trading_symbol == "NEW" and nse.active_in_latest_master is True
    assert nse.symbol_history == [
        {"symbol": "OLD", "observed_at": NOW.isoformat()},
        {"symbol": "OLD", "observed_until": later.isoformat()},
        {"symbol": "NEW", "observed_at": later.isoformat()},
    ]
    assert bse.active_in_latest_master is False


async def test_invalid_master_bytes_do_not_change_mappings(db, tmp_path):
    _job(db)
    store = LocalObjectStore(tmp_path / "objects")

    class InvalidAdapter(MasterAdapter):
        async def fetch_instrument_master(self, db, job_id, *, exchange):
            body = b"[]"
            ref = self.store.put_bytes(b"different bytes")
            return ProviderPayload(body, ref, "https://example.test/NSE", digest_bytes(body))

    adapter = InvalidAdapter(store, {})
    with pytest.raises(DataValidationError, match="hashes do not match"):
        await refresh_instrument_mappings(
            db, company_isin=ISIN, job_id="instrument-refresh", exchanges=("NSE",),
            adapter=adapter, store=store, lease_owner_id="owner-instrument-refresh", now=NOW,
        )
    assert db.query(Instrument).count() == 0


async def test_refresh_rejects_non_running_job_before_fetch(db, tmp_path):
    _job(db)
    db.query(CollectionJob).filter_by(id="instrument-refresh").one().status = "completed"
    db.commit()
    store = LocalObjectStore(tmp_path / "objects")
    adapter = MasterAdapter(store, {})

    with pytest.raises(DataValidationError, match="claimed Upstox"):
        await refresh_instrument_mappings(
            db, company_isin=ISIN, job_id="instrument-refresh", exchanges=("NSE",),
            adapter=adapter, store=store, lease_owner_id="owner-instrument-refresh", now=NOW,
        )
    assert adapter.exchanges == []


async def test_worker_persists_validation_failure_without_mapping_changes(db, tmp_path):
    _job(db)
    store = LocalObjectStore(tmp_path / "objects")

    class InvalidAdapter(MasterAdapter):
        async def fetch_instrument_master(self, db, job_id, *, exchange):
            body = b"[]"
            ref = self.store.put_bytes(b"different bytes")
            return ProviderPayload(body, ref, "https://example.test/NSE", digest_bytes(body))

    result = await process_claimed_instrument_refresh(
        db, store, db.get(CollectionJob, "instrument-refresh"), adapter=InvalidAdapter(store, {}),
    )

    job = db.get(CollectionJob, "instrument-refresh")
    assert (result.status, result.error_code) == ("failed", "data_validation_error")
    assert job.status == "failed" and job.error_code == "data_validation_error"
    assert job.lease_owner_id is None and job.lease_expires_at is None
    assert db.query(Instrument).count() == 0


async def test_expired_refresh_lease_cannot_commit_mappings(db, tmp_path):
    _job(db)
    job = db.get(CollectionJob, "instrument-refresh")
    job.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()
    store = LocalObjectStore(tmp_path / "objects")
    adapter = MasterAdapter(store, {"NSE": [_listing("NSE", "RELIANCE")]})

    result = await process_claimed_instrument_refresh(db, store, job, adapter=adapter)

    assert result.status == "lease_lost"
    assert db.query(Instrument).count() == 0


def test_enqueue_is_idempotent_by_company_exchange_set_and_indian_date(db):
    db.add(Company(isin=ISIN, legal_name="Reliance Industries Limited"))
    db.commit()

    first = enqueue_instrument_refresh(
        db, company_isin=ISIN, exchanges=("NSE", "BSE"),
        now=datetime(2026, 11, 23, 20, tzinfo=timezone.utc),
    )
    second = enqueue_instrument_refresh(
        db, company_isin=ISIN, exchanges=("BSE", "NSE"),
        now=datetime(2026, 11, 24, 4, tzinfo=timezone.utc),
    )

    job = db.get(CollectionJob, first["job_id"])
    assert first["job_id"] == second["job_id"]
    assert first["status"] == second["status"] == "queued"
    assert job.requested_from_date == date(2026, 11, 24)
    assert job.scope["exchanges"] == ["BSE", "NSE"]
    assert db.query(CollectionJob).count() == 1
