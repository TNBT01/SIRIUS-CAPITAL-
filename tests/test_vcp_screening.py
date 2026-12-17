from datetime import date, datetime, timezone
from types import SimpleNamespace

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.models import CollectionJob, Company, Instrument, MarketCandleRaw, TechnicalPatternResult
from app.services.vcp_screening import _research_candle_admitted, _research_series_rows, _screen_pattern, _variant
from app.services.vcp_screening import run_autonomous_research_screen, vcp_screening_snapshot


def test_verified_screen_reports_missing_adjusted_and_action_readiness():
    result = _screen_pattern(
        None, company_isin="INE000A01000", pattern="VCP", mode="verified",
        ready=False, adjusted=None, current_adjusted=False, raw=[], stored=[],
        actions=None, latest_session=None,
    )

    assert result["screening_status"] == "DATA_BLOCKED"
    assert {item["code"] for item in result["blocked_reasons"]} == {
        "adjusted_series_not_ready", "corporate_action_coverage_not_ready", "no_historical_data",
    }


def test_screening_reports_final_shelf_as_a_contraction_without_pooling_variants():
    horizontal = {"pattern": "VCP", "variant": "horizontal_resistance", "evidence": {"geometry": {
        "contractions": [{"depth": .143}], "shelf": {"depth": .036},
    }}}
    lower = {"pattern": "VCP", "variant": "lower_local_pivot", "evidence": {"geometry": {
        "contractions": [{"depth": .214}, {"depth": .087}], "shelf": {"depth": .036},
    }}}

    assert _variant(horizontal)["contraction_depths"] == [.143, .036]
    assert _variant(lower)["contraction_depths"] == [.214, .087, .036]


def test_supplement_requires_matching_attestation_and_chart_replays_original_source(tmp_path):
    isin, key = "INE000A01000", "NSE_EQ|FIXTURE"
    target = date(2026, 11, 27)
    engine = create_engine(f"sqlite:///{tmp_path / 'supplement.sqlite'}")
    Base.metadata.create_all(engine)
    with sessionmaker(engine)() as db:
        db.add(Company(isin=isin, legal_name="Fixture Company"))
        db.add(Instrument(
            instrument_key=key, company_isin=isin, exchange="NSE", segment="NSE_EQ",
            instrument_type="EQ", trading_symbol="FIX", name="Fixture Company",
            active_in_latest_master=True, symbol_history=[], instrument_master_object_hash="a" * 64,
        ))
        db.add_all([MarketCandleRaw(
            company_isin=isin, instrument_key=key, source=source, timeframe="1D",
            candle_date=target, candle_timestamp=datetime(2026, 11, 27, tzinfo=timezone.utc),
            open=100, high=102, low=99, close=101, volume=1000,
            payload_hash=marker * 64, raw_response_hash=marker * 64,
            instrument_master_snapshot_hash="a" * 64,
        ) for source, marker in [("upstox", "a"), ("yahoo", "b"), ("nse_bhavcopy", "c")]])
        db.add(CollectionJob(
            id="fixture", idempotency_key="f" * 64, company_isin=isin, source="yahoo",
            adapter_family="market_data", operation="collect_compatible_session_candles", scope={},
            requested_from_date=target, requested_to_date=target, status="completed",
            result_json={"price_basis": "exact_ohlcv_overlap_with_upstox", "raw_response_hash": "b" * 64,
                         "overlap_payload_hash": "d" * 64},
        ))
        db.commit()
        rows = db.scalars(select(MarketCandleRaw).where(_research_candle_admitted())).all()
        assert {row.source for row in rows} == {"upstox", "yahoo"}
        assert [row.source for row in _research_series_rows(rows)] == ["upstox"]
        manifest = [{"date": target.isoformat(), "source": "yahoo", "payload_hash": "b" * 64}]
        assert [row.source for row in _research_series_rows(rows, manifest)] == ["yahoo"]
    engine.dispose()


def test_autonomous_screen_uses_persisted_result_and_aggregate_latest_date_without_bars():
    as_of = date(2026, 11, 26)
    stored = SimpleNamespace(
        pattern="BULL_FLAG", variant="mild_descending_channel", state="NO_PATTERN",
        identity_sha256="a" * 64, input_series_sha256="b" * 64, as_of=as_of,
        evidence={"autonomous_research": {"policy_version": "autonomous_research_v1"}},
    )
    result = _screen_pattern(
        None, company_isin="INE000A01000", pattern="BULL_FLAG", mode="autonomous_research",
        ready=False, adjusted=None, current_adjusted=False, raw=[], stored=[stored], actions=None,
        latest_session=date(2026, 11, 27), latest_candle_date=as_of,
    )
    assert result["screening_status"] == "NO_VALID_PATTERN"
    assert result["variants"][0]["as_of"] == "2026-11-26"


def test_autonomous_snapshot_does_not_let_newer_legacy_rows_hide_current_results(tmp_path, monkeypatch):
    isin, key = "INE000A01000", "NSE_EQ|FIXTURE"
    engine = create_engine(f"sqlite:///{tmp_path / 'mixed-policy.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(
        "app.services.vcp_screening._eligible_companies",
        lambda db: ({"source_report_date": "2026-11-23"}, [{
            "company_isin": isin, "company_name": "Fixture Company", "symbol": "FIX",
            "market_cap_inr": "60000000000", "market_cap_report_date": "2026-11-23",
        }]),
    )
    monkeypatch.setattr(
        "app.services.vcp_screening.latest_completed_session",
        lambda *args, **kwargs: {"status": "verified", "session_date": "2026-11-27"},
    )
    with sessions() as db:
        db.add(Company(isin=isin, legal_name="Fixture Company"))
        db.add(Instrument(
            instrument_key=key, company_isin=isin, exchange="NSE", segment="NSE_EQ",
            instrument_type="EQ", trading_symbol="FIX", name="Fixture Company",
            active_in_latest_master=True, symbol_history=[], instrument_master_object_hash="a" * 64,
        ))
        db.add(MarketCandleRaw(
            company_isin=isin, instrument_key=key, timeframe="1D",
            candle_timestamp=datetime(2026, 11, 25, tzinfo=timezone.utc), candle_date=date(2026, 11, 25),
            open=100, high=102, low=99, close=101, volume=1000, source="upstox",
            payload_hash="b" * 64, raw_response_hash="c" * 64,
            instrument_master_snapshot_hash="a" * 64,
        ))
        common = dict(
            company_isin=isin, timeframe="1D", rulebook_version="1.0-research",
            rulebook_sha256="d" * 64, input_series_sha256="e" * 64,
            detected_at=datetime(2026, 11, 28, tzinfo=timezone.utc), production_qualification_enabled=False,
        )
        db.add_all([
            TechnicalPatternResult(
                identity_sha256="1" * 64, pattern="VCP", variant="horizontal_resistance",
                as_of=date(2026, 11, 26), state="DATA_BLOCKED", evidence={"fixture": "legacy"}, **common,
            ),
            TechnicalPatternResult(
                identity_sha256="2" * 64, pattern="VCP", variant="horizontal_resistance",
                as_of=date(2026, 11, 25), state="NEAR_PIVOT", evidence={
                    "autonomous_research": {"policy_version": "autonomous_research_v1",
                                             "pattern_quality": "research_eligible"},
                    "geometry": {"pivot": 105, "support": 95},
                }, **common,
            ),
            TechnicalPatternResult(
                identity_sha256="3" * 64, pattern="BULL_FLAG", variant="mild_descending_channel",
                as_of=date(2026, 11, 25), state="NO_PATTERN", evidence={
                    "autonomous_research": {"policy_version": "autonomous_research_v1",
                                             "pattern_quality": "research_eligible"},
                }, **common,
            ),
        ])
        db.commit()
        snapshot = vcp_screening_snapshot(db, mode="autonomous_research", limit=10)
        result = snapshot["items"][0]["patterns"]["VCP"]
        assert result["screening_status"] == "RESEARCH_PATTERN"
        assert result["variants"][0]["identity_sha256"] == "2" * 64
        assert snapshot["summary"]["research_vcp_detections"] == 1
        assert snapshot["summary"]["not_screened_companies"] == 0
    engine.dispose()


def test_active_research_detection_queues_candidate_only_fundamental_jobs_idempotently(tmp_path, monkeypatch):
    isin, key = "INE000A01000", "NSE_EQ|FIXTURE"
    engine = create_engine(f"sqlite:///{tmp_path / 'candidate-jobs.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    settings = SimpleNamespace(
        data_objects_dir=tmp_path / "objects", daily_initial_candle_sessions=250, daily_corporate_action_refresh_days=7,
        daily_quarterly_refresh_days=45, daily_annual_refresh_days=180,
        daily_profile_refresh_days=30, daily_shareholding_refresh_days=90,
    )
    monkeypatch.setattr("app.services.vcp_screening._eligible_companies", lambda db: (
        {"source_report_date": "2026-11-23"}, [{
            "company_isin": isin, "company_name": "Fixture Company", "symbol": "FIX",
            "market_cap_inr": "60000000000", "market_cap_report_date": "2026-11-23",
        }],
    ))
    monkeypatch.setattr(
        "app.services.vcp_screening.latest_completed_session",
        lambda *args, **kwargs: {"status": "verified", "session_date": "2026-11-27"},
    )
    monkeypatch.setattr("app.services.vcp_screening.persist_daily_patterns", lambda *args, **kwargs: [{
        "pattern": "VCP", "variant": "horizontal_resistance", "state": "FORMING",
        "evidence": {"geometry": {"pivot": 105}, "autonomous_research": {
            "pattern_quality": "research_eligible",
        }},
    }])
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    monkeypatch.setattr("app.services.financial_normalization.normalize_company_financial_sources",
                        lambda *args, **kwargs: {"issues": []})
    monkeypatch.setattr("app.services.fundamental_evaluation.evaluate_company", lambda *args, **kwargs: {})

    with sessions() as db:
        db.add(Company(isin=isin, legal_name="Fixture Company"))
        db.add(Instrument(
            instrument_key=key, company_isin=isin, exchange="NSE", segment="NSE_EQ",
            instrument_type="EQ", trading_symbol="FIX", name="Fixture Company", source="upstox",
            active_in_latest_master=True, symbol_history=[], instrument_master_object_hash="a" * 64,
        ))
        db.add(MarketCandleRaw(
            company_isin=isin, instrument_key=key, timeframe="1D",
            candle_timestamp=datetime(2026, 11, 26, tzinfo=timezone.utc), candle_date=date(2026, 11, 26),
            open=100, high=102, low=99, close=101, volume=1000, source="upstox",
            payload_hash="b" * 64, raw_response_hash="c" * 64,
            instrument_master_snapshot_hash="a" * 64,
        ))
        db.commit()

        first = run_autonomous_research_screen(db, batch_size=1)
        first_count = db.scalar(select(func.count()).select_from(CollectionJob))
        assert first["unique_technical_candidates"] == 1
        assert first["unique_candidates_with_due_collection_jobs"] == 1
        from app.adapters.filing_indexes import EXCHANGE_INDEXES
        expected_jobs = 11 + sum(map(len, EXCHANGE_INDEXES.values()))
        assert len(first["candidate_collection_jobs"][isin]) == expected_jobs
        assert first_count == expected_jobs

        second = run_autonomous_research_screen(db, batch_size=1)
        assert {j["job_id"] for j in second["candidate_collection_jobs"][isin]} == {
            j["job_id"] for j in first["candidate_collection_jobs"][isin] if j.get("source") in {"nse", "bse"}
        }
        assert db.scalar(select(func.count()).select_from(CollectionJob)) == first_count
    engine.dispose()
