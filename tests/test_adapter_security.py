import httpx
import gzip
import json

import pytest
from datetime import date, datetime, timezone
from pydantic import SecretStr

from app.adapters.upstox import UpstoxMarketDataAdapter
from app.config import Settings
from app.core.errors import CredentialMissing, DataValidationError, ProviderError
from app.models import CollectionJob, Company, FetchEvent
from app.schemas import CandleRequest
from app.storage.object_store import LocalObjectStore


class ImmediateLimiter:
    async def reserve(self, db, **fields):
        event = FetchEvent(**fields, outcome="started", attempted_at=datetime.now(timezone.utc))
        db.add(event)
        db.commit()
        db.refresh(event)
        return event


async def test_401_evidence_is_redacted_and_does_not_expose_token(db, tmp_path):
    secret = "never-return-this-token"
    db.add(Company(isin="INE002A01018", legal_name="Reliance Industries Limited"))
    db.add(CollectionJob(
        id="job-1", idempotency_key="a" * 64, company_isin="INE002A01018",
        source="upstox", adapter_family="market_data", operation="test",
        scope={}, requested_from_date=date(2024, 1, 1), requested_to_date=date(2024, 1, 2),
        status="running", output_refs={}, attempts=1,
    ))
    db.commit()

    def handler(request):
        assert request.headers["Authorization"] == f"Bearer {secret}"
        return httpx.Response(401, json={"message": "unauthorized"}, headers={
            "X-Request-ID": "request-123", "Authorization": secret,
        })

    settings = Settings(upstox_access_token=SecretStr(secret), egress_profile_id="fixed-test")
    adapter = UpstoxMarketDataAdapter(
        LocalObjectStore(tmp_path / "objects"), settings=settings, limiter=ImmediateLimiter(),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(ProviderError) as err:
        await adapter.fetch_daily_candles(
            db, "job-1", CandleRequest(
                instrument_key="NSE_EQ|INE002A01018",
                from_date="2024-01-01", to_date="2024-01-02",
            ),
        )
    event = db.query(FetchEvent).one()
    serialized = str(event.classification_evidence) + str(err.value)
    assert event.error_class == "401"
    assert event.classification_evidence["reference_id"] == "request-123"
    assert "authorization" not in event.classification_evidence["response_headers"]
    assert secret not in serialized


async def test_missing_token_stops_before_request(db, tmp_path):
    settings = Settings(upstox_access_token=None)
    adapter = UpstoxMarketDataAdapter(LocalObjectStore(tmp_path / "objects"), settings=settings)
    with pytest.raises(CredentialMissing):
        await adapter.fetch_daily_candles(
            db, "no-job", CandleRequest(
                instrument_key="NSE_EQ|INE002A01018",
                from_date="2024-01-01", to_date="2024-01-02",
            ),
        )

 

async def test_response_echoing_token_is_never_saved(db, tmp_path):
    secret = "never-persist-this-token"
    db.add(Company(isin="INE002A01018", legal_name="Reliance Industries Limited"))
    db.add(CollectionJob(
        id="job-echo", idempotency_key="b" * 64, company_isin="INE002A01018",
        source="upstox", adapter_family="market_data", operation="test",
        scope={}, requested_from_date=date(2024, 1, 1), requested_to_date=date(2024, 1, 2),
        status="running", output_refs={}, attempts=1,
    ))
    db.commit()
    body = ("provider echoed " + secret).encode()
    adapter = UpstoxMarketDataAdapter(
        LocalObjectStore(tmp_path / "objects"),
        settings=Settings(upstox_access_token=SecretStr(secret)),
        limiter=ImmediateLimiter(),
        client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
        ),
    )
    with pytest.raises(ProviderError) as err:
        await adapter.fetch_daily_candles(
            db, "job-echo", CandleRequest(
                instrument_key="NSE_EQ|INE002A01018",
                from_date="2024-01-01", to_date="2024-01-02",
            ),
        )
    event = db.query(FetchEvent).filter_by(job_id="job-echo").one()
    assert err.value.code == "secret_echo_detected"
    assert event.response_object_hash is None
    assert secret not in str(event.classification_evidence)
    assert not (tmp_path / "objects").exists()


async def test_bse_instrument_master_uses_official_public_file(db, tmp_path):
    db.add(Company(isin="INE002A01018", legal_name="Reliance Industries Limited"))
    db.add(CollectionJob(
        id="job-bse-master", idempotency_key="c" * 64, company_isin="INE002A01018",
        source="upstox", adapter_family="market_data", operation="instrument_master",
        scope={}, requested_from_date=date(2026, 1, 1), requested_to_date=date(2026, 1, 2),
        status="running", output_refs={}, attempts=1,
    ))
    db.commit()
    body = gzip.compress(json.dumps([{
        "isin": "INE002A01018", "exchange": "BSE", "segment": "BSE_EQ",
        "instrument_type": "A", "instrument_key": "BSE_EQ|INE002A01018",
        "trading_symbol": "RELIANCE", "name": "RELIANCE INDUSTRIES LTD",
    }]).encode())
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, headers={"Content-Type": "application/gzip"}, content=body)

    adapter = UpstoxMarketDataAdapter(
        LocalObjectStore(tmp_path / "objects"), settings=Settings(upstox_access_token=None),
        limiter=ImmediateLimiter(),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(DataValidationError, match="only NSE and BSE"):
        await adapter.fetch_instrument_master(db, "job-bse-master", exchange="MCX")
    assert requests == []

    payload = await adapter.fetch_instrument_master(db, "job-bse-master", exchange="bse")
    rows = adapter.parse_instrument_master(payload.body, "INE002A01018")
    listing = adapter.resolve_equity_listing(
        rows, target_isin="INE002A01018", exchange="BSE", segment="BSE_EQ",
    )

    assert str(requests[0].url) == "https://assets.upstox.com/market-quote/instruments/exchange/BSE.json.gz"
    assert "Authorization" not in requests[0].headers
    assert listing.instrument_key == "BSE_EQ|INE002A01018"
    assert db.query(FetchEvent).filter_by(job_id="job-bse-master").one().outcome == "success"


def test_health_reports_configuration_without_returning_token(monkeypatch, db):
    from app.api import routes

    secret = "do-not-return"
    monkeypatch.setattr(routes, "get_settings", lambda: Settings(upstox_access_token=SecretStr(secret)))
    response = routes.health(db)
    assert response["services"]["upstox_configuration"]["status"] == "configured"
    assert secret not in str(response)
