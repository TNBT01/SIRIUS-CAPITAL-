import asyncio
import gzip
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import app.services.instruments as instruments
import app.services.scheduler as scheduler
from app.adapters.upstox import UpstoxMarketDataAdapter
from app.config import Settings
from app.db import Base, get_db
from app.main import app
from app.models import CollectionJob, Company, FetchEvent, Instrument
from app.storage.object_store import LocalObjectStore


ISIN = "INE002A01018"


class ImmediateLimiter:
    async def reserve(self, db, **fields):
        from app.models import FetchEvent

        event = FetchEvent(**fields, outcome="started", attempted_at=datetime.now(timezone.utc))
        db.add(event)
        db.commit()
        db.refresh(event)
        return event


@pytest.mark.asyncio
async def test_refresh_api_is_idempotent_and_worker_persists_partial_result(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'instrument_api.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions() as db:
        db.add(Company(isin=ISIN, legal_name="Reliance Industries Limited"))
        db.commit()

    def override_get_db():
        with sessions() as db:
            yield db

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    store = LocalObjectStore(tmp_path / "objects")
    nse_master = gzip.compress(json.dumps([{
        "isin": ISIN, "exchange": "NSE", "segment": "NSE_EQ", "instrument_type": "EQ",
        "instrument_key": f"NSE_EQ|{ISIN}", "trading_symbol": "RELIANCE",
        "name": "Reliance Industries Limited",
    }]).encode())
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, content=nse_master if "/NSE." in request.url.path else gzip.compress(b"[]"))

    adapter = UpstoxMarketDataAdapter(
        store, settings=Settings(upstox_access_token=None), limiter=ImmediateLimiter(),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(instruments, "create_adapter", lambda family, source, **kwargs: adapter)
    monkeypatch.setattr(instruments, "get_settings", lambda: SimpleNamespace())

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            first = await client.post(f"/api/v1/companies/{ISIN}/instruments/refresh", json={
                "exchanges": ["NSE", "BSE"],
            })
            assert first.status_code == 200
            queued = first.json()
            assert queued["status"] == "queued"
            assert requests == []

            duplicate = await client.post(f"/api/v1/companies/{ISIN}/instruments/refresh", json={
                "exchanges": ["BSE", "NSE"],
            })
            assert duplicate.status_code == 200
            assert duplicate.json()["job_id"] == queued["job_id"]

            def run_worker():
                with sessions() as db:
                    return scheduler.run_next_collection_job(db, store)

            processed = await asyncio.to_thread(run_worker)
            assert processed.status == "completed_with_issues"
            assert processed.job_id == queued["job_id"]
            assert len(requests) == 2

            status = await client.get(f"/api/v1/jobs/{queued['job_id']}")
            assert status.status_code == 200
            job = status.json()
            assert job["status"] == "completed_with_issues"
            assert job["error_code"] == "instrument_mapping_missing"
            assert job["result"]["status"] == "partial"
            assert job["result"]["unmapped_exchanges"] == ["BSE"]
            nse_mapping = job["result"]["mappings"]["NSE"]
            assert nse_mapping["source"] == "upstox"
            assert nse_mapping["source_url"].endswith("/NSE.json.gz")
            assert nse_mapping["collected_at"]
            assert job["result"]["mappings"]["BSE"] is None
            assert job["result"]["instrument_masters"]["BSE"]["source_url"].endswith("/BSE.json.gz")
            assert set(job["output_refs"]["instrument_master_hashes"]) == {"NSE", "BSE"}

            again = await client.post(f"/api/v1/companies/{ISIN}/instruments/refresh", json={
                "exchanges": ["NSE", "BSE"],
            })
            assert again.json()["job_id"] == queued["job_id"]
            assert again.json()["status"] == "completed_with_issues"
            assert len(requests) == 2
            with sessions() as db:
                assert db.scalar(select(CollectionJob).where(CollectionJob.id == queued["job_id"])).result_json == job["result"]
                assert db.scalar(select(Instrument).where(Instrument.exchange == "NSE")).instrument_master_object_hash
                assert db.scalar(select(FetchEvent.job_id).where(FetchEvent.job_id == queued["job_id"])) == queued["job_id"]

            assert (await client.post(f"/api/v1/companies/{ISIN}/instruments/refresh", json={
                "exchanges": ["MCX"],
            })).status_code == 422
            assert (await client.post("/api/v1/companies/INEXXX/instruments/refresh", json={})).status_code == 404
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous_override
        engine.dispose()
