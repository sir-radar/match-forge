"""Authoritative centralized football betting market intelligence package."""

from football.markets.taxonomy import (
    EXTERNAL_RECOGNITION_MARKETS,
    EXTERNAL_SETTLEMENT_MARKETS,
    MARKET_SPEC_BY_ID,
    MARKET_SPECS,
    MarketCategory,
    MarketPeriod,
    MarketSpec,
    RequiredData,
    get_market_spec,
    market_aliases_map,
    markets_by_category,
)

__all__ = [
    "EXTERNAL_RECOGNITION_MARKETS",
    "EXTERNAL_SETTLEMENT_MARKETS",
    "MARKET_SPECS",
    "MARKET_SPEC_BY_ID",
    "MarketCategory",
    "MarketPeriod",
    "MarketSpec",
    "RequiredData",
    "get_market_spec",
    "market_aliases_map",
    "markets_by_category",
]
