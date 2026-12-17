import json
from datetime import date, datetime, timezone
import sys
import traceback
from pathlib import Path
from decimal import Decimal
import asyncio

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.adapters.upstox import ProviderPayload, UpstoxMarketDataAdapter
from app.api import routes as api_routes
from app.config import Settings
from app.db import Base
from app.models import (
    CollectionJob, Company, CompanyDatasetReadiness, CorporateAction,
    Instrument, MarketCandleAdjusted, MarketCandleRaw, FetchEvent,
)
from app.services.readiness import _action_readiness, derive_missing_periods, derive_readiness_rows
from app.services.stage0 import run_stage0
from app.services.corporate_actions import normalize_action
import app.services.stage0 as stage0_service
import app.services.corporate_actions as corporate_actions_service
import app.services.readiness as readiness_service
from app.storage.object_store import LocalObjectStore, ObjectRef


def _capture_pipeline_tracebacks(monkeypatch):
    diagnostics = []
    original = stage0_service._failed_validation

    def capture(reason):
        error_type, error, error_traceback = sys.exc_info()
        if error is not None:
            diagnostics.append("".join(traceback.format_exception(error_type, error, error_traceback)))
        return original(reason)

    monkeypatch.setattr(stage0_service, "_failed_validation", capture)
    return diagnostics


def _allow_fixture_reviewed_actions(monkeypatch):
    def fixture_state(event):
        get = event.get if isinstance(event, dict) else lambda key, default=None: getattr(event, key, default)
        return "not_applicable" if get("event_type") == "cash_dividend" else get("verification_state")

    monkeypatch.setattr(stage0_service, "effective_action_verification_state", fixture_state)
    monkeypatch.setattr(corporate_actions_service, "effective_action_verification_state", fixture_state)
    monkeypatch.setattr(readiness_service, "effective_action_verification_state", fixture_state)


def test_phase0_keeps_core_tables_with_approved_later_phase_additions():
    phase0_tables = {
        "companies", "instruments", "collection_jobs", "fetch_events",
        "market_candles_raw", "corporate_actions", "corporate_action_reviews", "market_candles_adjusted",
        "company_dataset_readiness",
    }
    phase1_tables = {"source_documents", "financial_facts", "nse_listing_registers"}
    phase2_infrastructure_tables = {
        "source_rate_locks", "nse_report_imports", "nse_report_rows",
        "normalized_financial_records", "financial_reconciliations", "exchange_trading_calendars",
        "daily_collection_runs",
    }
    phase5_screening_tables = {"technical_pattern_results", "daily_run_technical_detections"}
    phase6_approval_tables = {
        "approval_batches", "approval_decisions", "approval_decision_detections",
    }
    phase7_fundamental_tables = {"fundamental_evaluations", "research_watchlists"}
    phase8_guidance_tables = {"management_guidance_claims", "management_guidance_resolutions"}
    phase9_outcome_tables = {"outcome_observations", "outcome_research_runs"}
    phase4_worker_tables = {"worker_heartbeats"}
    assert phase0_tables <= set(Base.metadata.tables)
    assert set(Base.metadata.tables) - phase0_tables == (
        phase1_tables | phase2_infrastructure_tables | phase5_screening_tables
        | phase6_approval_tables | phase7_fundamental_tables | phase8_guidance_tables
        | phase9_outcome_tables
        | phase4_worker_tables
    )


def test_missing_weekdays_are_derived_and_calendar_unverified():
    missing = derive_missing_periods(date(2024, 10, 25), date(2024, 10, 29), {date(2024, 10, 25)})
    assert [row["date"] for row in missing] == ["2024-10-28", "2024-10-29"]
    assert all(row["status"] == "calendar_unverified" for row in missing)


def test_readiness_upserts_three_families(db):
    db.add(Company(isin="INE002A01018", legal_name="Reliance Industries Limited"))
    db.commit()
    rows = derive_readiness_rows(
        db, company_isin="INE002A01018",
        from_date=date(2024, 10, 25), to_date=date(2024, 10, 29),
        candle_dates={date(2024, 10, 25), date(2024, 10, 28)},
        raw_state="partial", actions_state="ready", adjusted_state="partial", action_count=1,
    )
    db.commit()
    derive_readiness_rows(
        db, company_isin="INE002A01018",
        from_date=date(2024, 10, 25), to_date=date(2024, 10, 29),
        candle_dates={date(2024, 10, 25), date(2024, 10, 28)},
        raw_state="partial", actions_state="ready", adjusted_state="partial", action_count=1,
    )
    db.commit()
    assert {row["dataset_family"] for row in rows} == {
        "market_candles_raw", "corporate_actions", "market_candles_adjusted",
    }
    assert db.query(CompanyDatasetReadiness).count() == 3


def test_action_readiness_blocks_legacy_upstox_verified_event_without_rewriting_it(db):
    isin = "INE002A01018"
    db.add(Company(isin=isin, legal_name="Reliance Industries Limited"))
    db.add(CollectionJob(
        id="legacy-action-job", idempotency_key="a" * 64, company_isin=isin,
        source="upstox", adapter_family="market_data", operation="collect_corporate_actions",
        scope={}, requested_from_date=date(2024, 1, 1), requested_to_date=date(2024, 12, 31),
        attempts=1, status="completed", output_refs={},
    ))
    action = CorporateAction(
        company_isin=isin, source="upstox", event_fingerprint="b" * 64,
        raw_event_type="Bonus", event_type="bonus", ex_date=date(2024, 10, 28),
        verification_state="verified", raw_event={"name": "Bonus"}, evidence_object_hash="c" * 64,
    )
    db.add(action)
    db.flush()
    result = _action_readiness(
        db, isin, {}, "d" * 64, datetime(2026, 11, 26, tzinfo=timezone.utc),
    )
    assert result["state"] == "needs_review"
    assert result["observed_coverage"]["unresolved_material_event_count"] == 1
    assert action.verification_state == "verified"


class FixtureAdapter:
    requires_token = False
    is_live = False

    def __init__(self, store):
        self.store = store
        self.calls = 0

    def _payload(self, body, endpoint):
        ref = self.store.put_bytes(body)
        return ProviderPayload(body, ref, endpoint, ref.sha256)

    async def fetch_instrument_master(self, db, job_id):
        self.calls += 1
        body = json.dumps([{
            "isin": "INE002A01018", "exchange": "NSE", "segment": "NSE_EQ",
            "instrument_type": "EQ", "instrument_key": "NSE_EQ|INE002A01018",
            "trading_symbol": "RELIANCE", "name": "RELIANCE INDUSTRIES LTD",
        }]).encode()
        return self._payload(body, "fixture://instrument-master")

    async def fetch_daily_candles(self, db, job_id, request):
        self.calls += 1
        body = json.dumps({"status": "success", "data": {"candles": [
            ["2024-10-25T00:00:00+05:30", 200, 202, 198, 200, 500, 0],
            ["2024-10-28T00:00:00+05:30", 100, 102, 99, 100, 1000, 0],
        ]}}).encode()
        return self._payload(body, "fixture://daily-candles")

    async def fetch_corporate_actions(self, db, job_id, isin):
        self.calls += 1
        body = json.dumps({"status": "success", "data": [{
            "name": "Bonus", "expiry_date": "28 Oct 2024", "ratio": "1:1",
            "event_details": [
                {"name": "Ex date", "value": "28 Oct 2024"},
                {"name": "Record date", "value": "28 Oct 2024"},
            ],
        }]}).encode()
        payload = self._payload(body, "fixture://corporate-actions")
        db.add(FetchEvent(
            job_id=job_id, source="fixture", adapter_family="market_data", operation="corporate_actions",
            endpoint="fixture://corporate-actions", attempt_no=1, outcome="success",
            response_sha256=payload.response_sha256, response_object_hash=payload.object_ref.sha256,
            egress_profile_id="fixture", classification_evidence={},
        ))
        db.commit()
        return payload

    parse_instrument_master = staticmethod(UpstoxMarketDataAdapter.parse_instrument_master)
    resolve_equity_listing = staticmethod(UpstoxMarketDataAdapter.resolve_equity_listing)
    parse_candles = staticmethod(UpstoxMarketDataAdapter.parse_candles)


async def test_fixture_pipeline_is_idempotent_and_never_claims_live(db, tmp_path, monkeypatch):
    diagnostics = _capture_pipeline_tracebacks(monkeypatch)
    db.add(Company(isin="INE002A01018", legal_name="Reliance Industries Limited"))
    db.commit()
    store = LocalObjectStore(tmp_path / "objects")
    adapter = FixtureAdapter(store)
    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        data_objects_dir=tmp_path / "objects",
        data_reports_dir=tmp_path / "reports",
    )
    now = datetime.fromisoformat("2024-10-30T12:00:00+05:30")
    first = await run_stage0(db, settings=settings, now=now, adapter=adapter, store=store)
    second = await run_stage0(db, settings=settings, now=now, adapter=adapter, store=store)
    assert first["status"] == "completed_with_issues", "\n".join(diagnostics) or first
    assert first["live_upstox_run"] is False
    assert first["requested_window"] == {"from_date": "2023-07-21", "requested_to_date": "2024-10-29"}
    assert first["latest_returned_candle_date"] == "2024-10-28"
    assert first["validation"]["status"] != "passed"
    assert first == second
    assert adapter.calls == 3
    assert db.query(CollectionJob).count() == 1
    assert db.query(MarketCandleRaw).count() == 2
    assert db.query(MarketCandleAdjusted).count() == 0
    assert db.query(CorporateAction).count() == 1
    assert db.query(CorporateAction).one().verification_state == "needs_review"
    assert db.query(CompanyDatasetReadiness).count() == 3
    assert "secret-token" not in json.dumps(first)


def _seed_fixture_reviewed_action(db, store):
    # Isolated fixture state: model an action that a separate evidence review already approved.
    raw = {
        "name": "Bonus", "expiry_date": "28 Oct 2024", "ratio": "1:1",
        "event_details": [
            {"name": "Ex date", "value": "28 Oct 2024"},
            {"name": "Record date", "value": "28 Oct 2024"},
        ],
    }
    event = normalize_action(raw)
    evidence = store.put_bytes(json.dumps({"status": "success", "data": [raw]}).encode())
    independent_evidence = store.put_bytes(b"fixture: independently reviewed issuer notice")
    if db.get(Company, "INE002A01018") is None:
        db.add(Company(isin="INE002A01018", legal_name="Fixture Reviewed Company"))
        db.flush()
    db.add(CorporateAction(
        company_isin="INE002A01018", source="upstox", event_fingerprint=event.event_fingerprint,
        raw_event_type=event.raw_event_type, event_type=event.event_type, ratio_raw=event.ratio_raw,
        normalized_share_multiplier=event.share_multiplier, ratio_convention=event.ratio_convention,
        announcement_date=event.announcement_date, ex_date=event.ex_date, record_date=event.record_date,
        verification_state="verified", raw_event=raw, evidence_object_hash=evidence.sha256,
        independent_evidence_object_hash=independent_evidence.sha256,
    ))
    db.commit()


async def test_missing_expected_bonus_cannot_publish_adjusted_readiness(db, tmp_path, monkeypatch):
    db.add(Company(isin="INE002A01018", legal_name="Reliance Industries Limited"))
    db.commit()
    store = LocalObjectStore(tmp_path / "objects")
    adapter = FixtureAdapter(store)

    async def fetch_no_actions(db, job_id, isin):
        adapter.calls += 1
        payload = adapter._payload(
            json.dumps({"status": "success", "data": []}).encode(),
            "fixture://corporate-actions",
        )
        db.add(FetchEvent(
            job_id=job_id, source="fixture", adapter_family="market_data", operation="corporate_actions",
            endpoint="fixture://corporate-actions", attempt_no=1, outcome="success",
            response_sha256=payload.response_sha256, response_object_hash=payload.object_ref.sha256,
            egress_profile_id="fixture", classification_evidence={},
        ))
        db.commit()
        return payload

    async def fetch_flat_candles(db, job_id, request):
        adapter.calls += 1
        payload = {"status": "success", "data": {"candles": [
            ["2024-10-25T00:00:00+05:30", 200, 202, 198, 200, 500, 0],
            ["2024-10-28T00:00:00+05:30", 200, 202, 198, 200, 500, 0],
        ]}}
        return adapter._payload(json.dumps(payload).encode(), "fixture://daily-candles")

    monkeypatch.setattr(adapter, "fetch_corporate_actions", fetch_no_actions)
    monkeypatch.setattr(adapter, "fetch_daily_candles", fetch_flat_candles)
    settings = Settings(data_objects_dir=tmp_path / "objects", data_reports_dir=tmp_path / "reports")
    run_time = datetime.fromisoformat("2024-10-30T12:00:00+05:30")
    result = await run_stage0(
        db, settings=settings, now=run_time, adapter=adapter, store=store,
    )
    readiness = {row.dataset_family: row for row in db.query(CompanyDatasetReadiness).all()}
    bonus_check = next(item for item in result["validation"]["checks"]
                       if item["name"] == "known_reliance_1_to_1_bonus_from_source_response")
    assert result["status"] == "completed_with_issues"
    assert result["validation"]["status"] != "passed"
    assert bonus_check["status"] == "not_verifiable" and bonus_check["blocking"] is True
    assert readiness["market_candles_adjusted"].state == "needs_review"
    assert readiness["corporate_actions"].state == "needs_review"
    assert all(row.verification_state == "needs_review" for row in db.query(MarketCandleAdjusted).all())

    job = db.query(CollectionJob).one()
    stale = json.loads(json.dumps(job.result_json))
    stale["status"] = "completed"
    stale["validation"]["status"] = "passed"
    next(item for item in stale["validation"]["checks"]
         if item["name"] == "known_reliance_1_to_1_bonus_from_source_response")["blocking"] = False
    for item in stale["readiness"]:
        if item["dataset_family"] == "corporate_actions":
            item["state"] = "ready"
        if item["dataset_family"] == "market_candles_adjusted":
            item["state"] = "partial"
    job.status = "completed"
    job.result_json = stale
    for row in db.query(MarketCandleAdjusted).all():
        row.verification_state = "verified"
    readiness["corporate_actions"].state = "ready"
    readiness["market_candles_adjusted"].state = "partial"
    db.commit()

    cached = await run_stage0(db, settings=settings, now=run_time, adapter=adapter, store=store)
    updated_readiness = {row.dataset_family: row for row in db.query(CompanyDatasetReadiness).all()}
    updated_bonus = next(item for item in cached["validation"]["checks"]
                         if item["name"] == "known_reliance_1_to_1_bonus_from_source_response")
    assert cached["status"] == "completed_with_issues"
    assert cached["validation"]["status"] == "needs_review"
    assert updated_bonus["blocking"] is True
    assert updated_readiness["corporate_actions"].state == "needs_review"
    assert updated_readiness["market_candles_adjusted"].state == "needs_review"
    assert all(row.verification_state == "needs_review" for row in db.query(MarketCandleAdjusted).all())
    assert adapter.calls == 3
    assert db.query(MarketCandleRaw).count() == 2
    assert db.query(MarketCandleAdjusted).count() == 2
    assert db.query(FetchEvent).count() == 1
    assert Path(job.output_refs["validation_report_path"]).is_file()


async def test_phase0_route_sorts_persisted_json_keys_for_idempotent_responses(monkeypatch):
    responses = iter([
        {"z": [{"second": 2, "first": 1}], "job_id": "same", "a": 1},
        {"a": 1, "job_id": "same", "z": [{"first": 1, "second": 2}]},
    ])

    async def fake_run_stage0(db):
        return next(responses)

    monkeypatch.setattr(api_routes, "run_stage0", fake_run_stage0)
    first = await api_routes.start_phase0(db=None)
    rerun = await api_routes.start_phase0(db=None)
    assert json.dumps(first, separators=(",", ":")) == json.dumps(rerun, separators=(",", ":"))


async def test_rollback_readiness_uses_only_committed_raw_candles(db, tmp_path, monkeypatch):
    store = LocalObjectStore(tmp_path / "objects")
    adapter = FixtureAdapter(store)
    settings = Settings(data_objects_dir=tmp_path / "objects", data_reports_dir=tmp_path / "reports")
    persist = stage0_service._persist_raw_candles

    def persist_then_fail(*args, **kwargs):
        persist(*args, **kwargs)
        raise RuntimeError("fixture failure before raw commit")

    monkeypatch.setattr(stage0_service, "_persist_raw_candles", persist_then_fail)
    result = await run_stage0(
        db, settings=settings, now=datetime.fromisoformat("2024-10-30T12:00:00+05:30"),
        adapter=adapter, store=store,
    )
    readiness = {row.dataset_family: row for row in db.query(CompanyDatasetReadiness).all()}
    assert result["status"] == "failed"
    assert db.query(MarketCandleRaw).count() == 0
    assert result["counts"]["raw_candles"] == 0
    assert readiness["market_candles_raw"].state == "failed"
    assert readiness["market_candles_raw"].observed_coverage["validated_candle_dates"] == 0
    assert readiness["market_candles_raw"].observed_coverage["latest_returned_candle_date"] is None


async def test_later_failure_readiness_uses_committed_raw_and_action_rows(db, tmp_path, monkeypatch):
    store = LocalObjectStore(tmp_path / "objects")
    adapter = FixtureAdapter(store)
    settings = Settings(data_objects_dir=tmp_path / "objects", data_reports_dir=tmp_path / "reports")
    _seed_fixture_reviewed_action(db, store)
    _allow_fixture_reviewed_actions(monkeypatch)

    def fail_adjustment(*args, **kwargs):
        raise RuntimeError("fixture failure during adjustment")

    monkeypatch.setattr(stage0_service, "build_adjusted_series", fail_adjustment)
    result = await run_stage0(
        db, settings=settings, now=datetime.fromisoformat("2024-10-30T12:00:00+05:30"),
        adapter=adapter, store=store,
    )
    readiness = {row.dataset_family: row for row in db.query(CompanyDatasetReadiness).all()}
    assert result["status"] == "failed"
    assert db.query(MarketCandleRaw).count() == 2
    assert db.query(CorporateAction).count() == 1
    assert db.query(MarketCandleAdjusted).count() == 0
    assert readiness["market_candles_raw"].state == "partial"
    assert readiness["market_candles_raw"].observed_coverage["validated_candle_dates"] == 2
    assert readiness["corporate_actions"].state == "ready"
    assert readiness["market_candles_adjusted"].state == "failed"
    assert readiness["market_candles_adjusted"].observed_coverage["validated_candle_dates"] == 0


async def test_failed_job_retry_reuses_committed_sqlite_candles(db, tmp_path, monkeypatch):
    diagnostics = _capture_pipeline_tracebacks(monkeypatch)
    store = LocalObjectStore(tmp_path / "objects")
    adapter = FixtureAdapter(store)
    settings = Settings(data_objects_dir=tmp_path / "objects", data_reports_dir=tmp_path / "reports")
    _seed_fixture_reviewed_action(db, store)
    _allow_fixture_reviewed_actions(monkeypatch)
    build = stage0_service.build_adjusted_series
    attempts = 0

    def fail_once(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("fixture failure before adjusted commit")
        return build(*args, **kwargs)

    monkeypatch.setattr(stage0_service, "build_adjusted_series", fail_once)
    now = datetime.fromisoformat("2024-10-30T12:00:00+05:30")
    first = await run_stage0(db, settings=settings, now=now, adapter=adapter, store=store)
    assert first["status"] == "failed"
    assert db.query(MarketCandleRaw).count() == 2
    assert db.query(CorporateAction).count() == 1
    original_raw_hashes = {
        row.candle_date: (row.payload_hash, row.raw_response_hash)
        for row in db.query(MarketCandleRaw).all()
    }

    second = await run_stage0(db, settings=settings, now=now, adapter=adapter, store=store)
    assert second["status"] == "completed", "\n".join(diagnostics) or second
    assert db.query(CollectionJob).one().attempts == 2
    assert db.query(MarketCandleRaw).count() == 2
    assert db.query(CorporateAction).count() == 1
    assert db.query(MarketCandleAdjusted).count() == 2
    assert {
        row.candle_date: (row.payload_hash, row.raw_response_hash)
        for row in db.query(MarketCandleRaw).all()
    } == original_raw_hashes


class BlockingFixtureAdapter(FixtureAdapter):
    def __init__(self, store):
        super().__init__(store)
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def fetch_instrument_master(self, db, job_id):
        self.entered.set()
        await self.release.wait()
        return await super().fetch_instrument_master(db, job_id)


async def test_identical_concurrent_runs_claim_one_job_and_fetch_once(tmp_path, monkeypatch):
    diagnostics = _capture_pipeline_tracebacks(monkeypatch)
    database = tmp_path / "concurrent.sqlite"
    engine = create_engine(f"sqlite+pysqlite:///{database.as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    first_db, second_db = factory(), factory()
    store = LocalObjectStore(tmp_path / "objects")
    adapter = BlockingFixtureAdapter(store)
    settings = Settings(database_url=f"sqlite+pysqlite:///{database.as_posix()}",
                        data_objects_dir=tmp_path / "objects", data_reports_dir=tmp_path / "reports")
    run_time = datetime.fromisoformat("2024-10-30T12:00:00+05:30")
    try:
        first_db.add(Company(isin="INE002A01018", legal_name="Fixture Reviewed Company"))
        first_db.commit()
        _seed_fixture_reviewed_action(first_db, store)
        _allow_fixture_reviewed_actions(monkeypatch)
        first_task = asyncio.create_task(run_stage0(
            first_db, settings=settings, now=run_time, adapter=adapter, store=store,
        ))
        await asyncio.wait_for(adapter.entered.wait(), timeout=5)
        second = await run_stage0(second_db, settings=settings, now=run_time, adapter=adapter, store=store)
        adapter.release.set()
        first = await first_task
        assert second["status"] == "running"
        assert first["status"] == "completed", "\n".join(diagnostics) or first
        assert first["job_id"] == second["job_id"]
        assert adapter.calls == 3
        assert first_db.query(CollectionJob).count() == 1
        assert first_db.query(Company).count() == 1
        assert first_db.query(Instrument).count() == 1
        assert first_db.query(MarketCandleRaw).count() == 2
        assert first_db.query(CorporateAction).count() == 1
        assert first_db.query(MarketCandleAdjusted).count() == 2
        assert first_db.query(CompanyDatasetReadiness).count() == 3
    finally:
        adapter.release.set()
        first_db.close()
        second_db.close()
        engine.dispose()
