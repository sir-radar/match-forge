"""Unit tests and architectural invariants for the shared scoreline derivation engine."""

from __future__ import annotations

from datetime import date

import pytest
from football.forecasting.market_projection import TOTAL_LINES
from football.markets.scoreline_derivation import (
    DERIVATION_METHOD,
    PROVENANCE_PROVIDER_NATIVE,
    PROVENANCE_SCORELINE_DERIVED,
    SCORELINE_DERIVATION_VERSION,
    derive_scoreline_markets,
    market_slot,
)
from football.markets.settlement import MatchSettlementData, settle_market
from football.markets.taxonomy import MARKET_SPEC_BY_ID, MarketPeriod, RequiredData
from football.product.external_prediction_providers import (
    btfstats_page_url,
    parse_btfstats,
    parse_predictz,
)

_UNSUPPORTED_MARKETS = frozenset(
    {
        "FIRST_HALF_RESULT",
        "SECOND_HALF_RESULT",
        "FIRST_HALF_TOTALS",
        "SECOND_HALF_TOTALS",
        "FIRST_HALF_BTTS",
        "SECOND_HALF_BTTS",
        "WIN_EITHER_HALF",
        "WIN_BOTH_HALVES",
        "SCORE_BOTH_HALVES",
        "HIGHEST_SCORING_HALF",
        "HT_FT",
        "CORNERS_TOTAL",
        "CORNERS_TEAM",
        "CORNERS_FIRST_HALF",
        "CORNERS_SECOND_HALF",
        "CORNERS_HANDICAP",
        "CORNER_1X2",
        "CORNER_RACE",
        "CORNERS_RANGE",
        "CARDS_TOTAL",
        "CARDS_TEAM",
        "YELLOW_CARDS",
        "RED_CARDS",
        "CARDS_HANDICAP",
        "FIRST_CARD",
        "PLAYER_CARDS",
        "FIRST_TEAM_TO_SCORE",
        "LAST_TEAM_TO_SCORE",
        "PENALTY_AWARDED",
        "PLAYER_GOALSCORER",
        "PLAYER_ASSISTS",
        "TEAM_SHOTS",
        "TEAM_SHOTS_ON_TARGET",
        "TEAM_OFFSIDES",
        "TEAM_FOULS",
        "ASIAN_GOAL_HANDICAP",
        "EUROPEAN_GOAL_HANDICAP",
    }
)


def _by_market_slot(home_goals: int, away_goals: int) -> dict[tuple[str, str], str]:
    result = derive_scoreline_markets(home_goals, away_goals)
    return {(item.market_id, item.sub_market_key): item.selection for item in result.selections}


@pytest.mark.parametrize(
    ("home_goals", "away_goals"),
    [
        (1, 3),
        (1, 0),
        (0, 0),
        (2, 1),
        (3, 3),
        (5, 4),
        (0, 4),
        (4, 0),
    ],
)
def test_every_derived_selection_is_canonical_and_settles_won(
    home_goals: int, away_goals: int
) -> None:
    result = derive_scoreline_markets(home_goals, away_goals, include_correct_score=True)
    assert result.home_goals == home_goals
    assert result.away_goals == away_goals
    assert result.period == "REGULATION_90"
    assert result.derivation_version == SCORELINE_DERIVATION_VERSION
    assert result.derivation_method == DERIVATION_METHOD

    seen_slots: set[tuple[str, str]] = set()
    match_data = MatchSettlementData(
        fixture_status="FINISHED",
        score_basis="REGULATION_90",
        home_goals=home_goals,
        away_goals=away_goals,
    )
    for item in result.selections:
        assert item.market_id not in _UNSUPPORTED_MARKETS
        spec = MARKET_SPEC_BY_ID.get(item.market_id)
        assert spec is not None, f"unregistered market {item.market_id}"
        assert spec.period == MarketPeriod.REGULATION_90
        assert spec.required_data == (RequiredData.REGULATION_SCORE,)
        assert spec.external_settlement_supported is True

        slot_key = (item.market_id, item.sub_market_key)
        assert slot_key not in seen_slots, f"duplicate slot {slot_key}"
        seen_slots.add(slot_key)

        outcome = settle_market(item.market_id, item.selection, match_data)
        assert outcome.state == "WON", (
            f"{home_goals}-{away_goals} derived {item.market_id}:{item.selection} "
            f"settled {outcome.state} ({outcome.detail})"
        )


def test_derive_1_3_scoreline_markets() -> None:
    picks = _by_market_slot(1, 3)
    assert picks[("RESULT_1X2", "")] == "AWAY_WIN"
    assert picks[("DOUBLE_CHANCE", "")] == "DRAW_OR_AWAY"
    assert picks[("BTTS", "")] == "BTTS_YES"
    assert ("TOTAL_GOALS", "0_5") not in picks
    for line, expected in (
        ("1_5", "TOTAL_OVER_1_5"),
        ("2_5", "TOTAL_OVER_2_5"),
        ("3_5", "TOTAL_OVER_3_5"),
        ("4_5", "TOTAL_UNDER_4_5"),
        ("5_5", "TOTAL_UNDER_5_5"),
        ("6_5", "TOTAL_UNDER_6_5"),
    ):
        assert picks[("TOTAL_GOALS", line)] == expected
    assert picks[("TEAM_GOALS", "HOME_0_5")] == "HOME_OVER_0_5"
    assert picks[("TEAM_GOALS", "HOME_1_5")] == "HOME_UNDER_1_5"
    assert picks[("TEAM_GOALS", "AWAY_2_5")] == "AWAY_OVER_2_5"
    assert picks[("TEAM_GOALS", "AWAY_3_5")] == "AWAY_UNDER_3_5"
    assert picks[("TEAM_TO_SCORE", "HOME")] == "HOME_YES"
    assert picks[("TEAM_TO_SCORE", "AWAY")] == "AWAY_YES"
    assert picks[("CLEAN_SHEET", "HOME")] == "HOME_NO"
    assert picks[("CLEAN_SHEET", "AWAY")] == "AWAY_NO"
    assert picks[("ODD_EVEN_GOALS", "")] == "EVEN"
    assert picks[("EXACT_TOTAL_GOALS", "")] == "EXACT_4"
    assert picks[("GOAL_RANGE", "")] == "RANGE_4_6"
    assert picks[("WINNING_MARGIN", "")] == "AWAY_BY_2"
    assert ("WIN_TO_NIL", "") not in picks
    assert picks[("RESULT_BTTS", "")] == "AWAY_YES"
    assert picks[("RESULT_GOALS", "2_5")] == "AWAY_OVER_2_5"
    assert picks[("RESULT_GOALS", "4_5")] == "AWAY_UNDER_4_5"
    assert picks[("DOUBLE_CHANCE_BTTS", "")] == "DRAW_OR_AWAY_YES"
    assert picks[("GOALS_BTTS", "2_5")] == "OVER_2_5_YES"


def test_derive_1_0_and_0_0_and_high_scoring_edge_cases() -> None:
    p10 = _by_market_slot(1, 0)
    assert p10[("RESULT_1X2", "")] == "HOME_WIN"
    assert p10[("BTTS", "")] == "BTTS_NO"
    assert ("TOTAL_GOALS", "0_5") not in p10
    for line in (val for val in TOTAL_LINES if val >= 1.5):
        key = str(line).replace(".", "_")
        assert p10[("TOTAL_GOALS", key)] == f"TOTAL_UNDER_{key}"
    assert p10[("CLEAN_SHEET", "HOME")] == "HOME_YES"
    assert p10[("CLEAN_SHEET", "AWAY")] == "AWAY_NO"
    assert p10[("TEAM_TO_SCORE", "HOME")] == "HOME_YES"
    assert p10[("TEAM_TO_SCORE", "AWAY")] == "AWAY_NO"
    assert p10[("WIN_TO_NIL", "")] == "HOME"
    assert p10[("WINNING_MARGIN", "")] == "HOME_BY_1"
    assert p10[("ODD_EVEN_GOALS", "")] == "ODD"
    assert p10[("GOAL_RANGE", "")] == "RANGE_0_1"

    p00 = _by_market_slot(0, 0)
    assert p00[("RESULT_1X2", "")] == "DRAW"
    assert ("DOUBLE_CHANCE", "") not in p00
    assert p00[("BTTS", "")] == "BTTS_NO"
    assert ("TOTAL_GOALS", "0_5") not in p00
    assert p00[("TOTAL_GOALS", "1_5")] == "TOTAL_UNDER_1_5"
    assert p00[("CLEAN_SHEET", "HOME")] == "HOME_YES"
    assert p00[("CLEAN_SHEET", "AWAY")] == "AWAY_YES"
    assert p00[("TEAM_TO_SCORE", "HOME")] == "HOME_NO"
    assert p00[("TEAM_TO_SCORE", "AWAY")] == "AWAY_NO"
    assert p00[("ODD_EVEN_GOALS", "")] == "EVEN"
    assert p00[("EXACT_TOTAL_GOALS", "")] == "EXACT_0"
    assert p00[("WINNING_MARGIN", "")] == "DRAW"
    assert ("WIN_TO_NIL", "") not in p00

    p54 = _by_market_slot(5, 4)
    assert p54[("EXACT_TOTAL_GOALS", "")] == "EXACT_9"
    assert ("GOAL_RANGE", "") not in p54
    assert p54[("TOTAL_GOALS", "6_5")] == "TOTAL_OVER_6_5"


@pytest.mark.parametrize(
    ("home_goals", "away_goals", "period"),
    [
        (-1, 0, "REGULATION_90"),
        (0, -1, "REGULATION_90"),
        (True, 0, "REGULATION_90"),
        (1, False, "REGULATION_90"),
        ("1", 0, "REGULATION_90"),
        (1, 0, "FIRST_HALF"),
        (1, 0, "SECOND_HALF"),
    ],
)
def test_derive_scoreline_markets_rejects_invalid_inputs(
    home_goals: object, away_goals: object, period: str
) -> None:
    with pytest.raises(ValueError):
        derive_scoreline_markets(home_goals, away_goals, period=period)  # type: ignore[arg-type]


def test_derive_scoreline_markets_is_deterministic() -> None:
    first = derive_scoreline_markets(2, 1)
    second = derive_scoreline_markets(2, 1)
    assert first == second


def test_market_slot_matches_expected_submarket_keys() -> None:
    assert market_slot("TOTAL_GOALS", "TOTAL_OVER_2_5") == "2_5"
    assert market_slot("TEAM_GOALS", "HOME_OVER_1_5") == "HOME_1_5"
    assert market_slot("CLEAN_SHEET", "AWAY_YES") == "AWAY"
    assert market_slot("TEAM_TO_SCORE", "HOME_NO") == "HOME"
    assert market_slot("RESULT_GOALS", "HOME_OVER_2_5") == "2_5"
    assert market_slot("DOUBLE_CHANCE_GOALS", "HOME_OR_DRAW_UNDER_3_5") == "3_5"
    assert market_slot("GOALS_BTTS", "OVER_2_5_YES") == "2_5"
    assert market_slot("RESULT_1X2", "HOME_WIN") == ""


def test_btfstats_and_predictz_both_invoke_shared_derivation_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import football.product.external_prediction_derivation as derivation_mod

    calls: list[tuple[int, int]] = []
    real_fn = derivation_mod.derive_scoreline_markets

    def _spy(home_goals: int, away_goals: int, **kwargs: object) -> object:
        calls.append((home_goals, away_goals))
        return real_fn(home_goals, away_goals, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(derivation_mod, "derive_scoreline_markets", _spy)

    day = date(2026, 12, 16)
    btf_rows = parse_btfstats(
        '{"date": "2026-12-16", "fixtures": [{"id": 1, "ts": 1797433200, "country": "E", '
        '"league": "L", "home": "H", "away": "A", "card": {"sc": [1, 3]}, "tips": []}]}',
        day,
        btfstats_page_url(day, day),
        __import__("collections").Counter(),
    )
    pz_html = """
    <h1>16th December 2026</h1>
    <div class="pttable">
      <div class="ptlg"><a href="/tips">League Tips</a></div>
      <div class="pttr ptcnt">
        <div class="ptgame"><a href="/m/1">H vs A</a></div>
        <div class="ptpredboxsml">Home 2-1</div>
      </div>
    </div>
    """
    pz_rows = parse_predictz(pz_html, day, "https://www.predictz.com/predictions/")

    assert calls == [(1, 3), (2, 1)]
    assert any(
        (r.provider_metadata or {}).get("provenance") == PROVENANCE_SCORELINE_DERIVED
        for r in btf_rows
    )
    assert any(
        (r.provider_metadata or {}).get("provenance") == PROVENANCE_PROVIDER_NATIVE
        for r in btf_rows
    )
    assert any(
        (r.provider_metadata or {}).get("provenance") == PROVENANCE_SCORELINE_DERIVED
        for r in pz_rows
    )
