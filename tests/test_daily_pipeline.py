import pytest
from datetime import date, datetime, timedelta, timezone

from app.config import Settings
from app.models import (
    CollectionJob, Company, DailyCollectionRun, DailyRunTechnicalDetection, NSEReportImport,
    NSEReportRow, TechnicalPatternResult,
)
from app.services.daily_pipeline import (
    _active_collection_job_refs, _advance_or_wait, _market_cap_report_counts,
    link_daily_run_detections,
    process_next_daily_run, queue_due_daily_run, queue_manual_daily_run,
)
from app.services.exchange_calendar import seed_nse_2026_calendar
from app.storage.object_store import LocalObjectStore


NOW = datetime(2026, 11, 24, 14, 0, tzinfo=timezone.utc)  # 19:30 IST; Nov 24 is a trading holiday.


def test_terminal_replay_preserves_evidence_and_rechecks_prices():
    from app.services.daily_pipeline import _requeue_manual
    old = {"incremental_collection": {"job_ids": ["existing"]}}
    run = DailyCollectionRun(status="completed_with_issues", step_checkpoints=old,
                             summary_json={"count": 3}, finished_at=NOW)
    _requeue_manual(run, NOW + timedelta(minutes=1))
    assert run.status == "queued" and "incremental_collection" not in run.step_checkpoints
    previous, = run.step_checkpoints["previous_attempts"]
    assert previous["checkpoints"] == old and previous["summary"] == {"count": 3}


def _settings(tmp_path):
    return Settings(
        data_objects_dir=tmp_path / "objects",
        nse_report_imports_dir=tmp_path / "imports",
    )


def test_market_cap_report_counts_separate_rows_from_unique_mapped_companies(db):
    archive_hash = "a" * 64
    db.add_all([
        Company(isin="INE123A01011", legal_name="Company A"),
        Company(isin="INE124A01010", legal_name="Company B"),
    ])
    report = NSEReportImport(
        archive_sha256=archive_hash, report_date=date(2026, 11, 23), filename="PR231126.zip",
        object_path="objects/aa/" + archive_hash, status="completed",
        family_counts={"market_cap": {
            "source_rows": 7, "security_rows": 4, "listed_eq_rows": 4,
            "rows_at_or_above_5000_crore": 3, "listed_eq_at_or_above_5000_crore": 3,
        }}, member_inventory=[], import_issues=[],
    )
    db.add(report)
    db.flush()
    rows = [
        ("INE123A01011", "EQ", "mapped", "60000000000"),
        ("INE123A01011", "EQ", "mapped", "40000000000"),
        ("INE124A01010", "EQ", "mapped", "50000000000"),
        (None, "EQ", "unmapped", "90000000000"),
    ]
    db.add_all(NSEReportRow(
        archive_sha256=archive_hash, report_date=report.report_date, family="market_cap",
        row_sha256=str(index).zfill(64), company_isin=isin, symbol=f"S{index}", series=series,
        mapping_status=mapping, market_cap_inr=cap, row_payload={"Category": "Listed"},
    ) for index, (isin, series, mapping, cap) in enumerate(rows))
    db.flush()

    counts = _market_cap_report_counts(db, report)

    assert counts == {
        "all_market_cap_report_rows": 7,
        "market_cap_security_rows": 4,
        "listed_eq_security_rows": 4,
        "rows_at_or_above_5000_crore": 3,
        "threshold_qualified_listed_eq_security_rows": 2,
        "eligible_eq_row_count": 2,
        "mapped_security_rows": 3,
        "unique_mapped_eligible_companies": 1,
    }


def test_daily_run_tracks_existing_active_collection_jobs(db):
    isin = "INE123A01011"
    db.add(Company(isin=isin, legal_name="Fixture Company"))
    db.add(CollectionJob(
        id="active-job", idempotency_key="b" * 64, company_isin=isin, source="upstox",
        adapter_family="market_data", operation="collect_daily_candles", scope={"exchange": "NSE"},
        requested_from_date=date(2026, 11, 23), requested_to_date=date(2026, 11, 23),
        attempts=1, status="running", output_refs={},
    ))
    db.flush()

    refs = _active_collection_job_refs(db, [isin])

    assert refs == [{
        "company_isin": isin, "job_id": "active-job", "status": "running",
        "operation": "collect_daily_candles", "reused_existing": True,
    }]


def test_daily_scheduler_waits_for_1900_and_skips_calendar_holiday(db, tmp_path):
    seed_nse_2026_calendar(db)
    settings = _settings(tmp_path)

    early = queue_due_daily_run(db, settings=settings, now=NOW.replace(hour=12))
    assert early == {"status": "not_due", "run_id": None}
    due = queue_due_daily_run(db, settings=settings, now=NOW)
    repeated = queue_due_daily_run(db, settings=settings, now=NOW)
    manual = queue_manual_daily_run(db, settings=settings, now=NOW)

    assert due["status"] == "queued" and due["session_date"] == "2026-11-23"
    assert repeated == {"status": "active_run_exists", "run_id": due["run_id"]}
    assert manual["run_id"] == due["run_id"]
    assert db.query(DailyCollectionRun).count() == 1
    assert db.query(DailyCollectionRun).one().session_date == date(2026, 11, 23)


def test_daily_scheduler_catches_up_holes_before_the_latest_recorded_session(db, tmp_path):
    seed_nse_2026_calendar(db)
    db.add_all([
        DailyCollectionRun(
            id="first-run", session_date=date(2026, 11, 19), trigger="scheduled", status="completed",
            step_checkpoints={}, summary_json={}, requested_at=NOW, updated_at=NOW,
        ),
        DailyCollectionRun(
            id="latest-run", session_date=date(2026, 11, 23), trigger="manual", status="completed",
            step_checkpoints={}, summary_json={}, requested_at=NOW, updated_at=NOW,
        ),
    ])
    db.commit()

    catchup = queue_due_daily_run(db, settings=_settings(tmp_path), now=NOW)

    assert catchup["status"] == "queued"
    assert catchup["session_date"] == "2026-11-20"


def test_missing_local_report_has_three_bounded_checks_and_manual_run_now_requeues(db, tmp_path, monkeypatch):
    seed_nse_2026_calendar(db)
    monkeypatch.setattr("app.services.daily_pipeline.fetch_session_report", lambda *args: {"status": "unavailable"})
    settings = _settings(tmp_path)
    queued = queue_due_daily_run(db, settings=settings, now=NOW)
    store = LocalObjectStore(settings.data_objects_dir)

    first = process_next_daily_run(db, settings=settings, store=store, now=NOW)
    second = process_next_daily_run(db, settings=settings, store=store, now=NOW + timedelta(minutes=16))
    assert db.query(DailyCollectionRun).one().step_checkpoints["nse_manual_folder_ingestion"].get(
        "missing_report_attempts"
    ) == 2
    third = process_next_daily_run(db, settings=settings, store=store, now=NOW + timedelta(minutes=32))

    assert first["status"] == second["status"] == "waiting_for_source"
    assert first["error_code"] == "authorized_nse_report_missing"
    assert [item["step_checkpoints"]["nse_manual_folder_ingestion"].get("missing_report_attempts")
            for item in (first, second, third)] == [1, 2, 3]
    assert third["status"] == "completed_with_issues", [
        (item["status"], item["next_attempt_at"],
         item["step_checkpoints"].get("nse_manual_folder_ingestion"))
        for item in (first, second, third)
    ]
    assert third["step_checkpoints"]["nse_manual_folder_ingestion"]["missing_report_attempts"] == 3
    assert db.query(DailyCollectionRun).one().session_date == date(2026, 11, 23)
    replay = queue_manual_daily_run(db, settings=settings, now=NOW + timedelta(minutes=33))
    assert replay["run_id"] == queued["run_id"]
    assert replay["status"] == "queued"
    assert replay["step_checkpoints"]["nse_manual_folder_ingestion"]["missing_report_attempts"] == 0


def test_imported_late_report_reopens_bounded_catchup_run(db, tmp_path, monkeypatch):
    seed_nse_2026_calendar(db)
    monkeypatch.setattr("app.services.daily_pipeline.fetch_session_report", lambda *args: {"status": "unavailable"})
    settings = _settings(tmp_path)
    queue_due_daily_run(db, settings=settings, now=NOW)
    store = LocalObjectStore(settings.data_objects_dir)
    for minute in (0, 16, 32):
        result = process_next_daily_run(
            db, settings=settings, store=store, now=NOW + timedelta(minutes=minute),
        )
    assert result["status"] == "completed_with_issues", result
    db.add(NSEReportImport(
        archive_sha256="a" * 64, report_date=date(2026, 11, 23), filename="PR231126.zip",
        object_path="objects/aa/" + "a" * 64, status="completed",
        family_counts={"market_cap": {"security_rows": 1}}, member_inventory=[], import_issues=[],
    ))
    db.commit()

    resumed = queue_due_daily_run(db, settings=settings, now=NOW + timedelta(minutes=40))

    assert resumed["status"] == "queued"
    assert resumed["session_date"] == "2026-11-23"
    assert resumed["trigger"] == "catch_up"


def test_daily_screening_uses_autonomous_stored_candle_pipeline(db, tmp_path, monkeypatch):
    isin = "INE123A01011"
    db.add(Company(isin=isin, legal_name="Fixture Company"))
    run = DailyCollectionRun(
        id="screening-run", session_date=date(2026, 11, 23), trigger="manual", status="running",
        lease_owner_id="screening-owner", step_checkpoints={}, summary_json={}, requested_at=NOW,
        updated_at=NOW,
    )
    db.add(run)
    db.commit()

    screening = {
        "eligible_companies": 1, "companies_processed": 1,
        "unique_technical_candidates": 0, "unique_candidates_evaluated": 0,
        "unique_candidates_review_blocked": 0, "watchlist_status": "unavailable_stale_market_data",
    }
    monkeypatch.setattr(
        "app.services.vcp_screening.run_autonomous_research_screen",
        lambda session, batch_size: screening,
    )
    result = _advance_or_wait(db, run, "screening-owner", {}, {}, [], [isin], _settings(tmp_path), NOW)

    assert result["status"] == "completed_with_issues"
    checkpoint = result["step_checkpoints"]["autonomous_research_screening"]
    assert checkpoint["status"] == "completed_with_issues"
    assert checkpoint["summary"] == screening
    assert "no additional adjustment" in checkpoint["input_basis"]
    assert db.query(TechnicalPatternResult).count() == 0


def test_daily_run_detection_links_remain_idempotent(db):
    run = DailyCollectionRun(
        id="screening-run", session_date=date(2026, 11, 23), trigger="manual", status="running",
        lease_owner_id="screening-owner", step_checkpoints={}, summary_json={}, requested_at=NOW,
        updated_at=NOW,
    )
    second_run = DailyCollectionRun(
        id="screening-run-retry", session_date=date(2026, 11, 24), trigger="manual", status="completed",
        step_checkpoints={}, summary_json={}, requested_at=NOW, updated_at=NOW,
    )
    db.add_all([run, second_run])
    db.flush()
    detections = [{"identity_sha256": f"{index:064x}"} for index in range(1, 4)]
    link_daily_run_detections(db, run.id, detections, NOW)
    link_daily_run_detections(db, second_run.id, detections, NOW)
    db.commit()
    links = db.query(DailyRunTechnicalDetection).all()
    assert len(links) == 6
    assert {link.daily_run_id for link in links} == {run.id, second_run.id}


@pytest.mark.parametrize("fallback", [False, True])
def test_run_waits_for_discovery_children_then_records_incomplete_research(db, tmp_path, monkeypatch, fallback):
    isin = "INE123A01011"
    db.add(Company(isin=isin, legal_name="Fixture"))
    run = DailyCollectionRun(id="run", session_date=date(2026,11,23), trigger="manual", status="running",
                             step_checkpoints={}, summary_json={}, lease_owner_id="owner", requested_at=NOW, updated_at=NOW)
    db.add(run)
    for identity, operation, status, result in (
        ("root", "extract_discovered_filing" if fallback else "discover_official_filing_index",
         "failed" if fallback else "completed", {"retryable":False,"authorized_source_fallback_jobs":[{"job_id":"child"}]} if fallback else {"document_jobs":["child"]}),
        ("child", "extract_discovered_filing", "queued", {}),
    ):
        db.add(CollectionJob(id=identity, idempotency_key=identity, company_isin=isin, source="bse",
                             adapter_family="filing", operation=operation, status=status, scope={}, output_refs={},
                             result_json=result, requested_from_date=run.session_date, requested_to_date=run.session_date))
    db.commit()
    screening = {"watchlist_status": "incomplete_research", "candidate_collection_jobs": {isin:[{"job_id":"root"}]}}
    monkeypatch.setattr("app.services.vcp_screening.run_autonomous_research_screen", lambda *args, **kwargs: screening)
    first = _advance_or_wait(db, run, "owner", {}, {}, [], [isin], _settings(tmp_path), NOW)
    assert first["status"] == "waiting_for_jobs"
    assert set(first["step_checkpoints"]["candidate_evidence"]["job_ids"]) == {"root","child"}
    db.get(CollectionJob,"child").status = "completed"
    run.status, run.lease_owner_id = "running", "owner"
    db.commit()
    final = _advance_or_wait(db, run, "owner", run.step_checkpoints, {}, [], [isin], _settings(tmp_path), NOW)
    assert final["status"] == "completed_with_issues"
