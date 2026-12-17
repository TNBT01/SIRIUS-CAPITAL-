from datetime import date, datetime, timezone

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base, get_db
from app.main import app
from app.models import CollectionJob, Company


@pytest.mark.asyncio
async def test_company_collection_jobs_is_read_only_and_paginated(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'company_jobs.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    now = datetime(2026, 11, 25, tzinfo=timezone.utc)
    isin = "INE009A01021"
    with sessions() as db:
        db.add(Company(isin=isin, legal_name="Infosys Limited"))
        for job_id, operation, status, updated in (
            ("older-job", "collect_company_profile", "completed", now),
            ("newer-job", "collect_daily_candles", "running", now.replace(hour=1)),
        ):
            db.add(CollectionJob(
                id=job_id, idempotency_key=("a" if job_id == "older-job" else "b") * 64,
                company_isin=isin, source="upstox", adapter_family="market_data",
                operation=operation, scope={"company_isin": isin},
                requested_from_date=date(2026, 11, 24), requested_to_date=date(2026, 11, 25),
                attempts=1, status=status, output_refs={"raw_response": "c" * 64},
                created_at=now, updated_at=updated,
            ))
        db.commit()

    def override_get_db():
        with sessions() as db:
            yield db

    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            first = await client.get(f"/api/v1/companies/{isin}/collection-jobs?limit=1")
            assert first.status_code == 200
            assert first.json()["total"] == 2
            assert first.json()["items"][0]["id"] == "newer-job"
            assert first.json()["items"][0]["output_refs"] == {"raw_response": "c" * 64}
            second = await client.get(f"/api/v1/companies/{isin}/collection-jobs?limit=1&offset=1")
            assert second.json()["items"][0]["id"] == "older-job"
            assert (await client.get("/api/v1/companies/INEXXX/collection-jobs")).status_code == 404
            with sessions() as db:
                assert db.query(CollectionJob).count() == 2
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous
        engine.dispose()
