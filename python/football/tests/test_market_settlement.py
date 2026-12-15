"""Tests for the authoritative market-specific settlement engine."""

from __future__ import annotations

import pytest
from football.markets.settlement import MatchSettlementData, settle_market


def _finished(
    h: int,
    a: int,
    *,
    ht_h: int | None = None,
    ht_a: int | None = None,
    hc: int | None = None,
    ac: int | None = None,
    hy: int | None = None,
    ay: int | None = None,
    hr: int | None = None,
    ar: int | None = None,
) -> MatchSettlementData:
    return MatchSettlementData(
        fixture_status="FINISHED",
        score_basis="REGULATION_90",
        home_goals=h,
        away_goals=a,
        ht_home_goals=ht_h,
        ht_away_goals=ht_a,
        home_corners=hc,
        away_corners=ac,
        home_yellow_cards=hy,
        away_yellow_cards=ay,
        home_red_cards=hr,
        away_red_cards=ar,
    )


def test_draw_no_bet_settlement_rules() -> None:
    assert settle_market("DRAW_NO_BET", "HOME", _finished(2, 1)).state == "WON"
    assert settle_market("DRAW_NO_BET", "HOME", _finished(1, 2)).state == "LOST"
    draw_home = settle_market("DRAW_NO_BET", "HOME", _finished(1, 1))
    assert (draw_home.state, draw_home.detail) == ("VOID", "DRAW_NO_BET_VOID")

    assert settle_market("DRAW_NO_BET", "AWAY", _finished(1, 2)).state == "WON"
    assert settle_market("DRAW_NO_BET", "AWAY", _finished(2, 1)).state == "LOST"
    draw_away = settle_market("DRAW_NO_BET", "AWAY", _finished(0, 0))
    assert (draw_away.state, draw_away.detail) == ("VOID", "DRAW_NO_BET_VOID")


def test_btts_yes_and_no_settlement() -> None:
    assert settle_market("BTTS", "BTTS_YES", _finished(1, 1)).state == "WON"
    assert settle_market("BTTS", "BTTS_YES", _finished(2, 0)).state == "LOST"
    assert settle_market("BTTS", "BTTS_NO", _finished(2, 0)).state == "WON"
    assert settle_market("BTTS", "BTTS_NO", _finished(0, 0)).state == "WON"
    assert settle_market("BTTS", "BTTS_NO", _finished(1, 1)).state == "LOST"


def test_win_either_half_uses_actual_second_half_goals_not_cumulative_ft() -> None:
    # HT 2-0, FT 2-1 => 1H: 2-0 (Home won), 2H: 0-1 (Away won) => BOTH HWEH & AWEH win!
    data = _finished(2, 1, ht_h=2, ht_a=0)
    assert settle_market("WIN_EITHER_HALF", "HOME", data).state == "WON"
    assert settle_market("WIN_EITHER_HALF", "AWAY", data).state == "WON"
    assert settle_market("WIN_BOTH_HALVES", "HOME", data).state == "LOST"
    assert settle_market("SECOND_HALF_RESULT", "AWAY_WIN", data).state == "WON"

    # HT 1-0, FT 1-0 => 1H: 1-0 (Home won), 2H: 0-0 (Draw) => Home won 1H, Away won neither
    one_nil = _finished(1, 0, ht_h=1, ht_a=0)
    assert settle_market("WIN_EITHER_HALF", "HOME", one_nil).state == "WON"
    assert settle_market("WIN_EITHER_HALF", "AWAY", one_nil).state == "LOST"

    # Missing HT score => PENDING with HALF_TIME_SCORE_UNAVAILABLE
    missing_ht = _finished(2, 1)
    pending = settle_market("WIN_EITHER_HALF", "HOME", missing_ht)
    assert (pending.state, pending.blocker) == ("PENDING", "HALF_TIME_SCORE_UNAVAILABLE")


def test_asian_total_and_handicap_push_half_win_and_half_loss() -> None:
    # O2.5,3 == TOTAL_OVER_2_75
    o275_2 = settle_market("TOTAL_GOALS", "TOTAL_OVER_2_75", _finished(1, 1))
    assert (o275_2.state, o275_2.detail) == ("LOST", "LOSS")
    o275_3 = settle_market("TOTAL_GOALS", "TOTAL_OVER_2_75", _finished(2, 1))
    assert (o275_3.state, o275_3.detail, o275_3.stake_return_factor) == ("WON", "HALF_WON", 0.75)
    o275_4 = settle_market("TOTAL_GOALS", "TOTAL_OVER_2_75", _finished(3, 1))
    assert (o275_4.state, o275_4.detail) == ("WON", "WIN")

    # Whole-line push
    push_total = settle_market("TOTAL_GOALS", "TOTAL_OVER_2_0", _finished(1, 1))
    assert (push_total.state, push_total.detail) == ("VOID", "PUSH")

    # Asian handicap -0.25 on draw => HALF_LOST
    ah_half_loss = settle_market("ASIAN_GOAL_HANDICAP", "HOME_-0_25", _finished(1, 1))
    assert (ah_half_loss.state, ah_half_loss.detail) == ("LOST", "HALF_LOST")

    # Asian handicap -1.0 on 1-0 win => PUSH (VOID)
    ah_push = settle_market("ASIAN_GOAL_HANDICAP", "HOME_-1_0", _finished(1, 0))
    assert (ah_push.state, ah_push.detail) == ("VOID", "PUSH")


def test_corners_cards_and_missing_data_blockers() -> None:
    with_stats = _finished(2, 1, hc=6, ac=5, hy=3, ay=2, hr=0, ar=1)
    assert settle_market("CORNERS_TOTAL", "OVER_10_5", with_stats).state == "WON"
    assert settle_market("YELLOW_CARDS", "OVER_4_5", with_stats).state == "WON"
    assert settle_market("RED_CARDS", "YES", with_stats).state == "WON"
    assert settle_market("CARDS_TOTAL", "OVER_5_5", with_stats).state == "WON"

    without_stats = _finished(2, 1)
    c_pending = settle_market("CORNERS_TOTAL", "OVER_10_5", without_stats)
    assert (c_pending.state, c_pending.blocker) == ("PENDING", "STATISTIC_DATA_UNAVAILABLE")

    ev_pending = settle_market("FIRST_TEAM_TO_SCORE", "HOME", without_stats)
    assert (ev_pending.state, ev_pending.blocker) == ("PENDING", "EVENT_DATA_UNAVAILABLE")


@pytest.mark.parametrize("status", ["CANCELLED", "ABANDONED", "AWARDED"])
def test_void_fixture_statuses_void_any_market(status: str) -> None:
    outcome = settle_market(
        "WIN_EITHER_HALF",
        "HOME",
        MatchSettlementData(status, "UNKNOWN", None, None),
    )
    assert (outcome.state, outcome.detail) == ("VOID", "MATCH_VOID")
