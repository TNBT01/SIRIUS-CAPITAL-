from datetime import date, datetime, timezone

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.db import Base, get_db
from app.main import app
from app.models import CollectionJob, Company, Instrument, MarketCandleRaw
from app.storage.object_store import LocalObjectStore
from app.services.universe import enqueue_universe_candle_batch, seed_universe_companies, universe_snapshot
from app.services.exchange_calendar import seed_nse_2026_calendar


NOW = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)
ISINS = ("INE555A01010", "INE666B01011")


def _add_company(db, isin, *, market_cap=None, status="unavailable_from_profile_endpoint", listings=("NSE",)):
    company = Company(isin=isin, legal_name=f"Fixture {isin}")
    db.add(company)
    db.flush()
    for exchange in listings:
        db.add(Instrument(
            instrument_key=f"{exchange}_EQ|{isin}", company_isin=isin, exchange=exchange,
            segment=f"{exchange}_EQ", instrument_type="EQ", trading_symbol=isin[-6:],
            name=company.legal_name, active_in_latest_master=True, symbol_history=[],
            instrument_master_object_hash="a" * 64, source="upstox",
        ))
    db.add(CollectionJob(
        id=f"profile-{isin}", idempotency_key=(isin[-6:] + "p").ljust(64, "0"),
        company_isin=isin, source="upstox", adapter_family="market_data",
        operation="collect_company_profile", scope={"company_isin": isin},
        requested_from_date=date(2026, 11, 24), requested_to_date=date(2026, 11, 24),
        attempts=1, status="completed", output_refs={"company_profile_raw": "f" * 64},
        result_json={
            "company_isin": isin, "company_market_cap_inr": market_cap,
            "company_market_cap_status": status, "company_market_cap_reason": "Only sector cap was reported.",
            "response_validation_status": "passed", "sector_market_cap_inr": {"value": 999999, "unit": "crore"},
        }, created_at=NOW, updated_at=NOW,
    ))
    db.flush()


def test_universe_deduplicates_dual_listings_and_never_uses_sector_market_cap(db):
    _add_company(db, ISINS[0], listings=("NSE", "BSE"))
    db.commit()

    snapshot = universe_snapshot(db, exchange="NSE", now=NOW, settings=Settings(data_objects_dir="."))
    assert snapshot["market_cap_floor_crore"] == "5000"
    assert snapshot["market_cap_floor_inr"] == "50000000000"
    assert snapshot["total_company_count"] == 1
    assert snapshot["page_eligible_count"] == 0
    company = snapshot["items"][0]
    assert company["company_isin"] == ISINS[0]
    assert company["market_cap_inr"] is None
    assert company["market_cap_status"] == "unavailable"
    assert company["eligible"] is False
    assert company["rejection_reasons"] == ["company_market_cap_unavailable"]

    all_listings = universe_snapshot(db, now=NOW, settings=Settings(data_objects_dir="."))["items"][0]
    assert {listing["exchange"] for listing in all_listings["listings"]} == {"NSE", "BSE"}
    assert "multiple_active_exchange_mappings_select_one_exchange" in all_listings["rejection_reasons"]


def test_universe_snapshot_handles_missing_object_store_directory(db, tmp_path):
    _add_company(db, ISINS[0])
    db.commit()

    missing_objects = tmp_path / "not-created-yet" / "objects"
    snapshot = universe_snapshot(
        db, exchange="NSE", now=NOW, settings=Settings(data_objects_dir=missing_objects)
    )

    assert snapshot["total_company_count"] == 1
    assert snapshot["items"][0]["company_isin"] == ISINS[0]


def test_bounded_candle_batch_is_idempotent_and_excludes_unknown_cap(db):
    _add_company(db, ISINS[0], market_cap="60000000000", status="available")
    _add_company(db, ISINS[1])
    db.commit()

    first = enqueue_universe_candle_batch(
        db, company_isins=[ISINS[0], ISINS[0], ISINS[1]], exchange="NSE",
        from_date=date(2026, 11, 23), to_date=date(2026, 11, 23),
        max_batch_size=20, settings=Settings(data_objects_dir="."), now=NOW,
    )
    assert first["submitted_company_count"] == 2
    assert first["duplicate_isins_deduplicated"] == [ISINS[0]]
    assert first["queued_job_count"] == 1
    assert first["rejected_or_unavailable_count"] == 1
    accepted = next(item for item in first["items"] if item["company_isin"] == ISINS[0])
    rejected = next(item for item in first["items"] if item["company_isin"] == ISINS[1])
    assert accepted["status"] == "queued" and accepted["job_id"]
    assert rejected["status"] == "rejected"
    assert rejected["reasons"] == ["company_market_cap_unavailable"]

    second = enqueue_universe_candle_batch(
        db, company_isins=[ISINS[0]], exchange="NSE",
        from_date=date(2026, 11, 23), to_date=date(2026, 11, 23),
        max_batch_size=20, settings=Settings(data_objects_dir="."), now=NOW,
    )
    assert second["items"][0]["job_id"] == accepted["job_id"]
    assert db.query(CollectionJob).filter_by(operation="collect_daily_candles").count() == 1

    with pytest.raises(ValueError, match="exceeds configured maximum"):
        enqueue_universe_candle_batch(
            db, company_isins=[ISINS[0], ISINS[1]], exchange="NSE",
            from_date=date(2026, 11, 23), to_date=date(2026, 11, 23),
            max_batch_size=1, settings=Settings(data_objects_dir="."), now=NOW,
        )


@pytest.mark.asyncio
async def test_universe_api_reports_unknown_market_cap_without_queueing(tmp_path, monkeypatch):
    import app.api.routes as routes
    engine = create_engine(f"sqlite:///{tmp_path / 'universe.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions() as db:
        _add_company(db, ISINS[1])
        db.commit()

    def override_get_db():
        with sessions() as db:
            yield db

    monkeypatch.setattr(routes, "get_settings", lambda: Settings(
        data_objects_dir=tmp_path / "objects", universe_max_batch_size=20,
    ))
    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/universe/candidates?exchange=NSE")
            assert response.status_code == 200
            assert response.json()["page_eligible_count"] == 0
            assert response.json()["items"][0]["market_cap_status"] == "unavailable"
            submitted = await client.post("/api/v1/universe/daily-candles/collect", json={
                "company_isins": [ISINS[1]], "exchange": "NSE",
                "from_date": "2026-11-23", "to_date": "2026-11-23",
            })
            assert submitted.status_code == 200
            assert submitted.json()["queued_job_count"] == 0
            assert submitted.json()["items"][0]["reasons"] == ["company_market_cap_unavailable"]
            with sessions() as db:
                assert db.query(CollectionJob).filter_by(operation="collect_daily_candles").count() == 0
            seeded = await client.post("/api/v1/universe/seed", json={
                "source": "caller_supplied", "source_url": "https://www.nseindia.com/companies-listing",
                "exchanges": ["NSE", "BSE"],
                "companies": [{"company_isin": ISINS[1], "legal_name": "Caller supplied name"}],
            })
            assert seeded.status_code == 200
            assert seeded.json()["companies_created"] == 0
            assert seeded.json()["source_verification_status"] == "caller_provided_not_independently_verified"
            assert seeded.json()["seed_snapshot_sha256"]
            assert len(seeded.json()["jobs"]) == 1
            assert (tmp_path / "objects" / seeded.json()["seed_snapshot_sha256"][:2]
                    / seeded.json()["seed_snapshot_sha256"]).is_file()
            with sessions() as db:
                assert db.query(CollectionJob).filter_by(operation="collect_daily_candles").count() == 0
                assert db.get(Company, ISINS[1]).legal_name == f"Fixture {ISINS[1]}"
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous
        engine.dispose()

def test_incremental_batch_uses_latest_single_provider_and_rejects_mixed_series(db):
    _add_company(db, ISINS[0], market_cap="60000000000", status="available")
    seed_nse_2026_calendar(db)
    db.add(MarketCandleRaw(
        company_isin=ISINS[0], instrument_key=f"NSE_EQ|{ISINS[0]}", timeframe="1D",
        candle_timestamp=datetime(2026, 11, 23, tzinfo=timezone.utc), candle_date=date(2026, 11, 23),
        open=100, high=101, low=99, close=100, volume=1000, source="upstox",
        payload_hash="b" * 64, raw_response_hash="c" * 64,
        instrument_master_snapshot_hash="a" * 64, fetched_at=NOW,
    ))
    db.commit()
    settings = Settings(data_objects_dir=".", daily_initial_candle_sessions=200)
    result = enqueue_universe_candle_batch(
        db, company_isins=[ISINS[0]], exchange="NSE", from_date=None,
        to_date=date(2026, 11, 24), max_batch_size=20,
        settings=settings, now=NOW,
    )
    item = result["items"][0]
    assert item["status"] == "queued" and len(item["jobs"]) == 1
    assert item["jobs"][0]["requested_window"]["to_date"] < "2026-11-23"
    assert item["jobs"][0]["requested_window"]["from_date"] < item["jobs"][0]["requested_window"]["to_date"]
    assert result["collection_job_count"] == 1

    db.add(MarketCandleRaw(
        company_isin=ISINS[0], instrument_key=f"NSE_EQ|{ISINS[0]}", timeframe="1D",
        candle_timestamp=datetime(2026, 11, 23, tzinfo=timezone.utc), candle_date=date(2026, 11, 23),
        open=100, high=101, low=99, close=100, volume=1000, source="other_provider",
        payload_hash="d" * 64, raw_response_hash="e" * 64,
        instrument_master_snapshot_hash="a" * 64, fetched_at=NOW,
    ))
    db.commit()
    ambiguous = universe_snapshot(db, exchange="NSE", now=NOW, settings=settings)
    item = ambiguous["items"][0]
    assert item["listings"][0]["series_selection_status"] == "ambiguous"
    assert "ambiguous_market_data_source_series" in item["rejection_reasons"]
    blocked = enqueue_universe_candle_batch(
        db, company_isins=[ISINS[0]], exchange="NSE", from_date=None,
        to_date=date(2026, 11, 25), max_batch_size=20,
        settings=settings, now=NOW,
    )
    assert blocked["items"][0]["status"] == "rejected"
    assert "ambiguous_market_data_source_series" in blocked["items"][0]["reasons"]
    assert db.query(CollectionJob).filter_by(operation="collect_daily_candles").count() == 1


def test_universe_rejects_company_below_approved_capitalization_floor(db):
    _add_company(db, ISINS[0], market_cap="49999999999", status="available")
    db.commit()
    result = universe_snapshot(db, exchange="NSE", now=NOW, settings=Settings(data_objects_dir="."))
    candidate = result["items"][0]
    assert candidate["market_cap_status"] == "available"
    assert candidate["eligible"] is False
    assert candidate["rejection_reasons"] == ["below_inr_5000_crore_market_cap_floor"]


def test_universe_seed_is_bounded_immutable_and_preserves_existing_names(db, tmp_path):
    db.add(Company(isin=ISINS[0], legal_name="User-maintained name"))
    db.commit()
    store = LocalObjectStore(tmp_path / "objects")
    entries = [
        {"company_isin": ISINS[0], "legal_name": "Changed provider spelling"},
        {"company_isin": ISINS[1], "legal_name": "New listed company"},
        {"company_isin": ISINS[1], "legal_name": "New listed company"},
    ]
    result = seed_universe_companies(
        db, companies=entries, source="nse", source_url="https://www.nseindia.com/companies-listing",
        exchanges=["NSE", "BSE"], max_batch_size=20, store=store, now=NOW,
    )
    assert result["companies_submitted"] == 2
    assert result["companies_created"] == 1
    assert result["duplicate_isins_deduplicated"] == [ISINS[1]]
    assert result["source_verification_status"] == "caller_provided_not_independently_verified"
    assert {job["company_name_status"] for job in result["jobs"]} == {
        "preserved_existing_name", "matched",
    }
    assert store.read_bytes(result["seed_snapshot_sha256"])
    assert db.get(Company, ISINS[0]).legal_name == "User-maintained name"
    assert db.query(Company).count() == 2
    first_ids = {job["company_isin"]: job["job_id"] for job in result["jobs"]}

    repeated = seed_universe_companies(
        db, companies=entries, source="nse", source_url="https://www.nseindia.com/companies-listing",
        exchanges=["NSE", "BSE"], max_batch_size=20, store=store, now=NOW,
    )
    assert {job["company_isin"]: job["job_id"] for job in repeated["jobs"]} == first_ids
    assert db.query(Company).count() == 2
    assert db.query(CollectionJob).filter_by(operation="refresh_instrument_mappings").count() == 2
    assert all(result["seed_snapshot_sha256"] in {
        row["sha256"] for row in (db.get(CollectionJob, job_id).output_refs or {}).get("universe_seed_snapshots", [])
    } for job_id in first_ids.values())

    with pytest.raises(ValueError, match="exceeds configured maximum"):
        seed_universe_companies(
            db, companies=entries[:2], source="nse", source_url="https://www.nseindia.com/companies-listing",
            exchanges=["NSE"], max_batch_size=1, store=store, now=NOW,
        )
