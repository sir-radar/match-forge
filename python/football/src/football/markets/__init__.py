"""Authoritative centralized football betting market intelligence package."""

from football.markets.interpreter import (
    MarketInterpretation,
    interpret_market,
    map_external_market,
    normalize_market_text,
)
from football.markets.rectification import (
    ImmutableMarketResolutionError,
    ProviderCoverageSummary,
    load_active_alias_overrides,
    provider_market_coverage_report,
    record_alias_override,
    record_prediction_market_resolution,
)
from football.markets.scoreline_derivation import (
    DERIVATION_METHOD,
    PROVENANCE_PROVIDER_NATIVE,
    PROVENANCE_SCORELINE_DERIVED,
    SCORELINE_DERIVATION_VERSION,
    DerivedMarketSelection,
    ScorelineDerivationResult,
    derive_scoreline_markets,
    market_slot,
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
    "DERIVATION_METHOD",
    "DerivedMarketSelection",
    "EXTERNAL_RECOGNITION_MARKETS",
    "EXTERNAL_SETTLEMENT_MARKETS",
    "ImmutableMarketResolutionError",
    "MARKET_SPECS",
    "MARKET_SPEC_BY_ID",
    "MarketCategory",
    "MarketInterpretation",
    "MarketPeriod",
    "MarketSpec",
    "MatchSettlementData",
    "PROVENANCE_PROVIDER_NATIVE",
    "PROVENANCE_SCORELINE_DERIVED",
    "ProviderCoverageSummary",
    "RequiredData",
    "SCORELINE_DERIVATION_VERSION",
    "ScorelineDerivationResult",
    "SettlementOutcome",
    "derive_scoreline_markets",
    "get_market_spec",
    "interpret_market",
    "load_active_alias_overrides",
    "map_external_market",
    "market_aliases_map",
    "market_slot",
    "markets_by_category",
    "normalize_market_text",
    "provider_market_coverage_report",
    "record_alias_override",
    "record_prediction_market_resolution",
    "settle_market",
]
