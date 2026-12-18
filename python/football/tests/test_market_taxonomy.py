"""Tests for the canonical football betting market taxonomy."""

from __future__ import annotations

from football.forecasting.canonical_market_catalogue import canonical_market_catalogue
from football.markets.taxonomy import (
    EXTERNAL_RECOGNITION_MARKETS,
    EXTERNAL_SETTLEMENT_MARKETS,
    MARKET_SPEC_BY_ID,
    MARKET_SPECS,
    MarketCategory,
    MarketPeriod,
    RequiredData,
    get_market_spec,
    markets_by_category,
)


def test_taxonomy_market_ids_are_unique_and_non_empty() -> None:
    ids = [spec.market_id for spec in MARKET_SPECS]
    assert len(ids) == len(set(ids))
    assert len(ids) >= 45
    for spec in MARKET_SPECS:
        assert spec.market_id
        assert spec.display_name
        assert spec.selections
        assert spec.required_data


def test_taxonomy_covers_all_required_categories() -> None:
    expected_categories = {
        MarketCategory.MATCH_RESULT,
        MarketCategory.DRAW_NO_BET,
        MarketCategory.GOALS,
        MarketCategory.HALVES,
        MarketCategory.HANDICAP,
        MarketCategory.CORNERS,
        MarketCategory.CARDS,
        MarketCategory.COMBINED,
        MarketCategory.GOAL_TIMING,
        MarketCategory.TEAM_STATISTICS,
        MarketCategory.PLAYERS,
    }
    assert expected_categories <= {spec.category for spec in MARKET_SPECS}
    assert len(markets_by_category(MarketCategory.DRAW_NO_BET)) >= 3
    assert len(markets_by_category(MarketCategory.CORNERS)) >= 7
    assert len(markets_by_category(MarketCategory.CARDS)) >= 6


def test_taxonomy_distinguishes_periods_and_void_push_rules() -> None:
    dnb = get_market_spec("DRAW_NO_BET")
    assert dnb is not None
    assert dnb.supports_void is True
    assert dnb.period == MarketPeriod.REGULATION_90

    hweh = get_market_spec("WIN_EITHER_HALF")
    wbh = get_market_spec("WIN_BOTH_HALVES")
    assert hweh is not None and wbh is not None
    assert hweh.period == MarketPeriod.EITHER_HALF
    assert wbh.period == MarketPeriod.BOTH_HALVES
    assert RequiredData.HALF_TIME_SCORE in hweh.required_data
    assert RequiredData.REGULATION_SCORE in hweh.required_data

    ah = get_market_spec("ASIAN_GOAL_HANDICAP")
    eh = get_market_spec("EUROPEAN_GOAL_HANDICAP")
    assert ah is not None and eh is not None
    assert (
        ah.supports_void is True
        and ah.supports_push is True
        and ah.supports_half_settlement is True
    )
    assert eh.supports_void is False and eh.supports_half_settlement is False


def test_canonical_catalogue_reflects_taxonomy_specs() -> None:
    catalogue_ids = {entry.market_id: entry for entry in canonical_market_catalogue()}
    for market_id in MARKET_SPEC_BY_ID:
        assert market_id in catalogue_ids
        entry = catalogue_ids[market_id]
        assert entry.external_normalization_supported == (market_id in EXTERNAL_RECOGNITION_MARKETS)
        assert entry.settlement_supported == (market_id in EXTERNAL_SETTLEMENT_MARKETS)


def test_excluded_goals_interpretation_and_settlement() -> None:
    from football.markets.interpreter import interpret_market
    from football.markets.settlement import MatchSettlementData, settle_market

    for raw, expected_pair in (
        ("Excluded Number of Goals 0", ("EXCLUDED_TOTAL_GOALS", "NOT_0")),
        ("Excluded Goals 2", ("EXCLUDED_TOTAL_GOALS", "NOT_2")),
        ("Excluded Number of Goals 5+", ("EXCLUDED_TOTAL_GOALS", "NOT_5_PLUS")),
        ("Excluded Number of Goals - Home 1", ("EXCLUDED_HOME_GOALS", "NOT_1")),
        ("Excluded Goals - Home 3+", ("EXCLUDED_HOME_GOALS", "NOT_3_PLUS")),
        ("Excluded Number of Goals - Away 0", ("EXCLUDED_AWAY_GOALS", "NOT_0")),
        ("Excluded Goals - Away 3+", ("EXCLUDED_AWAY_GOALS", "NOT_3_PLUS")),
    ):
        res = interpret_market(raw)
        assert res.recognized is True
        assert res.as_pair() == expected_pair

    # First-half and out-of-range variants must stay unmapped.
    for rejected in (
        "1st Half Excluded Goals 0",
        "First Half Excluded Number of Goals 1",
        "Excluded Goals 6",
        "Excluded Goals - Home 4",
    ):
        assert interpret_market(rejected).recognized is False

    scorelines = [
        (0, 0),
        (1, 0),
        (0, 1),
        (1, 1),
        (2, 0),
        (2, 1),
        (2, 2),
        (3, 0),
        (0, 3),
        (3, 2),
        (4, 2),
        (3, 3),
    ]
    total_sels = ("NOT_0", "NOT_1", "NOT_2", "NOT_3", "NOT_4", "NOT_5_PLUS")
    team_sels = ("NOT_0", "NOT_1", "NOT_2", "NOT_3_PLUS")

    for h, a in scorelines:
        data = MatchSettlementData("FINISHED", "REGULATION_90", h, a)
        total = h + a
        expected_total_loser = "NOT_5_PLUS" if total >= 5 else f"NOT_{total}"
        for sel in total_sels:
            state = settle_market("EXCLUDED_TOTAL_GOALS", sel, data).state
            assert state == ("LOST" if sel == expected_total_loser else "WON")

        expected_home_loser = "NOT_3_PLUS" if h >= 3 else f"NOT_{h}"
        for sel in team_sels:
            state = settle_market("EXCLUDED_HOME_GOALS", sel, data).state
            assert state == ("LOST" if sel == expected_home_loser else "WON")

        expected_away_loser = "NOT_3_PLUS" if a >= 3 else f"NOT_{a}"
        for sel in team_sels:
            state = settle_market("EXCLUDED_AWAY_GOALS", sel, data).state
            assert state == ("LOST" if sel == expected_away_loser else "WON")
