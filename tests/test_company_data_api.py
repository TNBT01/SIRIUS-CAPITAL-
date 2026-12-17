from datetime import date, datetime, timezone
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base, get_db
from app.main import app
from app.models import (
    CollectionJob, Company, CorporateAction, Instrument, MarketCandleAdjusted, MarketCandleRaw,
    NormalizedFinancialRecord, NSEReportImport, NSEReportRow,
)


ISIN = "INE009A01021"


@pytest.mark.asyncio
async def test_company_data_endpoints_keep_series_provenance_and_page_records(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'company_data.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions() as db:
        db.add(Company(isin=ISIN, legal_name="Infosys Limited"))
        db.add(Instrument(
            instrument_key="NSE_EQ|INE009A01021", company_isin=ISIN, exchange="NSE", segment="NSE_EQ",
            instrument_type="EQ", trading_symbol="INFY", name="Infosys Limited",
            active_in_latest_master=True, symbol_history=[], instrument_master_object_hash="a" * 64,
        ))
        for source, suffix in (("upstox", "a"), ("fixture_backup", "b")):
            db.add(MarketCandleRaw(
                company_isin=ISIN, instrument_key="NSE_EQ|INE009A01021", timeframe="1D",
                candle_timestamp=datetime(2026, 11, 23, tzinfo=timezone.utc), candle_date=date(2026, 11, 23),
                open=Decimal("100"), high=Decimal("105"), low=Decimal("99"), close=Decimal("104"),
                volume=Decimal("1000"), source=source, payload_hash=suffix * 64,
                raw_response_hash=("c" if suffix == "a" else "d") * 64,
                instrument_master_snapshot_hash="e" * 64,
            ))
        for day, verification in ((22, "verified"), (23, "needs_review")):
            db.add(MarketCandleAdjusted(
                company_isin=ISIN, instrument_key="NSE_EQ|INE009A01021", timeframe="1D",
                candle_timestamp=datetime(2026, 11, day, tzinfo=timezone.utc), candle_date=date(2026, 11, day),
                open=Decimal("100"), high=Decimal("105"), low=Decimal("99"), close=Decimal("104"),
                volume=Decimal("1000"), source="upstox", policy_version="test-policy-v1",
                policy_hash="7" * 64, raw_series_input_hash="8" * 64, series_hash=str(day) * 64,
                series_object_hash="9" * 64, verification_state=verification, corporate_actions_applied=[],
            ))
        db.add(NormalizedFinancialRecord(
            id="f" * 64, source_identity_hash="1" * 64, company_isin=ISIN, source="nse",
            financial_concept="revenue_from_operations", original_concept="Revenue from operations",
            original_value_raw="4,821,100", original_numeric_value=Decimal("4821100"),
            original_unit="INR lakhs", scale_to_canonical=Decimal("100000"),
            canonical_value=Decimal("482110000000"), canonical_unit="INR", currency="INR",
            accounting_basis="consolidated", period_start=date(2026, 4, 1), period_end=date(2026, 6, 30),
            period_type="quarterly", source_document_id=None, source_fact_id=None, source_job_id=None,
            source_evidence_hash="2" * 64, source_available_at=datetime(2026, 7, 23, tzinfo=timezone.utc),
            source_publication_date=date(2026, 7, 23), revision_identity="original", source_dimensions={},
            validation_state="normalized", validation_issues=[], source_ref="NSE filing",
            normalization_policy_version="financial-normalization-v1",
        ))
        db.add(CollectionJob(
            id="holdings-job", idempotency_key="3" * 64, company_isin=ISIN, source="upstox",
            adapter_family="market_data", operation="collect_share_holdings", scope={},
            requested_from_date=date(2026, 11, 23), requested_to_date=date(2026, 11, 23),
            attempts=1, status="completed", output_refs={}, result_json={
                "raw_response_sha256": "4" * 64, "response_validation_status": "passed",
                "category_values": [{"category": "promoters", "periods": [{"period": "Jun 2026", "value": 50.0}]}],
            },
        ))
        db.add(CorporateAction(
            company_isin=ISIN, source="upstox", event_fingerprint="5" * 64,
            raw_event_type="bonus", event_type="bonus", ratio_raw="1:1", normalized_share_multiplier=Decimal("2"),
            ratio_convention="new:existing", ex_date=date(2024, 10, 28), verification_state="verified",
            raw_event={"event": "bonus"}, evidence_object_hash="6" * 64,
        ))
        db.add(NSEReportImport(
            archive_sha256="7" * 64, report_date=date(2026, 11, 23), filename="PR231126.zip",
            object_path="objects/77", status="completed", family_counts={}, member_inventory=[], import_issues=[],
        ))
        db.add_all([
            NSEReportRow(
                archive_sha256="7" * 64, report_date=date(2026, 11, 23), family="daily_price",
                row_sha256="8" * 64, company_isin=ISIN, symbol="INFY", series="EQ", mapping_status="mapped",
                row_payload={"OPEN_PRICE": "1114.10", "HIGH_PRICE": "1132.40", "LOW_PRICE": "1100.00",
                             "CLOSE_PRICE": "1103.40", "NET_TRDQTY": "12339881"},
            ),
            NSEReportRow(
                archive_sha256="7" * 64, report_date=date(2026, 11, 23), family="corporate_action",
                row_sha256="9" * 64, company_isin=ISIN, symbol="INFY", series="EQ", mapping_status="mapped",
                row_payload={"PURPOSE": "Dividend", "EX_DT": "2026-11-03", "RECORD_DT": "2026-11-04"},
            ),
        ])
        db.commit()

    def override_get_db():
        with sessions() as db:
            yield db

    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            company = (await client.get(f"/api/v1/companies/{ISIN.lower()}")).json()
            assert company["legal_name"] == "Infosys Limited"
            assert company["listings"][0]["trading_symbol"] == "INFY"
            series = (await client.get(f"/api/v1/companies/{ISIN}/market-data/candle-series?series_type=raw")).json()
            assert {item["source"] for item in series["items"]} == {"upstox", "fixture_backup"}
            upstox = next(item for item in series["items"] if item["source"] == "upstox")
            candles = (await client.get(
                f"/api/v1/companies/{ISIN}/market-data/candles?series_id={upstox['series_id']}&limit=1",
            )).json()
            assert candles["total"] == 1 and candles["price_basis"] == "provider_basis_unverified"
            assert candles["items"][0]["raw_response_sha256"] == "c" * 64
            assert (await client.get(
                f"/api/v1/companies/{ISIN}/market-data/candles?series_id={upstox['series_id']}&from_date=2026-12-01",
            )).json()["total"] == 0
            adjusted = (await client.get(
                f"/api/v1/companies/{ISIN}/market-data/candle-series?series_type=adjusted",
            )).json()
            assert len(adjusted["items"]) == 1
            assert adjusted["items"][0]["count"] == 2
            assert adjusted["items"][0]["verification_states"] == ["needs_review", "verified"]
            adjusted_candles = (await client.get(
                f"/api/v1/companies/{ISIN}/market-data/candles?series_id={adjusted['items'][0]['series_id']}",
            )).json()
            assert adjusted_candles["verification_states"] == ["needs_review", "verified"]
            financials = (await client.get(f"/api/v1/companies/{ISIN}/financial-records?limit=1")).json()
            assert financials["total"] == 1
            assert financials["items"][0]["canonical_value"] == "482110000000.000000000000"
            assert financials["items"][0]["source_evidence_sha256"] == "2" * 64
            holdings = (await client.get(f"/api/v1/companies/{ISIN}/shareholdings?limit=1")).json()
            assert holdings["items"] == [{"category": "promoters", "period": "Jun 2026", "value": 50.0,
                                         "source": "upstox", "source_evidence_sha256": "4" * 64}]
            actions = (await client.get(f"/api/v1/companies/{ISIN}/corporate-actions")).json()
            assert actions["items"][0]["verification_state"] == "needs_review"
            assert actions["items"][0]["recorded_verification_state"] == "verified"
            assert actions["items"][0]["evidence_sha256"] == "6" * 64
            prices = (await client.get(
                f"/api/v1/companies/{ISIN}/nse-report-rows?family=daily_price&limit=1",
            )).json()
            assert prices["source"] == "nse_pr_report"
            assert prices["items"][0]["row_payload"]["CLOSE_PRICE"] == "1103.40"
            assert prices["items"][0]["archive_sha256"] == "7" * 64
            schedule = (await client.get(
                f"/api/v1/companies/{ISIN}/nse-report-rows?family=corporate_action",
            )).json()
            assert schedule["items"][0]["row_payload"]["PURPOSE"] == "Dividend"
            assert schedule["items"][0]["mapping_status"] == "mapped"
            assert (await client.get(f"/api/v1/companies/{ISIN}/market-data/candles?series_id={'0' * 64}")).status_code == 404
            assert (await client.get(f"/api/v1/companies/{ISIN}/financial-records?limit=501")).status_code == 422
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous
        engine.dispose()
