import asyncio
import json
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api.routes import get_job

import app.services.market_actions as market_actions
import app.services.scheduler as scheduler
import app.services.stage0 as stage0
from app.adapters.upstox import UpstoxMarketDataAdapter
from app.config import Settings
from app.db import Base, get_db
from app.main import app
from app.models import CollectionJob, Company, CompanyDatasetReadiness, CorporateAction, FetchEvent, Instrument, MarketCandleAdjusted
from app.services.corporate_actions import corporate_action_identity_fingerprint, normalize_action_response
from app.storage.object_store import LocalObjectStore


ISINS = ("INE111A01010", "INE222B01011")


class ImmediateLimiter:
    async def reserve(self, db, **fields):
        event = FetchEvent(**fields, outcome="started", attempted_at=datetime.now(timezone.utc))
        db.add(event)
        db.commit()
        db.refresh(event)
        return event


def _corporate_action_response():
    return {
        "status": "success",
        "data": [
            {
                "name": "Dividend", "expiry_date": "14 Aug 2025", "amount": 5.5, "ratio": None,
                "event_details": [
                    {"name": "Announcement date", "value": "25 Apr 2025"},
                    {"name": "Ex dividend date", "value": "14 Aug 2025"},
                    {"name": "Record date", "value": "14 Aug 2025"},
                ],
            },
            {
                "name": "Bonus", "expiry_date": "03 Feb 2026", "amount": None, "ratio": "2:5",
                "event_details": [
                    {"name": "Ex date", "value": "03 Feb 2026"},
                    {"name": "Details", "value": "2 bonus shares for every 5 existing shares"},
                ],
            },
            {
                "name": "Split", "expiry_date": "03 Feb 2026", "amount": None, "ratio": "5:1",
                "event_details": [
                    {"name": "Ex date", "value": "03 Feb 2026"},
                    {"name": "Details", "value": "Face value from Rs. 10 to Rs. 2"},
                ],
            },
            {
                "name": "Rights", "expiry_date": "03 Feb 2026", "amount": None, "ratio": "1:4",
                "event_details": [{"name": "Ex date", "value": "03 Feb 2026"}],
            },
            {
                "name": "Demerger", "expiry_date": "03 Feb 2026", "amount": None, "ratio": "1:1",
                "event_details": [{"name": "Ex date", "value": "03 Feb 2026"}],
            },
        ],
    }


@pytest.mark.asyncio
async def test_corporate_action_api_worker_scopes_events_by_company_and_preserves_evidence(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'market_actions.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions() as db:
        for index, isin in enumerate(ISINS):
            db.add(Company(isin=isin, legal_name=f"Fixture Company {index + 1}"))
        db.flush()
        for index, isin in enumerate(ISINS):
            db.add(Instrument(
                instrument_key=f"NSE_EQ|{isin}", company_isin=isin,
                exchange="NSE", segment="NSE_EQ", instrument_type="EQ",
                trading_symbol=f"FIXTURE{index + 1}", name=f"Fixture Company {index + 1}",
                active_in_latest_master=True, symbol_history=[],
                instrument_master_object_hash=(str(index + 1) * 64), source="upstox",
            ))
        db.commit()

    def override_get_db():
        with sessions() as db:
            yield db

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    store = LocalObjectStore(tmp_path / "objects")
    response_body = json.dumps(_corporate_action_response()).encode()
    secret = "fixture-upstox-token"
    requests = []

    def handler(request):
        requests.append(request)
        assert request.headers["Authorization"] == f"Bearer {secret}"
        assert request.url.path.endswith("/corporate-actions")
        assert not request.url.params
        return httpx.Response(200, content=response_body, headers={"Content-Type": "application/json"})

    adapter = UpstoxMarketDataAdapter(
        store, settings=Settings(upstox_access_token=secret), limiter=ImmediateLimiter(),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(market_actions, "create_adapter", lambda family, source, **kwargs: adapter)
    monkeypatch.setattr(market_actions, "get_settings", lambda: Settings(upstox_access_token=secret))

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            jobs = []
            for isin in ISINS:
                path = f"/api/v1/companies/{isin}/market-data/corporate-actions/collect"
                first = await client.post(path)
                duplicate = await client.post(path)
                assert first.status_code == duplicate.status_code == 200
                assert first.json()["status"] == "queued"
                assert duplicate.json()["job_id"] == first.json()["job_id"]
                jobs.append(first.json()["job_id"])
            assert jobs[0] != jobs[1]
            assert requests == []

            processed = []
            for job_id in jobs:
                def run_worker():
                    with sessions() as db:
                        return scheduler.run_next_collection_job(db, store)

                processed.append(await asyncio.to_thread(run_worker))
                assert processed[-1].status == "completed"
                assert processed[-1].job_id == job_id
            assert len(requests) == 2

            for job_id, isin in zip(jobs, ISINS):
                status = await client.get(f"/api/v1/jobs/{job_id}")
                job = status.json()
                result = job["result"]
                assert job["status"] == "completed"
                assert len(job["fetch_events"]) == 1
                attempt = job["fetch_events"][0]
                assert attempt["operation"] == "corporate_actions"
                assert attempt["attempt_no"] == 1 and attempt["outcome"] == "success"
                assert attempt["response_object_hash"] == job["output_refs"]["corporate_actions_raw"]
                assert secret not in json.dumps(job["fetch_events"])
                assert result["company_isin"] == isin
                assert result["source"] == "upstox"
                assert result["source_url"].endswith(f"/{isin}/corporate-actions")
                assert result["raw_event_count"] == result["stored_event_count"] == 5
                assert result["response_validation_status"] == "passed"
                assert result["data_readiness"] == "needs_review"
                assert result["adjusted_series_status"] == "not_generated"
                assert len(result["events"]) == 5
                assert {
                    event["event_type"]: event["verification_state"] for event in result["events"]
                } == {
                    "cash_dividend": "not_applicable", "bonus": "needs_review", "split": "needs_review",
                    "rights": "needs_review", "demerger": "needs_review",
                }
                repeated = await client.post(
                    f"/api/v1/companies/{isin}/market-data/corporate-actions/collect"
                )
                assert repeated.json()["job_id"] == job_id
                assert repeated.json()["status"] == "completed"
                raw_hash = job["output_refs"]["corporate_actions_raw"]
                assert result["raw_response_sha256"] == raw_hash
                assert store.read_bytes(raw_hash) == response_body

            with sessions() as db:
                actions = db.scalars(select(CorporateAction).order_by(CorporateAction.company_isin)).all()
                assert len(actions) == 10
                for isin in ISINS:
                    company_actions = [row for row in actions if row.company_isin == isin]
                    raw_events = normalize_action_response(_corporate_action_response())
                    assert len(company_actions) == 5
                    assert {row.event_fingerprint for row in company_actions} == {
                        corporate_action_identity_fingerprint(isin, "upstox", event.raw_event)
                        for event in raw_events
                    }
                    assert all(row.evidence_object_hash for row in company_actions)
                    assert {
                        row.event_type: row.verification_state for row in company_actions
                        if row.event_type in {"bonus", "split", "rights", "demerger"}
                    } == {
                        "bonus": "needs_review", "split": "needs_review",
                        "rights": "needs_review", "demerger": "needs_review",
                    }
                assert all(event.operation == "corporate_actions" for event in db.scalars(
                    select(FetchEvent).where(FetchEvent.job_id.in_(jobs))
                ).all())
                assert db.query(MarketCandleAdjusted).count() == 0
                assert db.query(CompanyDatasetReadiness).count() == 0

                # The Phase 0 writer must recognize the company-scoped identity if it later sees this company again.
                phase0_events = normalize_action_response(_corporate_action_response())
                reused = stage0._persist_actions(
                    db, phase0_events, company_isin=ISINS[0],
                    evidence_hash=db.get(CollectionJob, jobs[0]).output_refs["corporate_actions_raw"],
                    now=datetime.now(timezone.utc),
                )
                assert len(reused) == 5
                replayed = market_actions._persist_company_actions(
                    db, phase0_events, company_isin=ISINS[0],
                    evidence_hash=db.get(CollectionJob, jobs[0]).output_refs["corporate_actions_raw"],
                    store=store, now=datetime.now(timezone.utc),
                )
                assert len(replayed) == 5
                provider_marked_verified = [
                    event.model_copy(update={"verification_state": "verified"})
                    if event.event_type != "cash_dividend" else event
                    for event in phase0_events
                ]
                new_isin = "INE000Z01011"
                db.add(Company(isin=new_isin, legal_name="Fixture Company 3"))
                db.flush()
                phase0_new_rows = stage0._persist_actions(
                    db, provider_marked_verified, company_isin=new_isin,
                    evidence_hash=db.get(CollectionJob, jobs[0]).output_refs["corporate_actions_raw"],
                    now=datetime.now(timezone.utc),
                )
                assert {row.event_type: row.verification_state for row in phase0_new_rows} == {
                    "cash_dividend": "not_applicable", "bonus": "needs_review", "split": "needs_review",
                    "rights": "needs_review", "demerger": "needs_review",
                }
                db.commit()
                assert db.query(CorporateAction).count() == 15
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous_override
        engine.dispose()


def test_job_status_returns_ordered_fetch_attempt_metadata_without_raw_evidence(db):
    from app.models import CollectionJob

    isin = "INE333C01012"
    db.add(Company(isin=isin, legal_name="Fixture Company"))
    now = datetime(2026, 11, 24, tzinfo=timezone.utc)
    db.add(CollectionJob(
        id="job-observability", idempotency_key="a" * 64, company_isin=isin,
        source="upstox", adapter_family="market_data", operation="collect_corporate_actions",
        scope={}, requested_from_date=date(2026, 11, 24), requested_to_date=date(2026, 11, 24),
        attempts=2, status="completed", output_refs={}, created_at=now, updated_at=now,
    ))
    for attempt_no, attempted_at in ((2, now + timedelta(seconds=1)), (1, now)):
        db.add(FetchEvent(
            job_id="job-observability", source="upstox", adapter_family="market_data",
            operation="corporate_actions", endpoint="https://source.test/events",
            attempt_no=attempt_no, outcome="success", http_status=200, duration_ms=5,
            response_sha256="b" * 64, body_snippet_sha256="c" * 64,
            response_object_hash="d" * 64, egress_profile_id="test",
            classification_evidence={"response_headers": {"authorization": "Bearer do-not-expose"}},
            attempted_at=attempted_at,
        ))
    db.commit()

    result = get_job("job-observability", db)
    attempts = result["fetch_events"]
    assert [event["attempt_no"] for event in attempts] == [1, 2]
    assert attempts[0]["response_object_hash"] == "d" * 64
    assert all("endpoint" not in event and "classification_evidence" not in event for event in attempts)
    assert "do-not-expose" not in str(result)
