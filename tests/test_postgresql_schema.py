import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from threading import Barrier, Event
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint, create_engine, inspect, select, update, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.adapters.nse_filings import NSEFilingAdapter, NSEListingEntry
from app.config import Settings
from app.db import Base, _initialize_database, ensure_corporate_action_review_columns
from app import models  # noqa: F401
from app.models import (
    ApprovalBatch, ApprovalDecision, ApprovalDecisionDetection, CollectionJob, Company,
    CompanyDatasetReadiness, DailyCollectionRun, DailyRunTechnicalDetection, FetchEvent, FundamentalEvaluation,
    ManagementGuidanceClaim, ManagementGuidanceResolution, OutcomeObservation, OutcomeResearchRun,
    FinancialFact, FinancialReconciliation, WorkerHeartbeat,
    ExchangeTradingCalendar, Instrument, NormalizedFinancialRecord, SourceDocument, TechnicalPatternResult,
)
from app.services.filings import collect_nse_filing
from app.services.fundamentals import (
    enqueue_balance_sheet, enqueue_cash_flow, enqueue_quarterly_income_statement, enqueue_share_holdings,
)
from app.services.market_history import enqueue_daily_candle_collection
from app.services.market_actions import enqueue_corporate_action_collection
from app.services.scheduler import _recover_expired_running_jobs, claim_next_job
from app.services.readiness import calculate_company_readiness
from app.services.exchange_calendar import import_trading_calendar
from app.services.exchange_calendar import seed_nse_2026_calendar
from app.services.daily_pipeline import link_daily_run_detections, process_next_daily_run, queue_due_daily_run
from app.services.universe import enqueue_universe_candle_batch, seed_universe_companies
from app.services.approvals import commit_approval_batch, create_approval_snapshot
from app.services.stage0 import COMPANY_ISIN, _ensure_company, _get_or_create_job
from app.storage.object_store import LocalObjectStore


PHASE0_TABLES = {
    "companies", "instruments", "collection_jobs", "fetch_events",
    "market_candles_raw", "corporate_actions", "corporate_action_reviews", "market_candles_adjusted",
    "company_dataset_readiness",
}
PHASE1_TABLES = {"source_documents", "financial_facts"}
PHASE2_TABLES = {
    "source_rate_locks", "nse_report_imports", "nse_report_rows",
    "normalized_financial_records", "financial_reconciliations", "exchange_trading_calendars",
    "daily_collection_runs",
}
TABLES = PHASE0_TABLES | PHASE1_TABLES | PHASE2_TABLES | {
    "technical_pattern_results", "daily_run_technical_detections",
}
APPROVAL_TABLES = {"approval_batches", "approval_decisions", "approval_decision_detections"}
ALL_TABLES = TABLES | APPROVAL_TABLES | {
    "fundamental_evaluations", "management_guidance_claims", "management_guidance_resolutions",
    "outcome_observations",
    "outcome_research_runs",
    "worker_heartbeats",
    "research_watchlists",
    "nse_listing_registers",
}


def test_corporate_action_review_migration_preserves_legacy_rows(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'corporate-action-migration.sqlite'}")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE corporate_actions (id INTEGER PRIMARY KEY, legacy_state TEXT)")
        connection.exec_driver_sql("INSERT INTO corporate_actions (id, legacy_state) VALUES (1, 'verified')")
    ensure_corporate_action_review_columns(engine)
    with engine.connect() as connection:
        columns = {item["name"] for item in inspect(connection).get_columns("corporate_actions")}
        assert "independent_evidence_object_hash" in columns
        assert connection.exec_driver_sql("SELECT legacy_state FROM corporate_actions WHERE id=1").scalar_one() == "verified"
    engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_concurrent_schema_initialization_is_serialized():
    database_url = os.environ["SIRIUS_TEST_POSTGRES_URL"]
    admin_engine = create_engine(database_url)
    schema = f"schema_init_test_{uuid4().hex}"
    test_engine = None
    try:
        with admin_engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = create_engine(database_url, connect_args={"options": f"-c search_path={schema}"})
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        barrier = Barrier(2)

        def initialize():
            barrier.wait(timeout=30)
            _initialize_database(test_engine, sessions)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(initialize) for _ in range(2)]
            for future in futures:
                future.result(timeout=120)

        names = set(inspect(test_engine).get_table_names())
        assert "companies" in names and "market_candles_raw" in names
        with sessions() as session:
            calendars = session.scalar(select(func.count()).select_from(ExchangeTradingCalendar).where(
                ExchangeTradingCalendar.exchange == "NSE",
                ExchangeTradingCalendar.segment == "NSE_EQ",
                ExchangeTradingCalendar.calendar_year == 2026,
            ))
            assert calendars == 1
    finally:
        if test_engine is not None:
            test_engine.dispose()
        with admin_engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        admin_engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_income_statement_jobs_are_idempotent():
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"income_job_test_{uuid4().hex}"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        now = datetime(2026, 11, 23, 12, tzinfo=timezone.utc)
        with sessions() as session:
            session.add(Company(isin=COMPANY_ISIN, legal_name="RELIANCE INDUSTRIES LIMITED"))
            session.commit()
            session.add(Instrument(
                instrument_key=f"NSE_EQ|{COMPANY_ISIN}", company_isin=COMPANY_ISIN,
                exchange="NSE", segment="NSE_EQ", instrument_type="EQ",
                trading_symbol="RELIANCE", name="RELIANCE INDUSTRIES LIMITED",
                active_in_latest_master=True, symbol_history=[],
                instrument_master_object_hash="a" * 64, source="upstox",
            ))
            session.commit()
            first = enqueue_quarterly_income_statement(
                session, company_isin=COMPANY_ISIN, accounting_basis="consolidated", now=now,
            )
            second = enqueue_quarterly_income_statement(
                session, company_isin=COMPANY_ISIN, accounting_basis="consolidated", now=now,
            )
            cash_first = enqueue_cash_flow(
                session, company_isin=COMPANY_ISIN, accounting_basis="consolidated", now=now,
            )
            cash_second = enqueue_cash_flow(
                session, company_isin=COMPANY_ISIN, accounting_basis="consolidated", now=now,
            )
            balance_first = enqueue_balance_sheet(
                session, company_isin=COMPANY_ISIN, accounting_basis="consolidated", now=now,
            )
            balance_second = enqueue_balance_sheet(
                session, company_isin=COMPANY_ISIN, accounting_basis="consolidated", now=now,
            )
            holdings_first = enqueue_share_holdings(session, company_isin=COMPANY_ISIN, now=now)
            holdings_second = enqueue_share_holdings(session, company_isin=COMPANY_ISIN, now=now)
            candles_first = enqueue_daily_candle_collection(
                session, company_isin=COMPANY_ISIN, exchange="NSE",
                from_date=date(2025, 1, 1), to_date=date(2025, 12, 31), now=now,
            )
            candles_second = enqueue_daily_candle_collection(
                session, company_isin=COMPANY_ISIN, exchange="NSE",
                from_date=date(2025, 1, 1), to_date=date(2025, 12, 31), now=now,
            )
            actions_first = enqueue_corporate_action_collection(
                session, company_isin=COMPANY_ISIN, now=now,
            )
            actions_second = enqueue_corporate_action_collection(
                session, company_isin=COMPANY_ISIN, now=now,
            )
            job = session.get(CollectionJob, first["job_id"])
            cash_job = session.get(CollectionJob, cash_first["job_id"])
            balance_job = session.get(CollectionJob, balance_first["job_id"])
            holdings_job = session.get(CollectionJob, holdings_first["job_id"])
            candles_job = session.get(CollectionJob, candles_first["job_id"])
            actions_job = session.get(CollectionJob, actions_first["job_id"])
            assert first["job_id"] == second["job_id"]
            assert first["status"] == second["status"] == job.status == "queued"
            assert job.scope["company_isin"] == COMPANY_ISIN
            assert job.scope["accounting_basis"] == "consolidated"
            assert job.scope["time_period"] == "quarterly" and job.scope["full_statement"] is True
            assert cash_first["job_id"] == cash_second["job_id"] != job.id
            assert cash_job.status == "queued" and cash_job.operation == "collect_cash_flow"
            assert "time_period" not in cash_job.scope and cash_job.scope["full_statement"] is True
            assert balance_first["job_id"] == balance_second["job_id"] not in {job.id, cash_job.id}
            assert balance_job.status == "queued" and balance_job.operation == "collect_balance_sheet"
            assert "time_period" not in balance_job.scope and balance_job.scope["full_statement"] is True
            assert holdings_first["job_id"] == holdings_second["job_id"] not in {job.id, cash_job.id, balance_job.id}
            assert holdings_job.status == "queued" and holdings_job.operation == "collect_share_holdings"
            assert "accounting_basis" not in holdings_job.scope and holdings_job.scope["full_statement"] is False
            assert candles_first["job_id"] == candles_second["job_id"] not in {
                job.id, cash_job.id, balance_job.id, holdings_job.id,
            }
            assert candles_job.status == "queued" and candles_job.operation == "collect_daily_candles"
            assert candles_job.scope["instrument_key"] == f"NSE_EQ|{COMPANY_ISIN}"
            assert candles_job.scope["instrument_master_snapshot_hash"] == "a" * 64
            assert candles_job.requested_from_date == date(2025, 1, 1)
            assert candles_job.requested_to_date == date(2025, 12, 31)
            assert actions_first["job_id"] == actions_second["job_id"] not in {
                job.id, cash_job.id, balance_job.id, holdings_job.id, candles_job.id,
            }
            assert actions_job.status == "queued" and actions_job.operation == "collect_corporate_actions"
            assert actions_job.scope["company_isin"] == COMPANY_ISIN
            assert actions_job.scope["mapped_instrument_keys"] == [f"NSE_EQ|{COMPANY_ISIN}"]
            assert set(session.scalars(select(CollectionJob.id)).all()) == {
                job.id, cash_job.id, balance_job.id, holdings_job.id, candles_job.id, actions_job.id,
            }
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_reflects_phase_tables_and_constraints():
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"phase0_test_{uuid4().hex}"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        inspector = inspect(engine)
        assert set(inspector.get_table_names(schema=schema)) == ALL_TABLES

        for name in ALL_TABLES:
            table = Base.metadata.tables[name]
            actual_columns = {column["name"]: column for column in inspector.get_columns(name, schema=schema)}
            assert set(actual_columns) == set(table.columns.keys())
            assert {column: reflected["nullable"] for column, reflected in actual_columns.items()} == {
                column.name: column.nullable for column in table.columns
            }
            assert tuple(inspector.get_pk_constraint(name, schema=schema)["constrained_columns"]) == tuple(
                column.name for column in table.primary_key.columns
            )
            expected_checks = {
                (constraint.name, str(constraint.sqltext))
                for constraint in table.constraints if isinstance(constraint, CheckConstraint)
            }
            actual_checks = {
                (constraint["name"], constraint["sqltext"])
                for constraint in inspector.get_check_constraints(name, schema=schema)
            }
            assert actual_checks == expected_checks
            expected_unique = {
                tuple(column.name for column in constraint.columns)
                for constraint in table.constraints if isinstance(constraint, UniqueConstraint)
            }
            actual_unique = {
                tuple(constraint["column_names"])
                for constraint in inspector.get_unique_constraints(name, schema=schema)
            }
            assert actual_unique == expected_unique
            expected_named_unique = {
                (constraint.name, tuple(column.name for column in constraint.columns))
                for constraint in table.constraints
                if isinstance(constraint, UniqueConstraint) and constraint.name
            }
            actual_named_unique = {
                (constraint["name"], tuple(constraint["column_names"]))
                for constraint in inspector.get_unique_constraints(name, schema=schema)
            }
            assert expected_named_unique <= actual_named_unique

            expected_foreign_keys = {
                (tuple(element.parent.name for element in constraint.elements),
                 constraint.elements[0].column.table.name,
                 tuple(element.column.name for element in constraint.elements))
                for constraint in table.constraints if isinstance(constraint, ForeignKeyConstraint)
            }
            actual_foreign_keys = {
                (tuple(constraint["constrained_columns"]),
                 constraint["referred_table"], tuple(constraint["referred_columns"]))
                for constraint in inspector.get_foreign_keys(name, schema=schema)
            }
            assert actual_foreign_keys == expected_foreign_keys
            expected_named_foreign_keys = {
                (constraint.name,
                 tuple(element.parent.name for element in constraint.elements),
                 constraint.elements[0].column.table.name,
                 tuple(element.column.name for element in constraint.elements))
                for constraint in table.constraints
                if isinstance(constraint, ForeignKeyConstraint) and constraint.name
            }
            actual_named_foreign_keys = {
                (constraint["name"], tuple(constraint["constrained_columns"]),
                 constraint["referred_table"], tuple(constraint["referred_columns"]))
                for constraint in inspector.get_foreign_keys(name, schema=schema)
            }
            assert expected_named_foreign_keys <= actual_named_foreign_keys

            expected_indexes = {
                (index.name, tuple(column.name for column in index.columns), bool(index.unique))
                for index in table.indexes
            }
            actual_indexes = {
                (index["name"], tuple(index["column_names"]), bool(index["unique"]))
                for index in inspector.get_indexes(name, schema=schema)
                if not index.get("duplicates_constraint")
            }
            assert actual_indexes == expected_indexes

        now = datetime(2024, 10, 25, tzinfo=timezone.utc)
        day = date(2024, 10, 25)
        job_id = str(uuid4())
        instrument_key = "NSE_EQ|INE000A01000"
        idempotency_key = "a" * 64
        records = {
            "companies": {"isin": "INE000A01000", "legal_name": "PostgreSQL schema test", "created_at": now},
            "fundamental_evaluations": {
                "id": "schema-fundamental-evaluation", "evaluation_key": "a" * 64,
                "company_isin": "INE000A01000", "accounting_basis": "consolidated",
                "status": "needs_rulebook", "calculation_policy_version": "fundamental_mvp_calculation_v1",
                "input_snapshot_sha256": "b" * 64, "input_record_ids": [],
                "approval_detection_ids": ["c" * 64],
                "result_json": {"verdict": "needs_rulebook", "production_qualification_enabled": False},
                "created_at": now,
            },
            "management_guidance_claims": {
                "id": "schema-guidance-claim", "claim_identity_sha256": "b" * 64,
                "company_isin": "INE000A01000", "source_document_id": "phase1-source-document",
                "source_evidence_sha256": "5" * 64,
                "source_quote": "Management expects revenue to increase.",
                "source_location": "Page 4, paragraph 2", "metric_concept": "revenue_growth_pct",
                "comparison_operator": "minimum", "target_value": Decimal("10"),
                "target_upper_value": None, "canonical_unit": "percent", "accounting_basis": "standalone",
                "baseline_period_start": date(2023, 7, 1), "baseline_period_end": date(2023, 9, 30),
                "target_period_start": date(2024, 7, 1), "target_period_end": date(2024, 9, 30),
                "target_period_type": "quarterly", "guidance_change": "new", "assumptions": None,
                "supersedes_claim_id": None, "actor_id": "local-user", "created_at": now,
            },
            "management_guidance_resolutions": {
                "id": "schema-guidance-resolution", "resolution_key": "c" * 64,
                "claim_id": "schema-guidance-claim", "status": "unresolved",
                "reason": "no_verified_actual_for_target_period", "actual_value": None,
                "actual_record_ids": [], "actual_evidence": [],
                "policy_version": "guidance_actual_comparison_v1", "evaluated_at": now,
            },
            "outcome_observations": {
                "id": "schema-outcome-observation", "observation_key": "d" * 64,
                "episode_key": "e" * 64, "company_isin": "INE000A01000",
                "anchor_detection_identity": "c" * 64, "decision_date": day,
                "entry_date": None, "status": "blocked",
                "policy_version": "daily_outcome_observation_v1", "policy_sha256": "f" * 64,
                "round_trip_cost_bps": Decimal("0"), "round_trip_slippage_bps": Decimal("0"),
                "input_snapshot_sha256": "1" * 64, "input_candle_ids": [],
                "detection_identities": ["c" * 64], "pattern_tags": ["VCP:horizontal_resistance"],
                "result_json": {"status": "blocked", "probability_estimates_enabled": False},
                "computed_at": now,
            },
            "outcome_research_runs": {
                "id": "schema-outcome-research-run", "run_key": "2" * 64,
                "policy_sha256": "f" * 64, "development_end": date(2024, 8, 31),
                "calibration_end": date(2024, 9, 30), "test_end": date(2024, 10, 31),
                "status": "completed", "input_observation_keys": ["d" * 64],
                "partition_observation_keys": {"development": ["d" * 64], "calibration": [], "test": []},
                "result_json": {"evaluation_type": "chronological_descriptive_holdout_no_model"},
                "created_at": now,
            },
            "worker_heartbeats": {
                "worker_id": "schema-worker:1234", "state": "idle",
                "current_operation": None, "last_completed_operation": "fixture_poll",
                "last_completed_at": now, "last_error_class": None, "heartbeat_at": now,
            },
            "source_rate_locks": {"source": "upstox", "lock_version": 1},
                "exchange_trading_calendars": {
                    "exchange": "NSE", "segment": "NSE_EQ", "calendar_year": 2026,
                    "revision": 1, "calendar_type": "trading", "coverage_start": date(2026, 1, 1),
                    "coverage_end": date(2026, 12, 31), "session_dates": ["2026-11-23"],
                    "special_sessions": {}, "source_ref": "fixture:postgres-schema",
                    "source_published_on": date(2025, 12, 12), "schedule_sha256": "a" * 64,
                    "imported_at": now,
                },
            "daily_collection_runs": {
                "id": "daily-run-schema-test", "session_date": day, "trigger": "manual",
                "status": "completed_with_issues", "step_checkpoints": {"calendar": {"status": "verified"}},
                "summary_json": {"fixture": True}, "requested_at": now, "updated_at": now,
            },
            "technical_pattern_results": {
                "identity_sha256": "c" * 64, "company_isin": "INE000A01000",
                "pattern": "VCP", "variant": "horizontal_resistance", "timeframe": "1D",
                "as_of": day, "state": "DATA_BLOCKED", "rulebook_version": "1.0-research",
                "rulebook_sha256": "d" * 64, "input_series_sha256": "e" * 64,
                "detected_at": now, "evidence": {"fixture": True},
                "production_qualification_enabled": False,
            },
            "daily_run_technical_detections": {
                "daily_run_id": "daily-run-schema-test", "detection_identity_sha256": "c" * 64,
                "linked_at": now,
            },
            "instruments": {
                "instrument_key": instrument_key, "company_isin": "INE000A01000", "exchange": "NSE",
                "segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "TEST",
                "name": "Schema test", "active_in_latest_master": True, "symbol_history": [],
                "instrument_master_object_hash": "b" * 64, "source": "test", "last_seen_at": now,
            },
            "collection_jobs": {
                "id": job_id, "idempotency_key": idempotency_key, "company_isin": "INE000A01000",
                "source": "test", "adapter_family": "market_data", "operation": "schema_test",
                "scope": {}, "requested_from_date": day, "requested_to_date": day, "attempts": 1,
                "status": "running", "output_refs": {}, "created_at": now, "updated_at": now,
            },
            "fetch_events": {
                "job_id": job_id, "source": "test", "adapter_family": "market_data",
                "operation": "candles", "endpoint": "https://test.invalid/candles", "attempt_no": 1,
                "outcome": "success", "egress_profile_id": "test", "classification_evidence": {},
                "attempted_at": now,
            },
            "source_documents": {
                "id": "phase1-source-document", "collection_job_id": job_id,
                "company_isin": "INE000A01000", "exchange": "NSE", "source": "nse",
                "source_document_id": "INTEGRATED_FILING_TEST_iXBRL_WEB.html",
                "source_url": "https://nsearchives.nseindia.com/corporate/ixbrl/INTEGRATED_FILING_TEST_iXBRL_WEB.html",
                "document_type": "integrated_filing_financial_ixbrl", "reporting_period_label": "Q2 FY25",
                "period_start": date(2024, 7, 1), "period_end": day, "filing_date": date(2024, 10, 25),
                "audited_status": "unaudited", "accounting_basis": "standalone",
                "revision_identity": "original", "content_sha256": "5" * 64,
                "storage_key": "5" * 64, "content_type": "text/html", "parse_status": "parsed",
                "parsed_object_hash": "6" * 64, "metadata_json": {"fixture": True}, "ingested_at": now,
            },
            "financial_facts": {
                "source_document_id": "phase1-source-document", "company_isin": "INE000A01000",
                "fact_identity_hash": "7" * 64, "raw_label": "Revenue from operations",
                "normalized_metric_name": "revenue from operations", "xbrl_qname": "in-gaap:RevenueFromOperations",
                "context_ref": "q2", "unit_ref": "inr", "dimensions": {}, "value_raw": "100",
                "numeric_value": Decimal("100"), "text_value": None, "unit": "iso4217:INR",
                "period_start": date(2024, 7, 1), "period_end": day, "accounting_basis": "standalone",
                "revision_identity": "original", "source_ref": "https://nse.invalid/report#context=q2;unit=inr",
            },
            "normalized_financial_records": {
                "id": "a" * 64, "source_identity_hash": "a" * 64,
                "company_isin": "INE000A01000", "source": "nse",
                "financial_concept": "revenue_from_operations", "original_concept": "Revenue from operations",
                "original_value_raw": "100", "original_numeric_value": Decimal("100"),
                "original_unit": "iso4217:INR", "scale_to_canonical": Decimal("1"),
                "canonical_value": Decimal("100"), "canonical_unit": "INR", "currency": "INR",
                "accounting_basis": "standalone", "period_start": date(2024, 7, 1), "period_end": day,
                "period_type": "quarterly", "source_document_id": "phase1-source-document",
                "source_fact_id": None, "source_job_id": job_id, "source_evidence_hash": "5" * 64,
                "source_available_at": now, "source_publication_date": day, "revision_identity": "original",
                "source_dimensions": {"html_table": "1"}, "validation_state": "normalized",
                "validation_issues": [], "source_ref": "https://nse.invalid/report#context=q2;unit=inr",
                "normalization_policy_version": "financial_normalization_v2",
            },
            "financial_reconciliations": {
                "id": "b" * 64, "company_isin": "INE000A01000",
                "provider_record_id": "a" * 64, "filing_record_id": "a" * 64,
                "comparison_status": "numeric_match_semantics_unresolved",
                "provider_value": Decimal("100"), "filing_value": Decimal("100"),
                "difference": Decimal("0"), "currency": "INR",
                "policy_version": "financial_normalization_v2", "evidence_json": {"fixture": True},
                "compared_at": now,
            },
            "market_candles_raw": {
                "company_isin": "INE000A01000", "instrument_key": instrument_key, "timeframe": "1D",
                "candle_timestamp": now, "candle_date": day, "open": Decimal("10"),
                "high": Decimal("11"), "low": Decimal("9"), "close": Decimal("10"),
                "volume": Decimal("100"), "source": "test", "payload_hash": "c" * 64,
                "raw_response_hash": "d" * 64, "instrument_master_snapshot_hash": "b" * 64,
                "fetched_at": now,
            },
            "corporate_actions": {
                "id": 1, "company_isin": "INE000A01000", "source": "test", "event_fingerprint": "e" * 64,
                "raw_event_type": "Bonus", "event_type": "bonus", "verification_state": "verified",
                "raw_event": {"name": "Bonus"}, "evidence_object_hash": "f" * 64,
                "independent_evidence_object_hash": "g" * 64, "fetched_at": now,
            },
            "corporate_action_reviews": {
                "id": "review-fixture", "corporate_action_id": 1, "company_isin": "INE000A01000",
                "event_fingerprint": "e" * 64, "decision": "verify", "actor_id": "local-user",
                "reason": "Fixture source event reviewed.", "source_kind": "issuer",
                "source_title": "Official notice", "source_reference": "https://issuer.invalid/notice.pdf",
                "published_date": day, "evidence_object_hash": "g" * 64,
                "evidence_content_type": "application/pdf", "evidence_size_bytes": 10,
                "normalized_share_multiplier": Decimal("2"), "ratio_convention": "1:1",
                "request_sha256": "h" * 64, "created_at": now,
            },
            "market_candles_adjusted": {
                "company_isin": "INE000A01000", "instrument_key": instrument_key, "timeframe": "1D",
                "candle_timestamp": now, "candle_date": day, "open": Decimal("10"),
                "high": Decimal("11"), "low": Decimal("9"), "close": Decimal("10"),
                "volume": Decimal("100"), "source": "test", "policy_version": "test_v1",
                "policy_hash": "1" * 64, "raw_series_input_hash": "2" * 64,
                "series_hash": "3" * 64, "series_object_hash": "4" * 64,
                "verification_state": "verified", "corporate_actions_applied": [],
            },
            "company_dataset_readiness": {
                "company_isin": "INE000A01000", "dataset_family": "market_candles_raw", "state": "ready",
                "missing_periods": [], "requirement_policy_version": "test_v1",
                "observed_coverage": {}, "calculated_at": now,
            },
            "nse_report_imports": {
                "archive_sha256": "8" * 64, "report_date": day, "filename": "PR251024.zip",
                "object_path": "objects/88/" + "8" * 64, "status": "completed",
                "family_counts": {"market_cap": {"security_rows": 1}},
                "member_inventory": [], "import_issues": [], "imported_at": now,
            },
            "nse_report_rows": {
                "archive_sha256": "8" * 64, "report_date": day, "family": "market_cap",
                "row_sha256": "9" * 64, "company_isin": "INE000A01000", "symbol": "TEST",
                "series": "EQ", "mapping_status": "mapped", "market_cap_inr": Decimal("60000000000"),
                "market_cap_last_trade_date": day,
                "row_payload": {"Category": "Listed"},
            },
        }
        tables = Base.metadata.tables
        with test_engine.begin() as connection:
            for name in (
                    "companies", "source_rate_locks", "exchange_trading_calendars", "daily_collection_runs",
                    "technical_pattern_results", "daily_run_technical_detections", "instruments",
                    "collection_jobs", "fetch_events", "source_documents",
                "financial_facts", "normalized_financial_records", "financial_reconciliations",
                "market_candles_raw", "corporate_actions", "corporate_action_reviews", "market_candles_adjusted",
                    "company_dataset_readiness", "nse_report_imports", "nse_report_rows",
            ):
                connection.execute(tables[name].insert(), records[name])
            connection.execute(tables["fundamental_evaluations"].insert(), records["fundamental_evaluations"])
            assert connection.scalar(select(func.count()).select_from(tables["fundamental_evaluations"])) == 1
            connection.execute(tables["management_guidance_claims"].insert(), records["management_guidance_claims"])
            connection.execute(tables["management_guidance_resolutions"].insert(), records["management_guidance_resolutions"])
            assert connection.scalar(select(func.count()).select_from(tables["management_guidance_resolutions"])) == 1
            connection.execute(tables["outcome_observations"].insert(), records["outcome_observations"])
            assert connection.scalar(select(func.count()).select_from(tables["outcome_observations"])) == 1
            connection.execute(tables["outcome_research_runs"].insert(), records["outcome_research_runs"])
            assert connection.scalar(select(func.count()).select_from(tables["outcome_research_runs"])) == 1
            connection.execute(tables["worker_heartbeats"].insert(), records["worker_heartbeats"])
            assert connection.scalar(select(func.count()).select_from(tables["worker_heartbeats"])) == 1
            for name in TABLES:
                assert connection.scalar(select(func.count()).select_from(tables[name])) == 1
            assert connection.scalar(select(tables["collection_jobs"].c.status).where(
                tables["collection_jobs"].c.id == job_id,
            )) == "running"
            assert connection.execute(update(tables["collection_jobs"]).where(
                tables["collection_jobs"].c.id == job_id,
            ).values(status="completed")).rowcount == 1
            assert connection.scalar(select(tables["collection_jobs"].c.status).where(
                tables["collection_jobs"].c.id == job_id,
            )) == "completed"
            with pytest.raises(IntegrityError), connection.begin_nested():
                connection.execute(tables["collection_jobs"].insert(), {
                    **records["collection_jobs"], "id": str(uuid4()),
                })
            with pytest.raises(IntegrityError), connection.begin_nested():
                connection.execute(tables["instruments"].insert(), {
                    **records["instruments"], "instrument_key": "NSE_EQ|MISSING",
                    "company_isin": "INE999A01000",
                })
            with pytest.raises(IntegrityError), connection.begin_nested():
                connection.execute(tables["source_documents"].insert(), {
                    **records["source_documents"], "id": "duplicate-phase1-document",
                })
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_daily_run_detection_links_are_idempotent():
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"daily_detection_link_test_{uuid4().hex}"
    now = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        with sessions() as session:
            identity = "c" * 64
            session.add_all([
                Company(isin=COMPANY_ISIN, legal_name="Fixture Company"),
                DailyCollectionRun(
                    id="daily-link-run-1", session_date=date(2026, 11, 23), trigger="manual",
                    status="completed", step_checkpoints={}, summary_json={}, requested_at=now, updated_at=now,
                ),
                DailyCollectionRun(
                    id="daily-link-run-2", session_date=date(2026, 11, 24), trigger="manual",
                    status="completed", step_checkpoints={}, summary_json={}, requested_at=now, updated_at=now,
                ),
                TechnicalPatternResult(
                    identity_sha256=identity, company_isin=COMPANY_ISIN, pattern="VCP",
                    variant="horizontal_resistance", timeframe="1D", as_of=date(2026, 11, 23),
                    state="DATA_BLOCKED", rulebook_version="1.0-research", rulebook_sha256="d" * 64,
                    input_series_sha256="e" * 64, detected_at=now, evidence={
                        "geometry_evaluated": False,
                    }, production_qualification_enabled=False,
                ),
            ])
            session.commit()
            result = [{"identity_sha256": identity}]
            link_daily_run_detections(session, "daily-link-run-1", result, now)
            link_daily_run_detections(session, "daily-link-run-1", result, now)
            session.commit()
            assert session.query(DailyRunTechnicalDetection).count() == 1
            link_daily_run_detections(session, "daily-link-run-2", result, now)
            session.commit()
            assert session.query(DailyRunTechnicalDetection).count() == 2
            assert session.query(TechnicalPatternResult).count() == 1
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_filing_job_claim_and_fixture_persistence(tmp_path):
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"], pool_size=5)
    schema = f"phase1_job_test_{uuid4().hex}"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        body = (Path(__file__).parent / "fixtures" / "nse_ril_ixbrl_sample.html").read_bytes()
        entered, release, calls = Event(), Event(), []

        def handler(request):
            calls.append(request.url)
            entered.set()
            assert release.wait(5)
            return httpx.Response(200, headers={"Content-Type": "text/html"}, content=body)

        adapter = NSEFilingAdapter(client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)))
        candidate = adapter.discover(NSEListingEntry(
            company_isin="INE002A01018",
            company_name="RELIANCE INDUSTRIES LIMITED",
            source_url="https://nsearchives.nseindia.com/corporate/ixbrl/INTEGRATED_FILING_INDAS_TEST_iXBRL_WEB.html",
            reporting_period_label="Q1 FY27",
            period_start=date(2026, 4, 1),
            period_end=date(2026, 6, 30),
            filing_date=date(2026, 7, 17),
            audited_status="unaudited",
            accounting_basis="standalone",
            revision_identity="original",
        ))
        store = LocalObjectStore(tmp_path / "objects")

        def run():
            with sessions() as session:
                return collect_nse_filing(session, store, candidate, adapter)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(run)
            if not entered.wait(5):
                pytest.fail(f"PostgreSQL filing worker ended before its request: {first.result(timeout=1)!r}")
            second = pool.submit(run)
            assert second.result(timeout=5).status == "running"
            release.set()
            assert first.result(timeout=10).status == "completed"

        with sessions() as session:
            assert len(calls) == 1
            assert session.scalar(select(func.count()).select_from(CollectionJob)) == 1
            assert session.scalar(select(func.count()).select_from(FetchEvent)) == 1
            assert session.scalar(select(func.count()).select_from(SourceDocument)) == 1
            assert session.scalar(select(func.count()).select_from(FinancialFact)) == 3
    finally:
        release.set() if "release" in locals() else None
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_phase0_claim_reports_insert_owner_once():
    """PostgreSQL ON CONFLICT RETURNING identifies exactly one first-run owner."""
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"phase0_claim_test_{uuid4().hex}"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        window_start, window_end = date(2023, 7, 21), date(2026, 11, 17)

        with sessions() as session:
            _ensure_company(session)
            session.commit()

        start = Barrier(2)

        def claim():
            with sessions() as session:
                start.wait(timeout=5)
                job, is_owner = _get_or_create_job(session, window_start, window_end)
                return job.id, is_owner, job.status, job.attempts

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(claim)
            second = pool.submit(claim)
            results = [first.result(timeout=10), second.result(timeout=10)]

        assert sum(result[1] for result in results) == 1
        assert len({result[0] for result in results}) == 1
        assert all(result[2:] == ("running", 1) for result in results)
        with sessions() as session:
            assert session.scalar(select(func.count()).select_from(CollectionJob)) == 1
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_scheduler_claims_distinct_jobs_with_skip_locked():
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"scheduler_claim_test_{uuid4().hex}"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        day = date(2026, 11, 23)
        with sessions() as session:
            session.add(Company(isin=COMPANY_ISIN, legal_name="RELIANCE INDUSTRIES LIMITED"))
            session.flush()
            for _ in range(2):
                job_id = str(uuid4())
                session.add(CollectionJob(
                    id=job_id,
                    idempotency_key=uuid4().hex + "0" * 32,
                    company_isin=COMPANY_ISIN,
                    source="nse",
                    adapter_family="filing",
                    operation="discover_download_parse_ixbrl",
                    scope={},
                    requested_from_date=day,
                    requested_to_date=day,
                    attempts=0,
                    status="queued",
                    output_refs={},
                ))
            session.commit()

        start = Barrier(2)

        def claim():
            with sessions() as session:
                start.wait(timeout=5)
                job = claim_next_job(session)
                return (job.id, job.status, job.attempts) if job else None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(claim), pool.submit(claim)]
            claimed = [future.result(timeout=10) for future in results]

        assert all(claimed)
        assert len({job[0] for job in claimed}) == 2
        assert all(job[1:] == ("running", 1) for job in claimed)
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_scheduler_skips_locked_lease_then_recovers_it():
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"scheduler_lease_test_{uuid4().hex}"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        now = datetime.now(timezone.utc)
        day = date(2026, 11, 23)
        with sessions() as session:
            session.add(Company(isin=COMPANY_ISIN, legal_name="RELIANCE INDUSTRIES LIMITED"))
            session.flush()
            session.add(CollectionJob(
                id="expired-lease",
                idempotency_key="e" * 64,
                company_isin=COMPANY_ISIN,
                source="nse",
                adapter_family="filing",
                operation="discover_download_parse_ixbrl",
                scope={},
                requested_from_date=day,
                requested_to_date=day,
                attempts=1,
                status="running",
                lease_owner_id="old-worker",
                lease_expires_at=now - timedelta(seconds=1),
                output_refs={},
            ))
            session.commit()

        locker = sessions()
        locker.scalar(select(CollectionJob).where(CollectionJob.id == "expired-lease").with_for_update())
        with sessions() as session:
            assert _recover_expired_running_jobs(session) == 0
        locker.commit()
        locker.close()

        with sessions() as session:
            assert _recover_expired_running_jobs(session) == 1
            recovered = session.get(CollectionJob, "expired-lease")
            assert recovered.status == "queued"
            assert recovered.lease_owner_id is None
            assert recovered.lease_expires_at is None
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_readiness_projection_is_deterministic_and_family_specific():
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"readiness_test_{uuid4().hex}"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        now = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)
        with sessions() as session:
            session.add(Company(isin="INE888A01018", legal_name="PostgreSQL readiness fixture"))
            session.commit()
            first = calculate_company_readiness(
                session, company_isin="INE888A01018", timeframe="1W", lookback_bars=30,
                max_age_days=5, expected_periods={"financial_income_quarterly_standalone": ["Q1 FY27"]},
                now=now,
            )
            session.commit()
            second = calculate_company_readiness(
                session, company_isin="INE888A01018", timeframe="1W", lookback_bars=30,
                max_age_days=5, expected_periods={"financial_income_quarterly_standalone": ["Q1 FY27"]},
                now=now,
            )
            session.commit()
            rows = session.scalars(select(CompanyDatasetReadiness)).all()
            by_family = {row.dataset_family: row for row in rows}
            assert len(rows) == len(first["datasets"]) == len(second["datasets"])
            assert first["requirement_policy_sha256"] == second["requirement_policy_sha256"]
            assert by_family["market_candles_adjusted"].state == "not_started"
            assert by_family["financial_income_quarterly_standalone"].missing_periods == [
                {"period": "Q1 FY27", "status": "missing", "reason": "expected_period_not_observed"},
            ]
            assert first["company_projection"]["technical_screening_eligible"] is False
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_universe_cap_gate_and_candle_batch_resume(tmp_path):
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"universe_batch_test_{uuid4().hex}"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        now = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)
        settings = Settings(data_objects_dir=tmp_path)
        with sessions() as session:
            isin = "INE777A01018"
            session.add(Company(isin=isin, legal_name="PostgreSQL universe fixture"))
            session.flush()
            session.add(Instrument(
                instrument_key=f"NSE_EQ|{isin}", company_isin=isin, exchange="NSE",
                segment="NSE_EQ", instrument_type="EQ", trading_symbol="PGTEST",
                name="PostgreSQL universe fixture", active_in_latest_master=True,
                symbol_history=[], instrument_master_object_hash="a" * 64, source="upstox",
            ))
            profile = CollectionJob(
                id="universe-profile-job", idempotency_key="9" * 64, company_isin=isin,
                source="upstox", adapter_family="market_data", operation="collect_company_profile",
                scope={"company_isin": isin}, requested_from_date=date(2026, 11, 24),
                requested_to_date=date(2026, 11, 24), attempts=1, status="completed",
                output_refs={"company_profile_raw": "f" * 64},
                result_json={"company_market_cap_inr": None,
                             "company_market_cap_status": "unavailable_from_profile_endpoint",
                             "response_validation_status": "passed"},
                created_at=now, updated_at=now,
            )
            session.add(profile)
            session.commit()
            rejected = enqueue_universe_candle_batch(
                session, company_isins=[isin], exchange="NSE", from_date=date(2026, 11, 23),
                to_date=date(2026, 11, 23), max_batch_size=20, settings=settings, now=now,
            )
            assert rejected["queued_job_count"] == 0
            assert session.scalar(select(func.count()).select_from(CollectionJob).where(
                CollectionJob.operation == "collect_daily_candles",
            )) == 0

            profile.result_json = {
                "company_market_cap_inr": "60000000000", "company_market_cap_status": "available",
                "response_validation_status": "passed",
            }
            session.commit()
            first = enqueue_universe_candle_batch(
                session, company_isins=[isin], exchange="NSE", from_date=date(2026, 11, 23),
                to_date=date(2026, 11, 23), max_batch_size=20, settings=settings, now=now,
            )
            second = enqueue_universe_candle_batch(
                session, company_isins=[isin], exchange="NSE", from_date=date(2026, 11, 23),
                to_date=date(2026, 11, 23), max_batch_size=20, settings=settings, now=now,
            )
            assert first["items"][0]["job_id"] == second["items"][0]["job_id"]
            assert session.scalar(select(func.count()).select_from(CollectionJob).where(
                CollectionJob.operation == "collect_daily_candles",
            )) == 1
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_universe_seed_persists_company_and_source_snapshot_once(tmp_path):
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"universe_seed_test_{uuid4().hex}"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        store = LocalObjectStore(tmp_path / "objects")
        now = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)
        entries = [
            {"company_isin": "INE990A01018", "legal_name": "PostgreSQL seed fixture"},
            {"company_isin": "INE991A01017", "legal_name": "Second seed fixture"},
        ]
        with sessions() as session:
            first = seed_universe_companies(
                session, companies=entries, source="nse",
                source_url="https://www.nseindia.com/companies-listing",
                exchanges=["NSE", "BSE"], max_batch_size=20, store=store, now=now,
            )
            second = seed_universe_companies(
                session, companies=entries, source="nse",
                source_url="https://www.nseindia.com/companies-listing",
                exchanges=["NSE", "BSE"], max_batch_size=20, store=store, now=now,
            )
            assert first["seed_snapshot_sha256"] == second["seed_snapshot_sha256"]
            assert {item["job_id"] for item in first["jobs"]} == {item["job_id"] for item in second["jobs"]}
            assert session.scalar(select(func.count()).select_from(Company)) == 2
            assert session.scalar(select(func.count()).select_from(CollectionJob).where(
                CollectionJob.operation == "refresh_instrument_mappings",
            )) == 2
            for item in first["jobs"]:
                job = session.get(CollectionJob, item["job_id"])
                assert {entry["sha256"] for entry in job.output_refs["universe_seed_snapshots"]} == {
                    first["seed_snapshot_sha256"],
                }
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_exchange_calendar_revision_is_idempotent_and_persistent():
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"exchange_calendar_test_{uuid4().hex}"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        with sessions() as session:
            row, created = import_trading_calendar(
                session, exchange="NSE", segment="NSE_EQ", calendar_year=2026,
                coverage_start=date(2026, 1, 1), coverage_end=date(2026, 12, 31),
                session_dates=[date(2026, 11, 23)], source_ref="fixture:postgres-calendar",
            )
            session.commit()
            assert created is True
            assert session.get(ExchangeTradingCalendar, row.id).schedule_sha256 == row.schedule_sha256
            repeat, repeat_created = import_trading_calendar(
                session, exchange="NSE", segment="NSE_EQ", calendar_year=2026,
                coverage_start=date(2026, 1, 1), coverage_end=date(2026, 12, 31),
                session_dates=[date(2026, 11, 23)], source_ref="fixture:postgres-calendar",
            )
            assert (repeat.id, repeat_created) == (row.id, False)
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_daily_pipeline_checkpoints_resume_in_isolated_schema(tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.daily_pipeline.fetch_session_report", lambda *args: {"status": "unavailable"})
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"daily_pipeline_test_{uuid4().hex}"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        now = datetime(2026, 11, 24, 14, tzinfo=timezone.utc)
        settings = Settings(
            data_objects_dir=tmp_path / "objects",
            nse_report_imports_dir=tmp_path / "missing-imports",
        )
        store = LocalObjectStore(settings.data_objects_dir)
        with sessions() as session:
            seed_nse_2026_calendar(session)
            queued = queue_due_daily_run(session, settings=settings, now=now)
            first = process_next_daily_run(
                session, settings=settings, store=store, now=now, session_factory=sessions,
            )
            assert queued["session_date"] == "2026-11-23"
            assert first["status"] == "waiting_for_source"
            assert first["step_checkpoints"]["nse_manual_folder_ingestion"]["missing_report_attempts"] == 1
        with sessions() as session:
            second = process_next_daily_run(
                session, settings=settings, store=store, now=now + timedelta(minutes=16),
                session_factory=sessions,
            )
            assert second["status"] == "waiting_for_source"
            assert second["step_checkpoints"]["nse_manual_folder_ingestion"]["missing_report_attempts"] == 2
            row = session.get(DailyCollectionRun, queued["run_id"])
            assert row.status == "waiting_for_source" and row.lease_owner_id is None
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()


@pytest.mark.skipif(not os.getenv("SIRIUS_TEST_POSTGRES_URL"), reason="SIRIUS_TEST_POSTGRES_URL is not configured")
def test_postgresql_approval_snapshot_is_idempotent_and_audited():
    engine = create_engine(os.environ["SIRIUS_TEST_POSTGRES_URL"])
    schema = f"approval_test_{uuid4().hex}"
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        test_engine = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(test_engine)
        sessions = sessionmaker(test_engine, expire_on_commit=False)
        detection_id = "f" * 64
        with sessions() as session:
            session.add(Company(isin="INE009A01021", legal_name="Approval fixture company"))
            session.add(TechnicalPatternResult(
                identity_sha256=detection_id, company_isin="INE009A01021", pattern="VCP",
                variant="horizontal_resistance", timeframe="1D", as_of=date(2026, 11, 23),
                state="NEAR_PIVOT", rulebook_version="1.0-research", rulebook_sha256="a" * 64,
                input_series_sha256="b" * 64, pivot_known_at=None,
                detected_at=datetime(2026, 11, 23, 14, tzinfo=timezone.utc), evidence={},
                production_qualification_enabled=False,
            ))
            session.commit()
            idempotency_key = str(uuid4())
            snapshot = create_approval_snapshot(
                session, idempotency_key=idempotency_key, as_of=date(2026, 11, 23),
                selected_company_isins=None,
            )
            session.commit()
            repeated = create_approval_snapshot(
                session, idempotency_key=idempotency_key,
                as_of=date(2026, 11, 23), selected_company_isins=None,
            )
            assert repeated["batch_id"] == snapshot["batch_id"]
            result = commit_approval_batch(
                session, batch_id=snapshot["batch_id"], decision="approved", confirmed=True,
                expected_company_count=1, reason=None,
            )
            session.commit()
            assert result["result"]["decisions_saved_count"] == 1
            assert session.query(ApprovalBatch).count() == 1
            assert session.query(ApprovalDecision).count() == 1
            assert session.query(ApprovalDecisionDetection).count() == 1
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()
