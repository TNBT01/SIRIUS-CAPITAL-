from app.adapters.nse_filings import NSEFilingAdapter
from app.adapters.upstox import UpstoxMarketDataAdapter
from app.config import get_settings
from app.core.errors import DataValidationError


_ADAPTERS = {
    ("filing", "nse"): NSEFilingAdapter,
    ("market_data", "upstox"): UpstoxMarketDataAdapter,
}
_CAPABILITIES = {
    ("filing", "nse"): {"official_filing_document"},
    ("market_data", "upstox"): {
        "instrument_master", "daily_candles", "corporate_actions", "quarterly_income_statement",
        "annual_income_statement", "balance_sheet", "cash_flow", "share_holdings", "company_profile",
    },
}


def create_adapter(adapter_family: str, source: str, **kwargs):
    factory = _ADAPTERS.get((adapter_family, source))
    if factory is None:
        raise DataValidationError(f"No {adapter_family} adapter is registered for source {source!r}")
    return factory(**kwargs)


def market_data_candidates(capability: str, preferred_sources=None) -> list[str]:
    if preferred_sources is None:
        preferred_sources = get_settings().market_data_provider_order.split(",")
    if isinstance(preferred_sources, str):
        preferred_sources = preferred_sources.split(",")
    ordered = [source.strip().lower() for source in preferred_sources if source.strip()]
    return [source for source in ordered
            if capability in _CAPABILITIES.get(("market_data", source), set())]


def capability_report(settings=None) -> dict:
    settings = settings or get_settings()
    order = [source.strip().lower() for source in settings.market_data_provider_order.split(",") if source.strip()]
    capabilities = sorted(set().union(*(
        values for (family, _), values in _CAPABILITIES.items() if family == "market_data"
    )))
    candidates = {name: market_data_candidates(name, order) for name in capabilities}
    return {
        "selection_policy": "configured ordered sources filtered by registered dataset capabilities",
        "configured_market_data_order": order,
        "market_data": {
            name: {"candidates": values, "selected": values[0] if values else None,
                   "fallback_sources": values[1:]}
            for name, values in candidates.items()
        },
        "providers": [
            {"source": "upstox", "adapter_family": "market_data", "registered": True,
             "credential_configured": bool(settings.upstox_access_token),
             "capabilities": sorted(_CAPABILITIES[("market_data", "upstox")])},
            {"source": "nse", "adapter_family": "filing", "registered": True,
             "credential_configured": None,
             "capabilities": sorted(_CAPABILITIES[("filing", "nse")])},
        ],
        "unregistered_alternatives": {
            "nse_mcp": "No NSE MCP connection is configured in this application/runtime.",
            "yahoo": "Not enabled for automated collection; current usage permission is not established.",
        },
    }
