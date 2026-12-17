import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import ProviderError
from app.core.rate_limit import PersistentPilotRateLimiter
from app.db import Base
from app.models import CollectionJob, Company, FetchEvent, SourceRateLock


def test_rate_limiter_refuses_sources_without_an_explicit_policy():
    with pytest.raises(ValueError, match="No rate-limit policy"):
        asyncio.run(PersistentPilotRateLimiter().reserve(None, source="nse"))


def test_upstox_rate_window_serializes_reservations_across_limiter_instances(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'rate_limit.sqlite'}",
        connect_args={"timeout": 10},
    )
    Base.metadata.create_all(engine)
    day = date(2026, 11, 23)
    with Session(engine) as db:
        db.add(Company(isin="INE002A01018", legal_name="RELIANCE INDUSTRIES LIMITED"))
        for job_id in ("request-one", "request-two"):
            db.add(CollectionJob(
                id=job_id,
                idempotency_key=job_id.ljust(64, "0"),
                company_isin="INE002A01018",
                source="upstox",
                adapter_family="market_data",
                operation="test",
                scope={},
                requested_from_date=day,
                requested_to_date=day,
                attempts=0,
                status="queued",
                output_refs={},
            ))
        db.commit()

    start = Barrier(2)

    def reserve(job_id):
        with Session(engine) as db:
            start.wait(timeout=5)

            async def make_reservation():
                return await PersistentPilotRateLimiter().reserve(
                    db,
                    job_id=job_id,
                    source="upstox",
                    adapter_family="market_data",
                    operation="test",
                    endpoint="https://api.upstox.com/test",
                    attempt_no=1,
                    egress_profile_id="test",
                    classification_evidence={},
                )

            return asyncio.run(make_reservation()).attempted_at

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(reserve, "request-one")
            second = pool.submit(reserve, "request-two")
            timestamps = sorted((first.result(timeout=30), second.result(timeout=30)))

        assert (timestamps[1] - timestamps[0]).total_seconds() >= 0.9
        with Session(engine) as db:
            events = db.scalars(select(FetchEvent)).all()
            assert len(events) == 2
            assert all(event.outcome == "started" for event in events)
    finally:
        engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_upstox_rate_window_serializes_concurrent_sessions():
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"rate_limit_test_{uuid4().hex}"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        day = date(2026, 11, 23)
        with sessions() as db:
            db.add(Company(isin="INE002A01018", legal_name="RELIANCE INDUSTRIES LIMITED"))
            db.flush()
            for job_id in ("pg-request-one", "pg-request-two"):
                db.add(CollectionJob(
                    id=job_id,
                    idempotency_key=job_id.ljust(64, "0"),
                    company_isin="INE002A01018",
                    source="upstox",
                    adapter_family="market_data",
                    operation="test",
                    scope={},
                    requested_from_date=day,
                    requested_to_date=day,
                    attempts=0,
                    status="queued",
                    output_refs={},
                ))
            db.commit()

        start = Barrier(2)

        def reserve(job_id):
            with sessions() as db:
                start.wait(timeout=5)

                async def make_reservation():
                    return await PersistentPilotRateLimiter().reserve(
                        db,
                        job_id=job_id,
                        source="upstox",
                        adapter_family="market_data",
                        operation="test",
                        endpoint="https://api.upstox.com/test",
                        attempt_no=1,
                        egress_profile_id="test",
                        classification_evidence={},
                    )

                return asyncio.run(make_reservation()).attempted_at

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(reserve, "pg-request-one")
            second = pool.submit(reserve, "pg-request-two")
            timestamps = sorted((first.result(timeout=10), second.result(timeout=10)))
        assert (timestamps[1] - timestamps[0]).total_seconds() >= 0.9
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()


def test_breaker_opens_on_five_transient_failures_and_honors_long_retry_after(db, monkeypatch):
    monkeypatch.setattr(PersistentPilotRateLimiter, "per_second", 100)
    monkeypatch.setattr(PersistentPilotRateLimiter, "per_minute", 100)
    monkeypatch.setattr(PersistentPilotRateLimiter, "per_30_minutes", 100)
    db.add(Company(isin="INE002A01018", legal_name="Fixture Company"))
    db.add(CollectionJob(
        id="breaker-job", idempotency_key="b" * 64, company_isin="INE002A01018",
        source="upstox", adapter_family="market_data", operation="test", scope={},
        requested_from_date=date(2026, 11, 23), requested_to_date=date(2026, 11, 23),
        attempts=1, status="running", output_refs={},
    ))
    db.commit()
    limiter = PersistentPilotRateLimiter()

    for attempt in range(1, 6):
        event = asyncio.run(limiter.reserve(db, job_id="breaker-job", source="upstox",
            adapter_family="market_data", operation="test", endpoint="https://api.upstox.com/test",
            attempt_no=attempt, egress_profile_id="test", classification_evidence={}))
        event.outcome = "failed"
        event.error_class = "429" if attempt == 5 else "transient_5xx"
        if attempt == 5:
            event.classification_evidence = {**event.classification_evidence,
                                             "response_headers": {"retry-after": "3600"}}
        limiter.record_result(db, event, success=False, error_class=event.error_class)

    state = db.get(SourceRateLock, "upstox")
    assert state.transient_failure_count == 5
    opened_until = state.breaker_open_until
    opened_until = opened_until.replace(tzinfo=timezone.utc) if opened_until.tzinfo is None else opened_until
    assert opened_until > datetime.now(timezone.utc) + timedelta(minutes=59)
    with pytest.raises(ProviderError, match="cooling down"):
        asyncio.run(limiter.reserve(db, job_id="breaker-job", source="upstox",
            adapter_family="market_data", operation="test", endpoint="https://api.upstox.com/test",
            attempt_no=6, egress_profile_id="test", classification_evidence={}))
    blocked = db.scalars(select(FetchEvent).where(FetchEvent.outcome == "blocked")).one()
    assert blocked.error_class == "circuit_open"
    assert blocked.classification_evidence["retry_after_seconds"] > 3500


def test_breaker_allows_one_half_open_probe_and_reopens_after_failed_recovery(db, monkeypatch):
    monkeypatch.setattr(PersistentPilotRateLimiter, "per_second", 100)
    monkeypatch.setattr(PersistentPilotRateLimiter, "per_minute", 100)
    monkeypatch.setattr(PersistentPilotRateLimiter, "per_30_minutes", 100)
    db.add(Company(isin="INE002A01018", legal_name="Fixture Company"))
    db.add(CollectionJob(
        id="probe-job", idempotency_key="c" * 64, company_isin="INE002A01018",
        source="upstox", adapter_family="market_data", operation="test", scope={},
        requested_from_date=date(2026, 11, 23), requested_to_date=date(2026, 11, 23),
        attempts=1, status="running", output_refs={},
    ))
    db.add(SourceRateLock(source="upstox", lock_version=0, transient_failure_count=5,
        failure_window_started_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        breaker_open_until=datetime.now(timezone.utc) - timedelta(seconds=1)))
    db.commit()
    limiter = PersistentPilotRateLimiter()
    fields = dict(job_id="probe-job", source="upstox", adapter_family="market_data",
        operation="test", endpoint="https://api.upstox.com/test", egress_profile_id="test",
        classification_evidence={})

    probe = asyncio.run(limiter.reserve(db, attempt_no=1, **fields))
    assert probe.classification_evidence["half_open_probe"] is True
    with pytest.raises(ProviderError, match="cooling down"):
        asyncio.run(limiter.reserve(db, attempt_no=2, **fields))
    limiter.record_result(db, probe, success=False, error_class="401")
    state = db.get(SourceRateLock, "upstox")
    opened_until = state.breaker_open_until
    opened_until = opened_until.replace(tzinfo=timezone.utc) if opened_until.tzinfo is None else opened_until
    assert opened_until > datetime.now(timezone.utc) + timedelta(minutes=4)
    assert state.breaker_probe_until is None


def test_non_transient_failure_breaks_the_consecutive_transient_streak(db):
    db.add(Company(isin="INE002A01018", legal_name="Fixture Company"))
    db.add(CollectionJob(
        id="auth-job", idempotency_key="d" * 64, company_isin="INE002A01018",
        source="upstox", adapter_family="market_data", operation="test", scope={},
        requested_from_date=date(2026, 11, 23), requested_to_date=date(2026, 11, 23),
        attempts=1, status="running", output_refs={},
    ))
    db.add(SourceRateLock(source="upstox", lock_version=0, transient_failure_count=4,
        failure_window_started_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
    db.commit()
    event = FetchEvent(job_id="auth-job", source="upstox", adapter_family="market_data",
        operation="test", endpoint="https://api.upstox.com/test", attempt_no=1,
        outcome="failed", error_class="401", egress_profile_id="test", classification_evidence={})
    db.add(event)
    db.flush()
    PersistentPilotRateLimiter().record_result(db, event, success=False, error_class="401")
    state = db.get(SourceRateLock, "upstox")
    assert state.transient_failure_count == 0
    assert state.breaker_open_until is None


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_circuit_breaker_state_persists_across_sessions():
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"circuit_test_{uuid4().hex}"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        with sessions() as db:
            db.add(Company(isin="INE002A01018", legal_name="Fixture Company"))
            db.flush()
            db.add(CollectionJob(
                id="pg-breaker-job", idempotency_key="e" * 64, company_isin="INE002A01018",
                source="upstox", adapter_family="market_data", operation="test", scope={},
                requested_from_date=date(2026, 11, 23), requested_to_date=date(2026, 11, 23),
                attempts=1, status="running", output_refs={},
            ))
            db.commit()
            limiter = PersistentPilotRateLimiter()
            for attempt in range(1, 6):
                event = FetchEvent(job_id="pg-breaker-job", source="upstox", adapter_family="market_data",
                    operation="test", endpoint="https://api.upstox.com/test", attempt_no=attempt,
                    outcome="failed", error_class="transient_5xx", egress_profile_id="test",
                    classification_evidence={})
                db.add(event)
                db.flush()
                limiter.record_result(db, event, success=False, error_class="transient_5xx")
        with sessions() as db:
            state = db.get(SourceRateLock, "upstox")
            assert state.transient_failure_count == 5
            assert state.breaker_open_until is not None
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()


def test_unbudgeted_source_allows_only_one_active_request_across_jobs(db):
    db.add_all([
        Company(isin="INE002A01018", legal_name="First Company"),
        Company(isin="INE467B01029", legal_name="Second Company"),
    ])
    db.flush()
    for job_id, isin in (("nse-one", "INE002A01018"), ("nse-two", "INE467B01029")):
        db.add(CollectionJob(id=job_id, idempotency_key=job_id.ljust(64, "0"), company_isin=isin,
            source="nse", adapter_family="filing", operation="test", scope={},
            requested_from_date=date(2026, 11, 23), requested_to_date=date(2026, 11, 23),
            attempts=1, status="running", output_refs={}))
    db.commit()
    limiter = PersistentPilotRateLimiter()
    fields = lambda job_id: dict(job_id=job_id, source="nse", adapter_family="filing",
        operation="download_ixbrl", endpoint="https://www.nseindia.com/test",
        attempt_no=1, egress_profile_id="test", classification_evidence={})

    assert limiter.check_allowed(db, source="nse", event_fields=fields("nse-one")) is False
    with pytest.raises(ProviderError, match="Another bounded NSE request"):
        limiter.check_allowed(db, source="nse", event_fields=fields("nse-two"))
    blocked = db.scalar(select(FetchEvent).where(FetchEvent.job_id == "nse-two"))
    assert blocked.outcome == "blocked" and blocked.error_class == "source_busy"

    finished = FetchEvent(**fields("nse-one"), outcome="success", attempted_at=datetime.now(timezone.utc))
    finished.classification_evidence = {"half_open_probe": False}
    db.add(finished)
    db.flush()
    limiter.record_result(db, finished, success=True)
    assert limiter.check_allowed(db, source="nse", event_fields=fields("nse-two")) is False
