"""Authoritative centralized football betting market intelligence package."""

from football.markets.interpreter import (
    MarketInterpretation,
    interpret_market,
    map_external_market,
    normalize_market_text,
)
from football.markets.settlement import (
    MatchSettlementData,
    SettlementOutcome,
    settle_market,
)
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
    "MarketInterpretation",
    "MarketPeriod",
    "MarketSpec",
    "MatchSettlementData",
    "RequiredData",
    "SettlementOutcome",
    "get_market_spec",
    "interpret_market",
    "map_external_market",
    "market_aliases_map",
    "markets_by_category",
    "normalize_market_text",
    "settle_market",
]
