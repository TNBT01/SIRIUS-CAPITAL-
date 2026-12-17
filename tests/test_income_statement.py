import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import app.services.fundamentals as fundamentals
import app.services.scheduler as scheduler
from app.adapters.upstox import ProviderPayload, UpstoxMarketDataAdapter
from app.config import Settings
from app.core.errors import DataValidationError
from app.db import Base, get_db
from app.main import app
from app.models import CollectionJob, Company, FetchEvent, FinancialFact
from app.services.canonical import digest_bytes
from app.storage.object_store import LocalObjectStore


ISIN = "INE002A01018"


class ImmediateLimiter:
    async def reserve(self, db, **fields):
        event = FetchEvent(**fields, outcome="started", attempted_at=datetime.now(timezone.utc))
        db.add(event)
        db.commit()
        db.refresh(event)
        return event


def _income_statement(*, basis="standalone", time_period="quarterly"):
    return {
        "status": "success",
        "data": {
            "type": basis,
            "time_period": time_period,
            "units_in": "crore",
            "income_statement": [
                {"category": category, "history": [{"period": "Sep 2026", "value": value}]}
                for category, value in (("revenue", 10), ("operating_profit", 2), ("net_profit", 1))
            ],
            "full_statement": [
                {"particular": "Revenue", "history": [{"period": "Mar 2026", "value": 40}]},
            ],
        },
    }


def _cash_flow(*, basis="consolidated"):
    return {
        "status": "success",
        "data": {
            "type": basis,
            "time_period": "yearly",
            "units_in": "crore",
            "cash_flow": [
                {"category": category, "history": [{"period": "Mar 2025", "value": value}]}
                for category, value in (("operating", 10), ("investing", -5), ("financing", 2))
            ],
            "full_statement": [
                {"particular": "Cash flow from Operations", "history": [{"period": "Mar 2025", "value": 10}]},
            ],
        },
    }


def _balance_sheet(*, basis="consolidated"):
    return {
        "status": "success",
        "data": {
            "type": basis,
            "time_period": "yearly",
            "units_in": "crore",
            "history": [
                {"period": "Mar 2025", "total_asset": 100, "total_liability": 40},
                {"period": "Mar 2024", "total_asset": 90, "total_liability": 35},
            ],
            "full_statement": [
                {"particular": "Current Assets", "history": [{"period": "Mar 2025", "value": 20}]},
            ],
        },
    }


def _share_holdings():
    return {
        "status": "success",
        "data": [
            {"category": category, "history": [{"period": "Jun 2026", "value": value}]}
            for category, value in (
                ("promoters", 50), ("fii", 10), ("other_dii", 5),
                ("mutual_funds", 8), ("retail_and_other", 27),
            )
        ],
    }


async def test_income_statement_api_queues_and_worker_persists_raw_provenance(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'income_statement.sqlite'}")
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
    response_body = json.dumps(_income_statement()).encode()
    requests = []
    secret = "fixture-upstox-token"

    def handler(request):
        requests.append(request)
        assert request.headers["Authorization"] == f"Bearer {secret}"
        assert dict(request.url.params) == {
            "type": "standalone", "time_period": "quarterly", "fs": "true",
        }
        return httpx.Response(200, content=response_body, headers={"Content-Type": "application/json"})

    adapter = UpstoxMarketDataAdapter(
        store, settings=Settings(upstox_access_token=secret), limiter=ImmediateLimiter(),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(fundamentals, "create_adapter", lambda family, source, **kwargs: adapter)
    monkeypatch.setattr(fundamentals, "get_settings", lambda: Settings(upstox_access_token=secret))

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            first = await client.post(
                f"/api/v1/companies/{ISIN}/financials/income-statement/collect",
                json={"accounting_basis": "standalone"},
            )
            assert first.status_code == 200
            queued = first.json()
            assert queued["status"] == "queued"
            assert requests == []

            duplicate = await client.post(
                f"/api/v1/companies/{ISIN}/financials/income-statement/collect",
                json={"accounting_basis": "standalone"},
            )
            assert duplicate.status_code == 200
            assert duplicate.json()["job_id"] == queued["job_id"]

            def run_worker():
                with sessions() as db:
                    return scheduler.run_next_collection_job(db, store)

            processed = await asyncio.to_thread(run_worker)
            assert (processed.status, processed.job_id) == ("completed", queued["job_id"])
            assert len(requests) == 1

            status = await client.get(f"/api/v1/jobs/{queued['job_id']}")
            assert status.status_code == 200
            job = status.json()
            result = job["result"]
            assert job["status"] == "completed"
            assert result["company_isin"] == ISIN
            assert result["source"] == "upstox"
            assert result["accounting_basis"] == "standalone"
            assert result["time_period"] == "quarterly"
            assert result["units_in"] == "crore"
            assert result["quarterly_periods"] == [
                {"category": category, "periods": ["Sep 2026"]}
                for category in ("revenue", "operating_profit", "net_profit")
            ]
            assert result["full_statement_period_basis"] == "annual"
            assert result["annual_full_statement_periods"] == [
                {"particular": "Revenue", "periods": ["Mar 2026"]},
            ]
            assert result["response_validation_status"] == "passed"
            assert result["response_validation_scope"] == "response shape, request metadata, and completeness only"
            assert result["data_readiness"] == "needs_review"
            raw_hash = job["output_refs"]["income_statement_raw"]
            assert result["raw_response_sha256"] == raw_hash
            assert store.read_bytes(raw_hash) == response_body
            with sessions() as db:
                event = db.scalar(select(FetchEvent).where(FetchEvent.job_id == queued["job_id"]))
                assert event.operation == "income_statement"
                assert event.response_object_hash == raw_hash
                scope = db.get(CollectionJob, queued["job_id"]).scope
                assert scope["accounting_basis"] == "standalone"
                assert scope["time_period"] == "quarterly" and scope["full_statement"] is True
                assert scope["company_isin"] == ISIN and scope["requested_on"]
                assert db.query(FinancialFact).count() == 0
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous_override
        engine.dispose()


async def test_fundamental_worker_rejects_response_for_wrong_basis_and_keeps_raw_hash(db, tmp_path):
    store = LocalObjectStore(tmp_path / "objects")
    db.add(Company(isin=ISIN, legal_name="Reliance Industries Limited"))
    job = CollectionJob(
        id="income-basis-mismatch", idempotency_key="f" * 64, company_isin=ISIN,
        source="upstox", adapter_family="market_data",
        operation=fundamentals.QUARTERLY_INCOME_STATEMENT_OPERATION,
        scope={"company_isin": ISIN, "accounting_basis": "consolidated", "time_period": "quarterly", "full_statement": True},
        requested_from_date=datetime.now(timezone.utc).date(), requested_to_date=datetime.now(timezone.utc).date(),
        status="running", output_refs={}, attempts=1, lease_owner_id="owner",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    db.add(job)
    db.commit()
    body = json.dumps(_income_statement(basis="standalone")).encode()
    ref = store.put_bytes(body)

    class WrongBasisAdapter:
        async def fetch_income_statement(self, db, job_id, isin, *, accounting_basis, time_period="quarterly"):
            assert (job_id, isin, accounting_basis, time_period) == (job.id, ISIN, "consolidated", "quarterly")
            return ProviderPayload(body, ref, "https://api.upstox.com/v2/fundamentals/test/income-statement", digest_bytes(body))

    result = await fundamentals.process_claimed_fundamental_collection(
        db, store, job, adapter=WrongBasisAdapter(),
    )
    db.refresh(job)
    assert (result.status, result.error_code) == ("failed", "data_validation_error")
    assert job.output_refs["income_statement_raw"] == ref.sha256
    assert job.result_json is None


async def test_cash_flow_api_and_worker_preserve_provider_period_basis_and_raw_body(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'cash_flow.sqlite'}")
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
    response_body = json.dumps(_cash_flow()).encode()
    requests = []
    secret = "fixture-upstox-token"

    def handler(request):
        requests.append(request)
        assert request.headers["Authorization"] == f"Bearer {secret}"
        assert request.url.path.endswith("/cash-flow")
        assert dict(request.url.params) == {"type": "consolidated", "fs": "true"}
        return httpx.Response(200, content=response_body, headers={"Content-Type": "application/json"})

    adapter = UpstoxMarketDataAdapter(
        store, settings=Settings(upstox_access_token=secret), limiter=ImmediateLimiter(),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(fundamentals, "create_adapter", lambda family, source, **kwargs: adapter)
    monkeypatch.setattr(fundamentals, "get_settings", lambda: Settings(upstox_access_token=secret))

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            path = f"/api/v1/companies/{ISIN}/financials/cash-flow/collect"
            first = await client.post(path, json={"accounting_basis": "consolidated"})
            duplicate = await client.post(path, json={"accounting_basis": "consolidated"})
            assert first.status_code == duplicate.status_code == 200
            assert first.json()["status"] == "queued"
            assert duplicate.json()["job_id"] == first.json()["job_id"]
            assert requests == []

            def run_worker():
                with sessions() as db:
                    return scheduler.run_next_collection_job(db, store)

            processed = await asyncio.to_thread(run_worker)
            assert (processed.status, processed.job_id) == ("completed", first.json()["job_id"])
            assert len(requests) == 1
            status = await client.get(f"/api/v1/jobs/{processed.job_id}")
            job = status.json()
            result = job["result"]
            assert job["status"] == "completed"
            assert result["statement_kind"] == "cash_flow"
            assert result["accounting_basis"] == "consolidated"
            assert result["time_period"] == "yearly"
            assert result["category_periods"] == [
                {"category": category, "periods": ["Mar 2025"]}
                for category in ("operating", "investing", "financing")
            ]
            assert result["full_statement_period_basis"] == "annual"
            assert result["annual_full_statement_periods"] == [
                {"particular": "Cash flow from Operations", "periods": ["Mar 2025"]},
            ]
            assert result["data_readiness"] == "needs_review"
            raw_hash = job["output_refs"]["cash_flow_raw"]
            assert result["raw_response_sha256"] == raw_hash
            assert store.read_bytes(raw_hash) == response_body
            with sessions() as db:
                scope = db.get(CollectionJob, processed.job_id).scope
                event = db.scalar(select(FetchEvent).where(FetchEvent.job_id == processed.job_id))
                assert scope["accounting_basis"] == "consolidated" and scope["full_statement"] is True
                assert "time_period" not in scope
                assert event.operation == "cash_flow" and event.response_object_hash == raw_hash
                assert db.query(FinancialFact).count() == 0
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous_override
        engine.dispose()


async def test_balance_sheet_api_and_worker_preserve_summary_periods_and_annual_detail(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'balance_sheet.sqlite'}")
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
    response_body = json.dumps(_balance_sheet()).encode()
    requests = []
    secret = "fixture-upstox-token"

    def handler(request):
        requests.append(request)
        assert request.headers["Authorization"] == f"Bearer {secret}"
        assert request.url.path.endswith("/balance-sheet")
        assert dict(request.url.params) == {"type": "consolidated", "fs": "true"}
        return httpx.Response(200, content=response_body, headers={"Content-Type": "application/json"})

    adapter = UpstoxMarketDataAdapter(
        store, settings=Settings(upstox_access_token=secret), limiter=ImmediateLimiter(),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(fundamentals, "create_adapter", lambda family, source, **kwargs: adapter)
    monkeypatch.setattr(fundamentals, "get_settings", lambda: Settings(upstox_access_token=secret))

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            path = f"/api/v1/companies/{ISIN}/financials/balance-sheet/collect"
            first = await client.post(path, json={"accounting_basis": "consolidated"})
            duplicate = await client.post(path, json={"accounting_basis": "consolidated"})
            assert first.status_code == duplicate.status_code == 200
            assert first.json()["status"] == "queued"
            assert duplicate.json()["job_id"] == first.json()["job_id"]
            assert requests == []

            def run_worker():
                with sessions() as db:
                    return scheduler.run_next_collection_job(db, store)

            processed = await asyncio.to_thread(run_worker)
            assert (processed.status, processed.job_id) == ("completed", first.json()["job_id"])
            assert len(requests) == 1
            status = await client.get(f"/api/v1/jobs/{processed.job_id}")
            job = status.json()
            result = job["result"]
            assert job["status"] == "completed"
            assert result["statement_kind"] == "balance_sheet"
            assert result["accounting_basis"] == "consolidated"
            assert result["time_period"] == "yearly"
            assert result["summary_periods"] == ["Mar 2025", "Mar 2024"]
            assert result["full_statement_period_basis"] == "annual"
            assert result["annual_full_statement_periods"] == [
                {"particular": "Current Assets", "periods": ["Mar 2025"]},
            ]
            assert result["data_readiness"] == "needs_review"
            raw_hash = job["output_refs"]["balance_sheet_raw"]
            assert result["raw_response_sha256"] == raw_hash
            assert store.read_bytes(raw_hash) == response_body
            with sessions() as db:
                scope = db.get(CollectionJob, processed.job_id).scope
                event = db.scalar(select(FetchEvent).where(FetchEvent.job_id == processed.job_id))
                assert scope["accounting_basis"] == "consolidated" and scope["full_statement"] is True
                assert "time_period" not in scope
                assert event.operation == "balance_sheet" and event.response_object_hash == raw_hash
                assert db.query(FinancialFact).count() == 0
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous_override
        engine.dispose()


async def test_share_holdings_api_and_worker_preserve_quarterly_raw_provenance(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'share_holdings.sqlite'}")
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
    response_body = json.dumps(_share_holdings()).encode()
    requests = []
    secret = "fixture-upstox-token"

    def handler(request):
        requests.append(request)
        assert request.headers["Authorization"] == f"Bearer {secret}"
        assert request.url.path.endswith("/share-holdings")
        assert not request.url.params
        return httpx.Response(200, content=response_body, headers={"Content-Type": "application/json"})

    adapter = UpstoxMarketDataAdapter(
        store, settings=Settings(upstox_access_token=secret), limiter=ImmediateLimiter(),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(fundamentals, "create_adapter", lambda family, source, **kwargs: adapter)
    monkeypatch.setattr(fundamentals, "get_settings", lambda: Settings(upstox_access_token=secret))

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            path = f"/api/v1/companies/{ISIN}/financials/share-holdings/collect"
            first = await client.post(path)
            duplicate = await client.post(path)
            assert first.status_code == duplicate.status_code == 200
            assert first.json()["status"] == "queued"
            assert duplicate.json()["job_id"] == first.json()["job_id"]
            assert requests == []

            def run_worker():
                with sessions() as db:
                    return scheduler.run_next_collection_job(db, store)

            processed = await asyncio.to_thread(run_worker)
            assert (processed.status, processed.job_id) == ("completed", first.json()["job_id"])
            assert len(requests) == 1
            status = await client.get(f"/api/v1/jobs/{processed.job_id}")
            job = status.json()
            result = job["result"]
            assert job["status"] == "completed"
            assert result["statement_kind"] == "share_holdings"
            assert result["time_period"] == "quarterly"
            assert result["category_periods"] == [
                {"category": category, "periods": ["Jun 2026"]}
                for category in ("promoters", "fii", "other_dii", "mutual_funds", "retail_and_other")
            ]
            assert result["category_values"] == [
                {"category": category, "periods": [{"period": "Jun 2026", "value": value}]}
                for category, value in (("promoters", 50), ("fii", 10), ("other_dii", 5),
                                        ("mutual_funds", 8), ("retail_and_other", 27))
            ]
            assert result["value_unit"] == "percent_of_total_shares"
            assert "accounting_basis" not in result and "units_in" not in result
            assert result["response_validation_status"] == "passed"
            assert result["response_validation_scope"] == "response shape, completeness, and percentage range only"
            assert result["data_readiness"] == "needs_review"
            raw_hash = job["output_refs"]["share_holdings_raw"]
            assert result["raw_response_sha256"] == raw_hash
            assert store.read_bytes(raw_hash) == response_body
            with sessions() as db:
                scope = db.get(CollectionJob, processed.job_id).scope
                event = db.scalar(select(FetchEvent).where(FetchEvent.job_id == processed.job_id))
                assert "accounting_basis" not in scope
                assert scope["full_statement"] is False and "time_period" not in scope
                assert event.operation == "share_holdings" and event.response_object_hash == raw_hash
                assert db.query(FinancialFact).count() == 0
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous_override
        engine.dispose()


def test_share_holdings_rejects_percentage_outside_documented_range():
    payload = _share_holdings()
    payload["data"][0]["history"][0]["value"] = 100.1
    with pytest.raises(DataValidationError, match="percentage is outside"):
        fundamentals._summarize_share_holdings(json.dumps(payload).encode())


async def test_annual_income_statement_and_company_profile_paths_keep_raw_source_evidence(tmp_path, monkeypatch):
    fixture_isin = "INE999Z01018"
    engine = create_engine(f"sqlite:///{tmp_path / 'profile_annual.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions() as db:
        db.add(Company(isin=fixture_isin, legal_name="Fixture Multi-sector Company"))
        db.commit()

    def override_get_db():
        with sessions() as db:
            yield db

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    store = LocalObjectStore(tmp_path / "objects")
    annual_body = json.dumps(_income_statement(basis="standalone", time_period="yearly")).encode()
    profile_body = json.dumps({
        "status": "success",
        "data": {
            "company_profile": "A fixture company in a test sector.",
            "sector": "Test manufacturing",
            "sector_market_cap_inr": {"value": 1000, "unit": "crore", "formatted": "1,000 Cr"},
            "sector_market_cap_usd": {"value": 0.12, "unit": "billion", "formatted": "$0.12B"},
        },
    }).encode()
    requests = []
    secret = "fixture-upstox-token"

    def handler(request):
        requests.append(request)
        assert request.headers["Authorization"] == f"Bearer {secret}"
        if request.url.path.endswith("/income-statement"):
            assert dict(request.url.params) == {
                "type": "standalone", "time_period": "yearly", "fs": "true",
            }
            return httpx.Response(200, content=annual_body)
        assert request.url.path.endswith("/profile")
        assert dict(request.url.params) == {}
        return httpx.Response(200, content=profile_body)

    adapter = UpstoxMarketDataAdapter(
        store, settings=Settings(upstox_access_token=secret), limiter=ImmediateLimiter(),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(fundamentals, "create_adapter", lambda family, source, **kwargs: adapter)
    monkeypatch.setattr(fundamentals, "get_settings", lambda: Settings(upstox_access_token=secret))

    def run_worker():
        with sessions() as db:
            return scheduler.run_next_collection_job(db, store)

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            annual = await client.post(
                f"/api/v1/companies/{fixture_isin}/financials/income-statement/annual/collect",
                json={"accounting_basis": "standalone"},
            )
            assert annual.status_code == 200 and annual.json()["status"] == "queued"
            assert requests == []
            processed = await asyncio.to_thread(run_worker)
            assert (processed.status, processed.job_id) == ("completed", annual.json()["job_id"])
            annual_status = (await client.get(f"/api/v1/jobs/{processed.job_id}")).json()
            assert annual_status["result"]["time_period"] == "yearly"
            assert annual_status["result"]["annual_periods"] == [
                {"category": category, "periods": ["Sep 2026"]}
                for category in ("revenue", "operating_profit", "net_profit")
            ]
            assert annual_status["result"]["accounting_basis"] == "standalone"
            assert store.read_bytes(annual_status["output_refs"]["income_statement_raw"]) == annual_body

            profile = await client.post(f"/api/v1/companies/{fixture_isin}/company-profile/collect")
            assert profile.status_code == 200 and profile.json()["status"] == "queued"
            processed = await asyncio.to_thread(run_worker)
            assert (processed.status, processed.job_id) == ("completed", profile.json()["job_id"])
            profile_status = (await client.get(f"/api/v1/jobs/{processed.job_id}")).json()
            result = profile_status["result"]
            assert result["sector"] == "Test manufacturing"
            assert result["sector_market_cap_inr"]["unit"] == "crore"
            assert result["company_market_cap_inr"] is None
            assert result["company_market_cap_status"] == "unavailable_from_profile_endpoint"
            assert "sector market capitalization only" in result["company_market_cap_reason"]
            assert result["data_readiness"] == "needs_review"
            assert store.read_bytes(profile_status["output_refs"]["company_profile_raw"]) == profile_body
            assert len(requests) == 2
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous_override
        engine.dispose()
