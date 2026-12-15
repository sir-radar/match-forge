"""Tests for the reusable market recognition and normalization engine."""

from __future__ import annotations

import pytest
from football.markets.interpreter import interpret_market, map_external_market


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("DNB(1)", ("DRAW_NO_BET", "HOME")),
        ("DNB 1", ("DRAW_NO_BET", "HOME")),
        ("Home Draw No Bet", ("DRAW_NO_BET", "HOME")),
        ("DNB(2)", ("DRAW_NO_BET", "AWAY")),
        ("DNB 2", ("DRAW_NO_BET", "AWAY")),
        ("Away Draw No Bet", ("DRAW_NO_BET", "AWAY")),
        ("GG", ("BTTS", "BTTS_YES")),
        ("BTTS", ("BTTS", "BTTS_YES")),
        ("GG/BTTS", ("BTTS", "BTTS_YES")),
        ("Both Teams to Score Yes", ("BTTS", "BTTS_YES")),
        ("NG", ("BTTS", "BTTS_NO")),
        ("No BTTS", ("BTTS", "BTTS_NO")),
        ("Both Teams to Score No", ("BTTS", "BTTS_NO")),
        ("HWEH", ("WIN_EITHER_HALF", "HOME")),
        ("Home Win Either Half", ("WIN_EITHER_HALF", "HOME")),
        ("AWEH", ("WIN_EITHER_HALF", "AWAY")),
        ("Away Win Either Half", ("WIN_EITHER_HALF", "AWAY")),
        ("Home Win Both Halves", ("WIN_BOTH_HALVES", "HOME")),
        ("Away Win Both Halves", ("WIN_BOTH_HALVES", "AWAY")),
        ("O2.5,3", ("TOTAL_GOALS", "TOTAL_OVER_2_75")),
        ("Under 4.5", ("TOTAL_GOALS", "TOTAL_UNDER_4_5")),
        ("UN3.5", ("TOTAL_GOALS", "TOTAL_UNDER_3_5")),
        ("OV1.5", ("TOTAL_GOALS", "TOTAL_OVER_1_5")),
        ("Under 2.5 Goals", ("TOTAL_GOALS", "TOTAL_UNDER_2_5")),
        ("Home/Home", ("HT_FT", "HOME_HOME")),
        ("1/X", ("HT_FT", "HOME_DRAW")),
        ("HT 1", ("FIRST_HALF_RESULT", "HOME_WIN")),
        ("2H 2", ("SECOND_HALF_RESULT", "AWAY_WIN")),
        ("1H Over 0.5", ("FIRST_HALF_TOTALS", "OVER_0_5")),
        ("2H Under 1.5", ("SECOND_HALF_TOTALS", "UNDER_1_5")),
        ("Home Over 1.5", ("TEAM_GOALS", "HOME_OVER_1_5")),
        ("Away Under 0.5", ("TEAM_GOALS", "AWAY_UNDER_0_5")),
        ("AH Home -0.75", ("ASIAN_GOAL_HANDICAP", "HOME_-0_75")),
        ("Asian Handicap Away +1.25", ("ASIAN_GOAL_HANDICAP", "AWAY_+1_25")),
        ("EH Home -1", ("EUROPEAN_GOAL_HANDICAP", "HOME_-1")),
        ("Corners Over 9.5", ("CORNERS_TOTAL", "OVER_9_5")),
        ("Home Corners Over 4.5", ("CORNERS_TEAM", "HOME_OVER_4_5")),
        ("Yellow Cards Over 3.5", ("YELLOW_CARDS", "OVER_3_5")),
        ("Cards Under 4.5", ("CARDS_TOTAL", "UNDER_4_5")),
        ("1 & BTTS", ("RESULT_BTTS", "HOME_YES")),
        ("1 & Over 2.5", ("RESULT_GOALS", "HOME_OVER_2_5")),
        ("1X & Under 3.5", ("DOUBLE_CHANCE_GOALS", "HOME_OR_DRAW_UNDER_3_5")),
        ("2:1", ("CORRECT_SCORE", "SCORE_2_1")),
        ("  dnb(1)  ", ("DRAW_NO_BET", "HOME")),
    ],
)
def test_interpret_market_recognizes_canonical_and_provider_aliases(
    raw: str, expected: tuple[str, str]
) -> None:
    result = interpret_market(raw)
    assert result.recognized is True
    assert (result.market_id, result.selection) == expected
    assert result.original_text == raw.strip()
    assert map_external_market(raw) == expected


@pytest.mark.parametrize(
    "ambiguous_or_unknown",
    [
        "",
        "   ",
        "Draw No Bet",
        "Asian Handicap -1.5",
        "Unknown Exotic Special 42",
        "Win Either Half",
    ],
)
def test_interpret_market_preserves_unknown_or_ambiguous_as_unmapped(
    ambiguous_or_unknown: str,
) -> None:
    result = interpret_market(ambiguous_or_unknown)
    assert result.recognized is False
    assert result.market_id == "UNMAPPED"
    assert result.selection == ambiguous_or_unknown.strip()
    assert map_external_market(ambiguous_or_unknown) is None


def test_interpret_market_respects_provider_hints_and_overrides() -> None:
    assert map_external_market("O", provider_code="soccervital") == (
        "TOTAL_GOALS",
        "TOTAL_OVER_2_5",
    )
    assert map_external_market("U", provider_code="soccervital") == (
        "TOTAL_GOALS",
        "TOTAL_UNDER_2_5",
    )
    assert map_external_market("Yes", provider_code="slybet", market_hint="BTTS") == (
        "BTTS",
        "BTTS_YES",
    )
    assert map_external_market("No", provider_code="slybet", market_hint="BTTS") == (
        "BTTS",
        "BTTS_NO",
    )
    assert map_external_market(
        "Custom Label",
        alias_overrides={"custom label": ("DRAW_NO_BET", "HOME")},
    ) == ("DRAW_NO_BET", "HOME")
