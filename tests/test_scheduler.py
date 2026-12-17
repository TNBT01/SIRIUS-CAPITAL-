from email.utils import format_datetime
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy import create_engine, inspect, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

import app.worker as worker
from app.db import Base, ensure_job_lease_columns
from app.models import CollectionJob, Company, CompanyDatasetReadiness, FetchEvent, WorkerHeartbeat
from app.services.filings import process_claimed_nse_filing
from app.services.fundamentals import (
    BALANCE_SHEET_OPERATION, CASH_FLOW_OPERATION, QUARTERLY_INCOME_STATEMENT_OPERATION,
    SHARE_HOLDINGS_OPERATION,
)
from app.services.instruments import INSTRUMENT_REFRESH_OPERATION
from app.services.market_history import DAILY_CANDLE_OPERATION
from app.services.market_actions import CORPORATE_ACTIONS_OPERATION
from app.services.scheduler import (
    _queued_jobs_statement,
    _recover_expired_running_jobs,
    _fail_dispatch,
    _requeue_due_retries,
    claim_next_job,
)


def test_claim_next_job_uses_fifo_and_increments_attempts(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.sqlite'}")
    Base.metadata.create_all(engine)
    day = date(2026, 11, 23)
    with Session(engine) as db:
        db.add(Company(isin="INE002A01018", legal_name="RELIANCE INDUSTRIES LIMITED"))
        for job_id, created_at in (("older", datetime(2026, 1, 1, tzinfo=timezone.utc)),
                                   ("newer", datetime(2026, 1, 2, tzinfo=timezone.utc))):
            db.add(CollectionJob(
                id=job_id,
                idempotency_key=job_id.ljust(64, "0"),
                company_isin="INE002A01018",
                source="nse",
                adapter_family="filing",
                operation="discover_download_parse_ixbrl",
                scope={},
                requested_from_date=day,
                requested_to_date=day,
                attempts=0,
                status="queued",
                output_refs={},
                created_at=created_at,
                updated_at=created_at,
            ))
        db.commit()

        first = claim_next_job(db)
        second = claim_next_job(db)
        assert (first.id, first.status, first.attempts) == ("older", "running", 1)
        assert (second.id, second.status, second.attempts) == ("newer", "running", 1)
        first_expiry = first.lease_expires_at.replace(tzinfo=timezone.utc) if first.lease_expires_at.tzinfo is None else first.lease_expires_at
        assert first.lease_owner_id and first_expiry > datetime.now(timezone.utc)
        assert second.lease_owner_id and second.lease_owner_id != first.lease_owner_id
        assert claim_next_job(db) is None
    engine.dispose()


def test_recovery_requeues_expired_leases_and_stops_at_attempt_cap(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'leases.sqlite'}")
    Base.metadata.create_all(engine)
    now = datetime.now(timezone.utc)
    day = date(2026, 11, 23)
    with Session(engine) as db:
        db.add(Company(isin="INE002A01018", legal_name="RELIANCE INDUSTRIES LIMITED"))
        for job_id, attempts, owner, expiry in (
            ("expired", 1, "old-owner", now - timedelta(seconds=1)),
            ("exhausted", 3, "spent-owner", now - timedelta(seconds=1)),
            ("active", 1, "active-owner", now + timedelta(minutes=2)),
            ("legacy", 1, None, None),
        ):
            db.add(CollectionJob(
                id=job_id,
                idempotency_key=job_id.ljust(64, "0"),
                company_isin="INE002A01018",
                source="nse",
                adapter_family="filing",
                operation="discover_download_parse_ixbrl",
                scope={},
                requested_from_date=day,
                requested_to_date=day,
                attempts=attempts,
                status="running",
                lease_owner_id=owner,
                lease_expires_at=expiry,
                output_refs={},
            ))
        db.commit()

        assert _recover_expired_running_jobs(db) == 2
        statuses = dict(db.execute(select(CollectionJob.id, CollectionJob.status)).all())
        assert statuses == {
            "expired": "queued",
            "exhausted": "failed",
            "active": "running",
            "legacy": "running",
        }
        assert db.get(CollectionJob, "exhausted").error_code == "worker_lease_expired"
        retry = claim_next_job(db)
        assert retry.id == "expired" and retry.attempts == 2
        assert retry.lease_owner_id != "old-owner"
    engine.dispose()


def test_expired_worker_cannot_process_after_lease_loss(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'stale-worker.sqlite'}")
    Base.metadata.create_all(engine)
    day = date(2026, 11, 23)
    with Session(engine) as db:
        db.add(Company(isin="INE002A01018", legal_name="RELIANCE INDUSTRIES LIMITED"))
        job = CollectionJob(
            id="stale",
            idempotency_key="stale".ljust(64, "0"),
            company_isin="INE002A01018",
            source="nse",
            adapter_family="filing",
            operation="discover_download_parse_ixbrl",
            scope={},
            requested_from_date=day,
            requested_to_date=day,
            attempts=1,
            status="running",
            lease_owner_id="old-owner",
            lease_expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            output_refs={},
        )
        db.add(job)
        db.commit()

        result = process_claimed_nse_filing(db, SimpleNamespace(), None, job, adapter=SimpleNamespace())
        assert result.status == "lease_lost"
        assert db.get(CollectionJob, "stale").status == "running"
    engine.dispose()


def test_expired_worker_cannot_mark_reclaimed_job_failed(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'stale-dispatch.sqlite'}")
    Base.metadata.create_all(engine)
    day = date(2026, 11, 23)
    with Session(engine) as db:
        db.add(Company(isin="INE002A01018", legal_name="RELIANCE INDUSTRIES LIMITED"))
        job = CollectionJob(
            id="stale-dispatch",
            idempotency_key="dispatch".ljust(64, "0"),
            company_isin="INE002A01018",
            source="nse",
            adapter_family="filing",
            operation="unsupported",
            scope={},
            requested_from_date=day,
            requested_to_date=day,
            attempts=1,
            status="running",
            lease_owner_id="old-owner",
            lease_expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            output_refs={},
        )
        db.add(job)
        db.commit()

        result = _fail_dispatch(db, job, "unsupported_job", "unsupported")
        assert result.status == "lease_lost"
        assert db.get(CollectionJob, job.id).status == "running"
    engine.dispose()


def test_startup_migration_adds_lease_columns_to_existing_table(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.sqlite'}")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE collection_jobs (id VARCHAR(36) PRIMARY KEY)")

    ensure_job_lease_columns(engine)

    columns = {column["name"] for column in inspect(engine).get_columns("collection_jobs")}
    assert {"lease_owner_id", "lease_expires_at"} <= columns
    assert "ix_collection_jobs_lease_expires_at" in {
        index["name"] for index in inspect(engine).get_indexes("collection_jobs")
    }
    engine.dispose()


def test_claim_query_compiles_with_postgresql_skip_locked():
    query = str(_queued_jobs_statement().compile(dialect=postgresql.dialect())).upper()
    assert "FOR UPDATE SKIP LOCKED" in query


def test_worker_requeues_only_due_transient_failures(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'retries.sqlite'}")
    Base.metadata.create_all(engine)
    now = datetime.now(timezone.utc)
    day = date(2026, 11, 23)
    with Session(engine) as db:
        db.add(Company(isin="INE002A01018", legal_name="RELIANCE INDUSTRIES LIMITED"))
        for job_id, classification, delay, outcome, attempts in (
            ("transient", "transient_timeout", 0, "failed", 1),
            ("rate_limited", "429", 3600, "failed", 1),
            ("parse_error", None, None, "success", 1),
            ("exhausted", "transient_timeout", 0, "failed", 3),
        ):
            db.add(CollectionJob(
                id=job_id,
                idempotency_key=job_id.ljust(64, "0"),
                company_isin="INE002A01018",
                source="nse",
                adapter_family="filing",
                operation="discover_download_parse_ixbrl",
                scope={},
                requested_from_date=day,
                requested_to_date=day,
                attempts=attempts,
                status="failed",
                output_refs={},
                error_code="transient_timeout" if classification else "DataValidationError",
            ))
            db.add(FetchEvent(
                job_id=job_id,
                source="nse",
                adapter_family="filing",
                operation="download_ixbrl",
                endpoint="https://nsearchives.nseindia.com/corporate/ixbrl/sample_iXBRL_WEB.html",
                requested_from_date=day,
                requested_to_date=day,
                attempt_no=attempts,
                outcome=outcome,
                egress_profile_id="direct-default",
                classification_evidence={
                    "classification": classification,
                    "retry_after_seconds": delay,
                },
                attempted_at=now - timedelta(seconds=10),
            ))
        db.commit()

        assert _requeue_due_retries(db) == 1
        statuses = dict(db.execute(select(CollectionJob.id, CollectionJob.status)).all())
        assert statuses == {
            "transient": "queued",
            "rate_limited": "failed",
            "parse_error": "failed",
            "exhausted": "failed",
        }
        retry = claim_next_job(db)
        assert (retry.id, retry.attempts) == ("transient", 2)


def test_worker_once_reports_idle_without_queued_jobs(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'worker.sqlite'}")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(worker, "get_settings", lambda: SimpleNamespace(data_objects_dir=tmp_path / "objects"))
    monkeypatch.setattr(worker, "init_db", lambda: None)
    monkeypatch.setattr(worker, "SessionLocal", lambda: Session(engine))
    monkeypatch.setattr(worker, "queue_due_daily_run", lambda db, settings: None)

    assert worker.run_once() == {"status": "idle"}
    with Session(engine) as db:
        heartbeat = db.query(WorkerHeartbeat).one()
        assert heartbeat.state == "idle"
        assert heartbeat.current_operation is None
        assert heartbeat.heartbeat_at is not None
    engine.dispose()


def test_worker_refreshes_dataset_readiness_after_terminal_collection(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'worker-readiness.sqlite'}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Company(isin="INE123A01011", legal_name="Fixture Company"))
        db.add(CompanyDatasetReadiness(
            company_isin="INE123A01011", dataset_family="market_candles_adjusted", state="needs_review",
            missing_periods=[], requirement_policy_version="readiness_v2",
            observed_coverage={"policy": {"profile_max_age_days": 21}},
        ))
        db.add(CollectionJob(
            id="completed-job", idempotency_key="c" * 64, company_isin="INE123A01011",
            source="upstox", adapter_family="market_data", operation="collect_company_profile",
            scope={"company_isin": "INE123A01011"}, requested_from_date=date(2026, 11, 23),
            requested_to_date=date(2026, 11, 23), attempts=1, status="completed", output_refs={},
        ))
        db.commit()
    settings = SimpleNamespace(data_objects_dir=tmp_path / "objects", daily_initial_candle_sessions=130)
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    monkeypatch.setattr(worker, "init_db", lambda: None)
    monkeypatch.setattr(worker, "SessionLocal", lambda: Session(engine))
    monkeypatch.setattr(worker, "queue_due_daily_run", lambda db, settings: None)
    monkeypatch.setattr(worker, "process_next_daily_run", lambda db, **kwargs: None)
    monkeypatch.setattr(
        worker, "run_next_collection_job",
        lambda db, store: SimpleNamespace(status="completed", job_id="completed-job"),
    )

    result = worker.run_once(initialize=False)

    assert result["readiness_refresh"] == {"status": "updated"}
    with Session(engine) as db:
        adjusted = db.query(CompanyDatasetReadiness).filter_by(
            company_isin="INE123A01011", dataset_family="market_candles_adjusted",
        ).one()
        assert adjusted.observed_coverage["policy"]["lookback_bars"] == 130
        assert adjusted.observed_coverage["policy"]["profile_max_age_days"] == 21
    engine.dispose()


def test_worker_requeues_only_due_transient_instrument_refresh_failures(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'instrument-retries.sqlite'}")
    Base.metadata.create_all(engine)
    now = datetime.now(timezone.utc)
    day = now.date()
    with Session(engine) as db:
        db.add(Company(isin="INE002A01018", legal_name="RELIANCE INDUSTRIES LIMITED"))
        jobs = (
            ("due", "transient_timeout", 1, None, "transient_timeout"),
            ("due_after_retry", "429", 1, "5", "429"),
            ("wait_seconds", "429", 1, "120", "429"),
            ("wait_date", "429", 1, format_datetime(now + timedelta(seconds=120), usegmt=True), "429"),
            ("validation", "data_validation_error", 1, None, "data_validation_error"),
            ("mismatch", "transient_timeout", 1, None, "transient_5xx"),
            ("exhausted", "transient_timeout", 3, None, "transient_timeout"),
        )
        for job_id, error_code, attempts, retry_after, event_error in jobs:
            db.add(CollectionJob(
                id=job_id, idempotency_key=job_id.ljust(64, "0"), company_isin="INE002A01018",
                source="upstox", adapter_family="market_data", operation=INSTRUMENT_REFRESH_OPERATION,
                scope={"company_isin": "INE002A01018", "exchanges": ["NSE"], "requested_on": day.isoformat()},
                requested_from_date=day, requested_to_date=day, attempts=attempts, status="failed",
                output_refs={}, error_code=error_code,
            ))
            headers = {"retry-after": retry_after} if retry_after else {}
            db.add(FetchEvent(
                job_id=job_id, source="upstox", adapter_family="market_data",
                operation="instrument_master", endpoint="https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz",
                attempt_no=attempts, outcome="failed", error_class=event_error,
                duration_ms=100, egress_profile_id="test",
                classification_evidence={"response_headers": headers},
                attempted_at=now - timedelta(seconds=10),
            ))
        db.add(CollectionJob(
            id="income_due", idempotency_key="income_due".ljust(64, "0"), company_isin="INE002A01018",
            source="upstox", adapter_family="market_data", operation=QUARTERLY_INCOME_STATEMENT_OPERATION,
            scope={"company_isin": "INE002A01018", "accounting_basis": "consolidated"},
            requested_from_date=day, requested_to_date=day, attempts=1, status="failed",
            output_refs={}, error_code="transient_timeout", created_at=now + timedelta(seconds=1),
        ))
        db.add(FetchEvent(
            job_id="income_due", source="upstox", adapter_family="market_data", operation="income_statement",
            endpoint="https://api.upstox.com/v2/fundamentals/INE002A01018/income-statement",
            attempt_no=1, outcome="failed", error_class="transient_timeout", duration_ms=100,
            egress_profile_id="test", classification_evidence={}, attempted_at=now - timedelta(seconds=10),
        ))
        db.add(CollectionJob(
            id="cash_flow_due", idempotency_key="cash_flow_due".ljust(64, "0"), company_isin="INE002A01018",
            source="upstox", adapter_family="market_data", operation=CASH_FLOW_OPERATION,
            scope={"company_isin": "INE002A01018", "accounting_basis": "consolidated"},
            requested_from_date=day, requested_to_date=day, attempts=1, status="failed",
            output_refs={}, error_code="transient_timeout", created_at=now + timedelta(seconds=2),
        ))
        db.add(FetchEvent(
            job_id="cash_flow_due", source="upstox", adapter_family="market_data", operation="cash_flow",
            endpoint="https://api.upstox.com/v2/fundamentals/INE002A01018/cash-flow",
            attempt_no=1, outcome="failed", error_class="transient_timeout", duration_ms=100,
            egress_profile_id="test", classification_evidence={}, attempted_at=now - timedelta(seconds=10),
        ))
        db.add(CollectionJob(
            id="balance_sheet_due", idempotency_key="balance_sheet_due".ljust(64, "0"),
            company_isin="INE002A01018", source="upstox", adapter_family="market_data",
            operation=BALANCE_SHEET_OPERATION,
            scope={"company_isin": "INE002A01018", "accounting_basis": "consolidated"},
            requested_from_date=day, requested_to_date=day, attempts=1, status="failed",
            output_refs={}, error_code="transient_timeout", created_at=now + timedelta(seconds=3),
        ))
        db.add(FetchEvent(
            job_id="balance_sheet_due", source="upstox", adapter_family="market_data", operation="balance_sheet",
            endpoint="https://api.upstox.com/v2/fundamentals/INE002A01018/balance-sheet",
            attempt_no=1, outcome="failed", error_class="transient_timeout", duration_ms=100,
            egress_profile_id="test", classification_evidence={}, attempted_at=now - timedelta(seconds=10),
        ))
        db.add(CollectionJob(
            id="share_holdings_due", idempotency_key="share_holdings_due".ljust(64, "0"),
            company_isin="INE002A01018", source="upstox", adapter_family="market_data",
            operation=SHARE_HOLDINGS_OPERATION,
            scope={"company_isin": "INE002A01018", "full_statement": False},
            requested_from_date=day, requested_to_date=day, attempts=1, status="failed",
            output_refs={}, error_code="transient_timeout", created_at=now + timedelta(seconds=4),
        ))
        db.add(FetchEvent(
            job_id="share_holdings_due", source="upstox", adapter_family="market_data", operation="share_holdings",
            endpoint="https://api.upstox.com/v2/fundamentals/INE002A01018/share-holdings",
            attempt_no=1, outcome="failed", error_class="transient_timeout", duration_ms=100,
            egress_profile_id="test", classification_evidence={}, attempted_at=now - timedelta(seconds=10),
        ))
        db.add(CollectionJob(
            id="daily_candles_due", idempotency_key="daily_candles_due".ljust(64, "0"),
            company_isin="INE002A01018", source="upstox", adapter_family="market_data",
            operation=DAILY_CANDLE_OPERATION,
            scope={"company_isin": "INE002A01018", "exchange": "NSE", "timeframe": "1D"},
            requested_from_date=day, requested_to_date=day, attempts=1, status="failed",
            output_refs={}, error_code="transient_timeout", created_at=now + timedelta(seconds=5),
        ))
        db.add(FetchEvent(
            job_id="daily_candles_due", source="upstox", adapter_family="market_data",
            operation="historical_candles",
            endpoint="https://api.upstox.com/v3/historical-candle/NSE_EQ%7CINE002A01018/days/1",
            attempt_no=1, outcome="failed", error_class="transient_timeout", duration_ms=100,
            egress_profile_id="test", classification_evidence={}, attempted_at=now - timedelta(seconds=10),
        ))
        db.add(CollectionJob(
            id="corporate_actions_due", idempotency_key="corporate_actions_due".ljust(64, "0"),
            company_isin="INE002A01018", source="upstox", adapter_family="market_data",
            operation=CORPORATE_ACTIONS_OPERATION,
            scope={"company_isin": "INE002A01018", "mapped_instrument_keys": ["NSE_EQ|INE002A01018"]},
            requested_from_date=day, requested_to_date=day, attempts=1, status="failed",
            output_refs={}, error_code="transient_timeout", created_at=now + timedelta(seconds=6),
        ))
        db.add(FetchEvent(
            job_id="corporate_actions_due", source="upstox", adapter_family="market_data",
            operation="corporate_actions",
            endpoint="https://api.upstox.com/v2/fundamentals/INE002A01018/corporate-actions",
            attempt_no=1, outcome="failed", error_class="transient_timeout", duration_ms=100,
            egress_profile_id="test", classification_evidence={}, attempted_at=now - timedelta(seconds=10),
        ))
        db.commit()

        assert _requeue_due_retries(db) == 8
        statuses = dict(db.execute(select(CollectionJob.id, CollectionJob.status)).all())
        assert statuses == {
            "due": "queued", "due_after_retry": "queued", "wait_seconds": "failed", "wait_date": "failed",
            "validation": "failed", "mismatch": "failed", "exhausted": "failed",
            "income_due": "queued", "cash_flow_due": "queued", "balance_sheet_due": "queued",
            "share_holdings_due": "queued", "daily_candles_due": "queued",
            "corporate_actions_due": "queued",
        }
        retry = claim_next_job(db)
        assert (retry.id, retry.attempts) == ("due", 2)
    engine.dispose()


def test_startup_migration_adds_circuit_columns_without_rewriting_lock_rows(tmp_path):
    from sqlalchemy import create_engine, inspect
    from app.db import ensure_source_circuit_columns

    engine = create_engine(f"sqlite:///{tmp_path / 'old_rate_locks.sqlite'}")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE source_rate_locks (source VARCHAR(40) PRIMARY KEY, lock_version INTEGER NOT NULL)")
        connection.exec_driver_sql("INSERT INTO source_rate_locks (source, lock_version) VALUES ('upstox', 7)")
    ensure_source_circuit_columns(engine)
    with engine.connect() as connection:
        columns = {column["name"] for column in inspect(connection).get_columns("source_rate_locks")}
        row = connection.exec_driver_sql("SELECT source, lock_version, transient_failure_count FROM source_rate_locks").one()
    assert {"transient_failure_count", "failure_window_started_at", "breaker_open_until", "breaker_probe_until"} <= columns
    assert tuple(row) == ("upstox", 7, 0)
    engine.dispose()


def test_worker_periodic_heartbeat_preserves_operation_and_lease(db, monkeypatch):
    from datetime import datetime, timezone, timedelta
    worker_id = f"{worker.socket.gethostname()}:{worker.os.getpid()}"
    old = datetime.now(timezone.utc) - timedelta(minutes=5)
    db.add(WorkerHeartbeat(worker_id=worker_id, state="running", current_operation="extract_discovered_filing", heartbeat_at=old))
    db.commit()
    class Tick:
        calls = 0
        def wait(self, seconds):
            self.calls += 1
            return self.calls > 1
    class BorrowedSession:
        def __enter__(self): return db
        def __exit__(self, *args): pass
    monkeypatch.setattr(worker, "SessionLocal", BorrowedSession)
    worker._heartbeat_loop(Tick())
    db.expire_all()
    row = db.get(WorkerHeartbeat, worker_id)
    assert row.heartbeat_at.replace(tzinfo=timezone.utc) > old
    assert row.state == "running" and row.current_operation == "extract_discovered_filing"


def test_worker_loop_refuses_when_another_process_owns_lock(monkeypatch):
    from unittest.mock import MagicMock
    engine = MagicMock()
    engine.dialect.name = "postgresql"
    session = MagicMock()
    session.__enter__.return_value.get_bind.return_value = engine
    monkeypatch.setattr(worker, "SessionLocal", lambda: session)
    connection = engine.connect.return_value.__enter__.return_value
    connection.scalar.return_value = False
    run = MagicMock()
    monkeypatch.setattr(worker, "_run_forever", run)
    worker.run_forever()
    run.assert_not_called()
    connection.commit.assert_called_once()
    assert connection.scalar.call_args.args[1]["key"] != 0x534952495553
