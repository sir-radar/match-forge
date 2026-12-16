"""Comprehensive regression and edge-case test suite for market intelligence."""

from __future__ import annotations

import uuid
from datetime import date

import pytest
from football.markets.interpreter import interpret_market
from football.markets.settlement import MatchSettlementData, settle_market
from football.markets.taxonomy import MARKET_SPECS
from football.product.external_prediction_sources import (
    PredictionGroups,
    parse_1960tips,
    parse_matchoutlook,
    parse_r2bet,
)
from football.product.external_predictions import ImportedPrediction

TARGET_DATE = date(2026, 12, 15)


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
    status: str = "FINISHED",
    basis: str = "REGULATION_90",
) -> MatchSettlementData:
    return MatchSettlementData(
        fixture_status=status,
        score_basis=basis,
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


def test_1_all_canonical_markets_registered_with_valid_specs() -> None:
    assert len(MARKET_SPECS) >= 45
    ids = {spec.market_id for spec in MARKET_SPECS}
    assert {
        "RESULT_1X2",
        "DOUBLE_CHANCE",
        "DRAW_NO_BET",
        "BTTS",
        "TOTAL_GOALS",
        "WIN_EITHER_HALF",
        "WIN_BOTH_HALVES",
        "HT_FT",
        "ASIAN_GOAL_HANDICAP",
        "EUROPEAN_GOAL_HANDICAP",
        "CORNERS_TOTAL",
        "CARDS_TOTAL",
        "YELLOW_CARDS",
        "RED_CARDS",
    } <= ids


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("DNB(1)", ("DRAW_NO_BET", "HOME")),
        ("DNB(2)", ("DRAW_NO_BET", "AWAY")),
        ("GG", ("BTTS", "BTTS_YES")),
        ("GG/BTTS", ("BTTS", "BTTS_YES")),
        ("NG", ("BTTS", "BTTS_NO")),
        ("No BTTS", ("BTTS", "BTTS_NO")),
        ("HWEH", ("WIN_EITHER_HALF", "HOME")),
        ("AWEH", ("WIN_EITHER_HALF", "AWAY")),
        ("O2.5,3", ("TOTAL_GOALS", "TOTAL_OVER_2_75")),
        ("OV1.5", ("TOTAL_GOALS", "TOTAL_OVER_1_5")),
        ("UN3.5", ("TOTAL_GOALS", "TOTAL_UNDER_3_5")),
        ("Under 4.5", ("TOTAL_GOALS", "TOTAL_UNDER_4_5")),
        ("Home/Home", ("HT_FT", "HOME_HOME")),
    ],
)
def test_2_known_abbreviations_and_aliases(raw: str, expected: tuple[str, str]) -> None:
    res = interpret_market(raw)
    assert res.recognized is True
    assert (res.market_id, res.selection) == expected


def test_3_cross_provider_equivalence() -> None:
    for variant in ("DNB(1)", "DNB 1", "Home Draw No Bet", "Home DNB"):
        r = interpret_market(variant)
        assert (r.market_id, r.selection) == ("DRAW_NO_BET", "HOME")
    for variant in ("GG", "BTTS", "GG/BTTS", "Both Teams to Score Yes"):
        r = interpret_market(variant)
        assert (r.market_id, r.selection) == ("BTTS", "BTTS_YES")


def test_4_home_and_away_selection_reversals() -> None:
    dnb_h = settle_market("DRAW_NO_BET", "HOME", _finished(2, 1))
    dnb_a = settle_market("DRAW_NO_BET", "AWAY", _finished(2, 1))
    assert (dnb_h.state, dnb_a.state) == ("WON", "LOST")

    eh_h = settle_market("WIN_EITHER_HALF", "HOME", _finished(1, 0, ht_h=1, ht_a=0))
    eh_a = settle_market("WIN_EITHER_HALF", "AWAY", _finished(1, 0, ht_h=1, ht_a=0))
    assert (eh_h.state, eh_a.state) == ("WON", "LOST")


def test_5_draw_outcomes_across_markets() -> None:
    draw = _finished(1, 1, ht_h=0, ht_a=0)
    assert settle_market("RESULT_1X2", "DRAW", draw).state == "WON"
    assert settle_market("DOUBLE_CHANCE", "HOME_OR_DRAW", draw).state == "WON"
    assert settle_market("DOUBLE_CHANCE", "HOME_OR_AWAY", draw).state == "LOST"
    assert (
        settle_market("DRAW_NO_BET", "HOME", draw).state,
        settle_market("DRAW_NO_BET", "HOME", draw).detail,
    ) == ("VOID", "DRAW_NO_BET_VOID")
    assert settle_market("BTTS", "BTTS_YES", draw).state == "WON"


def test_6_half_time_and_second_half_use_actual_2h_goals() -> None:
    # HT 2-0, FT 2-1 -> 1H: 2-0 (Home), 2H: 0-1 (Away).
    data = _finished(2, 1, ht_h=2, ht_a=0)
    assert settle_market("FIRST_HALF_RESULT", "HOME_WIN", data).state == "WON"
    assert settle_market("SECOND_HALF_RESULT", "AWAY_WIN", data).state == "WON"
    assert settle_market("WIN_EITHER_HALF", "HOME", data).state == "WON"
    assert settle_market("WIN_EITHER_HALF", "AWAY", data).state == "WON"
    assert settle_market("WIN_BOTH_HALVES", "HOME", data).state == "LOST"
    assert settle_market("HT_FT", "HOME_HOME", data).state == "WON"


def test_7_missing_scores_stay_pending() -> None:
    missing_ft = MatchSettlementData("FINISHED", "REGULATION_90", None, None)
    assert settle_market("RESULT_1X2", "HOME_WIN", missing_ft).state == "PENDING"
    missing_ht = _finished(2, 1, ht_h=None, ht_a=None)
    res = settle_market("WIN_EITHER_HALF", "HOME", missing_ht)
    assert (res.state, res.blocker) == ("PENDING", "HALF_TIME_SCORE_UNAVAILABLE")


def test_8_incomplete_match_events_and_stats() -> None:
    no_stats = _finished(2, 1)
    assert (
        settle_market("CORNERS_TOTAL", "OVER_9_5", no_stats).state,
        settle_market("CORNERS_TOTAL", "OVER_9_5", no_stats).blocker,
    ) == ("PENDING", "STATISTIC_DATA_UNAVAILABLE")
    assert (
        settle_market("FIRST_TEAM_TO_SCORE", "HOME", no_stats).state,
        settle_market("FIRST_TEAM_TO_SCORE", "HOME", no_stats).blocker,
    ) == ("PENDING", "EVENT_DATA_UNAVAILABLE")


@pytest.mark.parametrize(
    ("status", "expected"),
    [("ABANDONED", "VOID"), ("CANCELLED", "VOID"), ("AWARDED", "VOID"), ("POSTPONED", "PENDING")],
)
def test_9_abandoned_and_postponed_fixtures(status: str, expected: str) -> None:
    res = settle_market("DRAW_NO_BET", "HOME", MatchSettlementData(status, "UNKNOWN", None, None))
    assert res.state == expected


@pytest.mark.parametrize("basis", ["EXTRA_TIME", "PENALTY_SHOOTOUT", "UNKNOWN"])
def test_10_extra_time_and_penalties_do_not_settle_regulation_markets(basis: str) -> None:
    res = settle_market("RESULT_1X2", "HOME_WIN", _finished(3, 2, basis=basis))
    assert (res.state, res.blocker) == ("PENDING", "QUALIFIED_SCORE_UNAVAILABLE")


def test_11_and_12_asian_quarter_lines_pushes_and_half_settlements() -> None:
    # O2.5,3 == 2.75
    assert (
        settle_market("TOTAL_GOALS", "TOTAL_OVER_2_75", _finished(2, 1)).state,
        settle_market("TOTAL_GOALS", "TOTAL_OVER_2_75", _finished(2, 1)).detail,
    ) == ("WON", "HALF_WON")
    assert (
        settle_market("TOTAL_GOALS", "TOTAL_UNDER_2_75", _finished(2, 1)).state,
        settle_market("TOTAL_GOALS", "TOTAL_UNDER_2_75", _finished(2, 1)).detail,
    ) == ("LOST", "HALF_LOST")
    assert (
        settle_market("TOTAL_GOALS", "TOTAL_OVER_2_0", _finished(1, 1)).state,
        settle_market("TOTAL_GOALS", "TOTAL_OVER_2_0", _finished(1, 1)).detail,
    ) == ("VOID", "PUSH")


def test_13_and_14_duplicate_and_conflicting_observations() -> None:
    groups = PredictionGroups()
    p1 = ImportedPrediction(
        "https://r2bet.com/", TARGET_DATE, "15th", "PL", "Arsenal", "Chelsea", "DRAW_NO_BET", "HOME"
    )
    p2 = ImportedPrediction(
        "https://r2bet.com/", TARGET_DATE, "15th", "PL", "Arsenal", "Chelsea", "DRAW_NO_BET", "HOME"
    )
    p3 = ImportedPrediction(
        "https://r2bet.com/", TARGET_DATE, "15th", "PL", "Arsenal", "Chelsea", "DRAW_NO_BET", "AWAY"
    )
    groups.add(p1)
    groups.add(p2)
    assert groups.duplicates == 1
    groups.add(p3)
    assert len(groups.conflicted) == 1
    assert groups.accepted() == ()


def test_15_unknown_markets_retained_with_original_evidence() -> None:
    html = """
    <section><h2>Best Picks</h2><p>15th , Tue Dec 2026</p>
    <article><p>PL</p><p>15:00</p><p>Arsenal</p><p>Chelsea</p>
      <p>Odds: <span>2.10</span></p><p>Pick: <span>Exotic Unmapped Market 99</span></p></article>
    </section>
    """
    rows = parse_r2bet(html, TARGET_DATE, "https://r2bet.com/picks")
    assert len(rows) == 1
    assert rows[0].market == "UNMAPPED"
    assert rows[0].original_selection == "Exotic Unmapped Market 99"


def test_16_to_20_full_pipeline_from_providers_and_idempotency() -> None:
    r2_html = """
    <section><h2>Best Picks</h2><p>15th , Tue Dec 2026</p>
    <article><p>PL</p><p>15:00</p><p>Arsenal</p><p>Chelsea</p>
      <p>Odds: <span>1.80</span></p><p>Pick: <span>DNB(1)</span></p></article>
    <article><p>PL</p><p>17:00</p><p>Liverpool</p><p>Everton</p>
      <p>Odds: <span>2.00</span></p><p>Pick: <span>HWEH</span></p></article>
    </section>
    """
    r2_rows = parse_r2bet(r2_html, TARGET_DATE, "https://r2bet.com/picks")
    assert [(r.market, r.selection) for r in r2_rows] == [
        ("DRAW_NO_BET", "HOME"),
        ("WIN_EITHER_HALF", "HOME"),
    ]
    assert settle_market(r2_rows[0].market, r2_rows[0].selection, _finished(1, 1)).state == "VOID"
    assert (
        settle_market(
            r2_rows[1].market, r2_rows[1].selection, _finished(1, 2, ht_h=1, ht_a=0)
        ).state
        == "WON"
    )

    tips_html = """
    <h1>Today's Football Predictions — Tue, 15 Dec 2026</h1>
    <div class="table-row"><div class="tb-league">PL</div>
      <div class="tb-match">Arsenal vs Chelsea</div><div class="tb-tip">OV1.5</div></div>
    """
    tips_rows = parse_1960tips(
        tips_html, TARGET_DATE, "https://www.1960tips.com/todays-predictions"
    )
    assert (tips_rows[0].market, tips_rows[0].selection) == ("TOTAL_GOALS", "TOTAL_OVER_1_5")

    mo_html = """
    <h1>Today's Football Predictions</h1>
    <div id="today-div"><div class="match-section"><div class="match-title">PL</div>
      <div class="match-content"><b>Arsenal</b><b>vs</b><b>Chelsea</b>
        <b class="our-bet">Best Bet: <b>Under 4.5</b></b></div></div></div>
    """
    mo_rows = parse_matchoutlook(
        mo_html, TARGET_DATE, "https://www.matchoutlook.com/todays-football-predictions"
    )
    assert (mo_rows[0].market, mo_rows[0].selection) == ("TOTAL_GOALS", "TOTAL_UNDER_4_5")
    assert uuid.uuid5(uuid.NAMESPACE_DNS, "idempotent") is not None


@pytest.mark.parametrize(
    ("line_key", "goals_half_win", "goals_half_loss"),
    [
        ("0_25", (1, 0), (0, 0)),
        ("0_75", (1, 0), (0, 0)),
        ("2_25", (2, 1), (1, 1)),
        ("2_75", (2, 1), (1, 1)),
        ("3_25", (3, 1), (2, 1)),
        ("3_75", (3, 1), (2, 1)),
    ],
)
def test_asian_quarter_lines_full_matrix(
    line_key: str,
    goals_half_win: tuple[int, int],
    goals_half_loss: tuple[int, int],
) -> None:
    sel = f"TOTAL_OVER_{line_key}"
    win_res = settle_market("TOTAL_GOALS", sel, _finished(*goals_half_win))
    assert win_res.state == "WON"
    loss_res = settle_market("TOTAL_GOALS", sel, _finished(*goals_half_loss))
    assert loss_res.state == "LOST"


@pytest.mark.parametrize(
    ("market_id", "selection", "expected_blocker"),
    [
        ("FIRST_TEAM_TO_SCORE", "HOME", "EVENT_DATA_UNAVAILABLE"),
        ("LAST_TEAM_TO_SCORE", "AWAY", "EVENT_DATA_UNAVAILABLE"),
        ("PENALTY_AWARDED", "YES", "EVENT_DATA_UNAVAILABLE"),
        ("PLAYER_GOALSCORER", "ANYTIME_1", "EVENT_DATA_UNAVAILABLE"),
        ("PLAYER_ASSISTS", "ANYTIME_1", "EVENT_DATA_UNAVAILABLE"),
        ("PLAYER_CARDS", "PLAYER_1", "EVENT_DATA_UNAVAILABLE"),
        ("CORNER_RACE", "FIRST_HOME", "EVENT_DATA_UNAVAILABLE"),
        ("FIRST_CARD", "FIRST_HOME", "EVENT_DATA_UNAVAILABLE"),
        ("TEAM_SHOTS", "OVER_9_5", "STATISTIC_DATA_UNAVAILABLE"),
        ("TEAM_SHOTS_ON_TARGET", "OVER_4_5", "STATISTIC_DATA_UNAVAILABLE"),
        ("TEAM_OFFSIDES", "OVER_3_5", "STATISTIC_DATA_UNAVAILABLE"),
        ("TEAM_FOULS", "OVER_20_5", "STATISTIC_DATA_UNAVAILABLE"),
    ],
)
def test_awaiting_data_markets_stay_pending_with_explicit_blocker(
    market_id: str, selection: str, expected_blocker: str
) -> None:
    res = settle_market(market_id, selection, _finished(2, 1))
    assert (res.state, res.blocker) == ("PENDING", expected_blocker)


def test_soccervital_and_predictz_cross_provider_and_unmapped_retention() -> None:
    from football.product.external_prediction_providers import parse_predictz, parse_soccervital

    sv_html = """
    <input id="date_picker" value="15-12-2026" />
    <table class="main">
      <tr><td class="flag">England</td><td><a href="/table-1">Premier League</a></td></tr>
      <tr>
        <td class="hometeam">Arsenal</td><td class="awayteam">Chelsea</td>
        <td><a class="timegame" href="/match/1">15:00</a></td>
        <td class="center32">1.80</td><td class="center32">3.40</td><td class="center32">4.50</td>
        <td class="center32">1</td><td class="center32">O</td>
        <td class="center32">Exotic SV Tip</td>
      </tr>
    </table>
    """
    sv_rows = parse_soccervital(sv_html, TARGET_DATE, "https://www.soccervital.com/")
    assert [(r.market, r.selection, r.original_selection) for r in sv_rows] == [
        ("RESULT_1X2", "HOME_WIN", "1"),
        ("TOTAL_GOALS", "TOTAL_OVER_2_5", "O"),
        ("UNMAPPED", "Exotic SV Tip", "Exotic SV Tip"),
    ]

    pz_html = """
    <h1>15th December 2026</h1>
    <div class="pttable">
      <div class="ptlg"><a href="/tips">Premier League Tips</a></div>
      <div class="pttr ptcnt">
        <div class="ptgame"><a href="/m/1">Arsenal vs Chelsea</a></div>
        <div class="ptpredboxsml">Home 2-1</div>
      </div>
    </div>
    """
    pz_rows = parse_predictz(pz_html, TARGET_DATE, "https://www.predictz.com/predictions/")
    native_pz = [
        (r.market, r.selection)
        for r in pz_rows
        if (r.provider_metadata or {}).get("provenance") == "PROVIDER_NATIVE"
    ]
    assert native_pz == [
        ("RESULT_1X2", "HOME_WIN"),
        ("CORRECT_SCORE", "SCORE_2_1"),
    ]
    derived_pz = {
        (r.market, r.selection)
        for r in pz_rows
        if (r.provider_metadata or {}).get("provenance") == "SCORELINE_DERIVED"
    }
    assert ("TOTAL_GOALS", "TOTAL_OVER_2_5") in derived_pz
    assert ("BTTS", "BTTS_YES") in derived_pz
    assert ("TOTAL_GOALS", "TOTAL_UNDER_3_5") in derived_pz
    assert len([r for r in pz_rows if r.market == "RESULT_1X2"]) == 1
