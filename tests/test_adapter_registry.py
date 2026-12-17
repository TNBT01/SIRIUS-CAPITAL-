import pytest

from app.adapters.nse_filings import NSEFilingAdapter
from app.adapters.registry import capability_report, create_adapter, market_data_candidates
from app.adapters.upstox import UpstoxMarketDataAdapter
from app.core.errors import DataValidationError
from app.storage.object_store import LocalObjectStore


def test_registry_keeps_source_adapters_in_their_own_families(tmp_path):
    assert isinstance(create_adapter("filing", "nse"), NSEFilingAdapter)
    assert isinstance(
        create_adapter("market_data", "upstox", store=LocalObjectStore(tmp_path / "objects")),
        UpstoxMarketDataAdapter,
    )
    with pytest.raises(DataValidationError, match="No filing adapter is registered"):
        create_adapter("filing", "upstox")
    with pytest.raises(DataValidationError, match="No unknown adapter is registered"):
        create_adapter("unknown", "nse")


def test_capability_detection_filters_configured_fallbacks_by_supported_dataset():
    order = ["yahoo", "nse", "upstox"]
    assert market_data_candidates("daily_candles", order) == ["upstox"]
    assert market_data_candidates("official_filing_document", order) == []
    report = capability_report()
    assert report["market_data"]["daily_candles"]["selected"] == "upstox"
    assert report["market_data"]["daily_candles"]["fallback_sources"] == []
    assert report["providers"][0]["credential_configured"] is False or isinstance(
        report["providers"][0]["credential_configured"], bool
    )
