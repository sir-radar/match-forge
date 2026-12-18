import math
from typing import Any

import pytest
from football.forecasting.market_projection import (
    CENSORED_SPAN,
    ScoreCell,
    ScoreGrid,
    project_score_markets,
    score_markets,
)
from football.forecasting.pitchapi_v3 import _poisson_forecast
from football.forecasting.products import score_products
from hypothesis import given, settings
from hypothesis import strategies as st
from scipy.stats import poisson
from test_derived_goal_products import exact_forecast


def _censored(home_mean: float, away_mean: float) -> tuple[ScoreGrid, dict[str, float]]:
    """The production compact grid: 0–4 exact and a 5+ bucket per side."""
    forecast = _poisson_forecast(home_mean, away_mean)
    labels = forecast.score_matrix.labels
    rows = [
        (h, "AT_LEAST" if labels[h].endswith("+") else "EXACT",
         a, "AT_LEAST" if labels[a].endswith("+") else "EXACT", p)
        for h, row in enumerate(forecast.score_matrix.probabilities)
        for a, p in enumerate(row)
    ]  # fmt: skip
    published = {
        "home": forecast.markets.home_win,
        "draw": forecast.markets.draw,
        "away": forecast.markets.away_win,
        "btts_yes": forecast.markets.both_teams_to_score,
        "home_clean_sheet": forecast.markets.home_clean_sheet,
        "away_clean_sheet": forecast.markets.away_clean_sheet,
    }
    return ScoreGrid.from_buckets(rows), published


def _exact(home_mean: float, away_mean: float, size: int = 40) -> ScoreGrid:
    """A wide exact Poisson grid; its truncated mass is carried as unresolved tail."""
    home = [float(poisson.pmf(n, home_mean)) for n in range(size)]
    away = [float(poisson.pmf(n, away_mean)) for n in range(size)]
    cells = tuple(ScoreCell(h, a, home[h] * away[a]) for h in range(size) for a in range(size))
    tail = max(0.0, 1.0 - math.fsum(cell.probability for cell in cells))
    return ScoreGrid(cells, tail)


def _index(rows: list[dict[str, Any]]) -> dict[tuple[Any, ...], dict[str, Any]]:
    result: dict[tuple[Any, ...], dict[str, Any]] = {}
    for market in rows:
        for selection in market["selections"]:
            key = (
                market["market_id"],
                tuple(sorted(market["parameters"].items())),
                selection["key"],
            )
            assert key not in result, key
            result[key] = selection
    return result


def _p(rows: dict[Any, Any], market: str, selection: str, **parameters: Any) -> dict[str, Any]:
    value: dict[str, Any] = rows[(market, tuple(sorted(parameters.items())), selection)]
    return value


def _settlements(selection: dict[str, Any]) -> dict[str, Any]:
    if "settlements" in selection:
        return dict(selection["settlements"])
    win = selection["bounds"]
    return {"FULL_WIN": win, "FULL_LOSS": {"lower": 1 - win["upper"], "upper": 1 - win["lower"]}}


def _win(selection: dict[str, Any]) -> float:
    assert selection["exact"], selection
    return float(selection["probability"])


@pytest.fixture(scope="module")
def projected() -> dict[Any, Any]:
    grid, published = _censored(1.62, 1.08)
    return _index(project_score_markets(grid, published))


def test_market_keys_are_unique_and_every_selection_has_bounds(projected: dict[Any, Any]) -> None:
    assert projected
    for selection in projected.values():
        bounds = selection["bounds"]
        assert 0 <= bounds["lower"] <= bounds["upper"] <= 1
        if selection["exact"]:
            assert selection["probability"] == pytest.approx(bounds["lower"], abs=1e-12)
        else:
            assert selection["probability"] is None


def test_double_chance_and_draw_no_bet_identities(projected: dict[Any, Any]) -> None:
    home, draw, away = (_win(_p(projected, "RESULT_1X2", key)) for key in ("HOME", "DRAW", "AWAY"))
    assert home + draw + away == pytest.approx(1, abs=1e-12)
    assert _win(_p(projected, "DOUBLE_CHANCE", "HOME_OR_DRAW")) == pytest.approx(
        home + draw, abs=1e-9
    )
    assert _win(_p(projected, "DOUBLE_CHANCE", "AWAY_OR_DRAW")) == pytest.approx(
        away + draw, abs=1e-9
    )
    assert _win(_p(projected, "DOUBLE_CHANCE", "HOME_OR_AWAY")) == pytest.approx(
        home + away, abs=1e-9
    )
    dnb = _p(projected, "DRAW_NO_BET", "HOME")["settlements"]
    assert dnb["PUSH"]["lower"] == pytest.approx(draw, abs=1e-9)
    assert dnb["FULL_WIN"]["lower"] == pytest.approx(home, abs=1e-9)
    assert dnb["FULL_LOSS"]["lower"] == pytest.approx(away, abs=1e-9)
    home_no_bet = _p(projected, "HOME_NO_BET", "AWAY")["settlements"]
    assert home_no_bet["PUSH"]["lower"] == pytest.approx(home, abs=1e-9)


def test_goal_identities_and_complements(projected: dict[Any, Any]) -> None:
    yes, no = (_win(_p(projected, "BTTS", key)) for key in ("YES", "NO"))
    assert yes + no == pytest.approx(1)
    scoring = [
        _win(_p(projected, "SCORING_TEAMS", key))
        for key in ("ONLY_HOME", "ONLY_AWAY", "BOTH", "NEITHER")
    ]
    assert math.fsum(scoring) == pytest.approx(1, abs=1e-12)
    assert scoring[2] == pytest.approx(yes, abs=1e-9)
    home_cs = _win(_p(projected, "CLEAN_SHEET", "YES", team="HOME"))
    away_scores = _win(_p(projected, "TEAM_TO_SCORE", "YES", team="AWAY"))
    assert home_cs + away_scores == pytest.approx(1, abs=1e-9)
    assert _win(_p(projected, "WIN_TO_NIL", "YES", team="HOME")) <= home_cs
    for line in (0.5, 1.5, 2.5, 3.5, 4.5):
        over = _p(projected, "TOTAL_GOALS", "OVER", line=line)
        under = _p(projected, "TOTAL_GOALS", "UNDER", line=line)
        assert _win(over) + _win(under) == pytest.approx(1, abs=1e-9)


def test_correct_score_and_margin_partitions_sum_to_one(projected: dict[Any, Any]) -> None:
    for market, count in (("CORRECT_SCORE", 28), ("WINNING_MARGIN", 9), ("EXACT_TOTAL_GOALS", 8)):
        rows = [value for key, value in projected.items() if key[0] == market]
        assert len(rows) == count
        lower = math.fsum(row["bounds"]["lower"] for row in rows)
        upper = math.fsum(row["bounds"]["upper"] for row in rows)
        assert lower <= 1 + 1e-12 <= upper + 2e-12


def test_censored_bucket_never_becomes_an_exact_score(projected: dict[Any, Any]) -> None:
    # 5+ for either side is never reported as an exact 5-goal score.
    assert not any(key[0] == "CORRECT_SCORE" and "5" in key[2] for key in projected)
    five = _p(projected, "EXACT_TOTAL_GOALS", "5")
    assert not five["exact"]
    assert five["bounds"]["upper"] > five["bounds"]["lower"]
    odd = _p(projected, "ODD_EVEN_GOALS", "ODD")
    assert not odd["exact"]


def test_bounds_contain_the_uncensored_model_value() -> None:
    censored, published = _censored(1.62, 1.08)
    exact = _index(project_score_markets(_exact(1.62, 1.08)))
    projected = _index(project_score_markets(censored, published))
    for key, selection in projected.items():
        truth = exact[key]
        for outcome, bounds in _settlements(selection).items():
            value = _settlements(truth).get(outcome, {"lower": 0.0, "upper": 0.0})
            assert (
                bounds["lower"] - 1e-9 <= value["lower"] <= value["upper"] <= bounds["upper"] + 1e-9
            ), (key, outcome)


def test_joint_probability_is_not_the_product_of_marginals(projected: dict[Any, Any]) -> None:
    home = _win(_p(projected, "RESULT_1X2", "HOME"))
    over = _win(_p(projected, "TOTAL_GOALS", "OVER", line=2.5))
    joint = _p(projected, "RESULT_GOALS", "HOME_OVER", goal_line=2.5)["bounds"]
    assert joint["upper"] <= min(home, over) + 1e-12
    assert abs(joint["lower"] - home * over) > 1e-3
    either = _p(projected, "RESULT_OR_GOALS", "HOME_OVER", goal_line=2.5)["bounds"]
    assert either["lower"] == pytest.approx(home + over - joint["upper"], abs=2e-3)
    assert either["lower"] >= max(home, over) - 1e-12


def test_asian_quarter_line_splits_the_stake() -> None:
    grid, published = _censored(1.4, 1.2)
    rows = _index(project_score_markets(grid, published))
    quarter = _p(rows, "ASIAN_GOAL_HANDICAP", "HOME", home_handicap=-0.25)["settlements"]
    assert set(quarter) == {"FULL_WIN", "HALF_LOSS", "FULL_LOSS"}
    draw = _win(_p(rows, "RESULT_1X2", "DRAW"))
    # The 5+/5+ cell may be a draw, so the half-loss share is an interval around P(draw).
    assert quarter["HALF_LOSS"]["lower"] <= draw <= quarter["HALF_LOSS"]["upper"]
    level = _p(rows, "ASIAN_GOAL_HANDICAP", "HOME", home_handicap=0.0)["settlements"]
    assert level["PUSH"]["lower"] == pytest.approx(draw, abs=1e-9)
    whole = _p(rows, "TOTAL_GOALS", "OVER", line=2.0)["settlements"]
    exact_two = _p(rows, "EXACT_TOTAL_GOALS", "2")["probability"]
    assert whole["PUSH"]["lower"] == pytest.approx(exact_two, abs=1e-12)


def test_matches_score_products_on_exact_grids() -> None:
    """Golden comparison with the existing research projection on an exact grid."""
    size = 11
    home = [float(poisson.pmf(n, 1.3)) for n in range(size)]
    away = [float(poisson.pmf(n, 1.1)) for n in range(size)]
    total = math.fsum(h * a for h in home for a in away)
    matrix = tuple(tuple(h * a / total for a in away) for h in home)
    forecast = exact_forecast(matrix)
    grid = ScoreGrid(
        tuple(ScoreCell(h, a, matrix[h][a]) for h in range(size) for a in range(size)),
        forecast.unresolved_tail_probability,
    )
    research = score_products(
        forecast, goal_lines=(2.5, 2.25), asian_handicaps=(-0.75, 0.5), goal_ranges=((1, 3),)
    )["derived_goals"]
    rows = _index(project_score_markets(grid))
    ours = _p(rows, "ASIAN_GOAL_HANDICAP", "HOME", home_handicap=-0.75)["settlements"]
    theirs = next(x for x in research["asian_handicaps"] if x["home_handicap"] == -0.75)["home"]
    for outcome, bounds in ours.items():
        assert bounds == pytest.approx(theirs["bounds"][outcome], abs=1e-12)
    ours_total = _p(rows, "TOTAL_GOALS", "OVER", line=2.25)["settlements"]
    theirs_total = next(x for x in research["totals"] if x["line"] == 2.25)["total"]["over"]
    for outcome, bounds in ours_total.items():
        assert bounds == pytest.approx(theirs_total["bounds"][outcome], abs=1e-12)
    inside = _p(rows, "GOAL_RANGE", "1_3")["bounds"]
    assert inside == pytest.approx(
        research["goal_ranges"][0]["total"]["bounds"]["INSIDE"], abs=1e-12
    )


def test_contradictory_published_value_is_rejected() -> None:
    grid, published = _censored(1.5, 1.0)
    with pytest.raises(ValueError, match="contradicts"):
        project_score_markets(grid, {**published, "btts_yes": published["btts_yes"] + 0.05})


@pytest.mark.parametrize(
    "cells",
    [
        (ScoreCell(0, 0, 0.5),),
        (ScoreCell(0, 0, float("nan")), ScoreCell(0, 1, 1.0)),
        (ScoreCell(0, 0, 1.2), ScoreCell(0, 1, -0.2)),
        (ScoreCell(0, 0, 0.5), ScoreCell(0, 0, 0.5)),
    ],
)
def test_invalid_grids_are_rejected(cells: tuple[ScoreCell, ...]) -> None:
    with pytest.raises(ValueError):
        ScoreGrid(cells)


def test_degenerate_distribution() -> None:
    rows = _index(project_score_markets(ScoreGrid((ScoreCell(0, 0, 1.0),))))
    assert _win(_p(rows, "CORRECT_SCORE", "0_0")) == 1
    assert _win(_p(rows, "BTTS", "NO")) == 1
    assert _p(rows, "DRAW_NO_BET", "HOME")["settlements"]["PUSH"]["lower"] == 1


def test_enumeration_span_is_exhaustive_for_supported_parameters() -> None:
    # A far wider enumeration cannot reveal any additional reachable outcome.
    import football.forecasting.market_projection as module

    grid = ScoreGrid((ScoreCell(0, 0, 0.5), ScoreCell(5, 5, 0.5, True, True)))
    narrow = project_score_markets(grid)
    original = module.CENSORED_SPAN
    try:
        module.CENSORED_SPAN = original * 4
        wide = project_score_markets(grid)
    finally:
        module.CENSORED_SPAN = original
    assert narrow == wide
    assert CENSORED_SPAN > 2 * module.MAX_GOAL_PARAMETER + 2


def test_parameters_stay_within_the_exhaustive_bound() -> None:
    for market in score_markets():
        for _, value in market.parameters:
            if isinstance(value, (int, float)):
                assert abs(value) <= 10


def _assert_censored_grid_invariants(values: list[float]) -> None:
    total = math.fsum(values)
    cells = []
    for index, value in enumerate(values):
        h, a = divmod(index, 6)
        cells.append(ScoreCell(h, a, value / total, h == 5, a == 5))
    grid = ScoreGrid(tuple(cells), max(0.0, 1 - math.fsum(c.probability for c in cells)))
    for market in project_score_markets(grid):
        for selection in market["selections"]:
            settlements = _settlements(selection)
            assert all(0 <= b["lower"] <= b["upper"] <= 1 + 1e-12 for b in settlements.values())
            assert math.fsum(b["lower"] for b in settlements.values()) <= 1 + 1e-9
            assert math.fsum(b["upper"] for b in settlements.values()) >= 1 - 1e-9


@pytest.mark.parametrize(
    "values",
    [
        [1.0] * 36,
        # Concentrate unequal mass into an exact cell and one- and two-sided open buckets.
        [float({0: 1, 5: 2, 30: 3, 35: 7}.get(index, 0)) for index in range(36)],
    ],
)
def test_fixed_censored_grids_keep_probability_invariants(values: list[float]) -> None:
    _assert_censored_grid_invariants(values)


@pytest.mark.numerical
@settings(max_examples=60, deadline=None)
@given(
    st.lists(st.floats(min_value=0.0, max_value=1.0), min_size=36, max_size=36).filter(
        lambda values: sum(values) > 0.1
    )
)
def test_random_censored_grids_keep_probability_invariants(values: list[float]) -> None:
    _assert_censored_grid_invariants(values)


def test_team_markets_use_their_own_side() -> None:
    grid, published = _censored(1.62, 1.08)
    rows = _index(project_score_markets(grid, published))
    assert _win(_p(rows, "TEAM_TO_SCORE", "NO", team="HOME")) == pytest.approx(math.exp(-1.62))
    assert _win(_p(rows, "TEAM_TO_SCORE", "NO", team="AWAY")) == pytest.approx(math.exp(-1.08))
    assert _win(_p(rows, "TEAM_EXACT_GOALS", "0", team="AWAY")) == pytest.approx(math.exp(-1.08))
    assert _win(_p(rows, "WIN_TO_NIL", "YES", team="AWAY")) == pytest.approx(
        (1 - math.exp(-1.08)) * math.exp(-1.62)
    )


def test_excluded_goals_markets_use_complementary_score_probabilities() -> None:
    grid, published = _censored(1.62, 1.08)
    rows = _index(project_score_markets(grid, published))

    # Total excluded goals: P(NOT_k) = 1 - P(EXACT_k) for 0..4, and 1 - P(total >= 5) for NOT_5_PLUS.
    total_probs = []
    for k in range(5):
        p_not_k = _win(_p(rows, "EXCLUDED_TOTAL_GOALS", f"NOT_{k}"))
        p_exact_k = _win(_p(rows, "EXACT_TOTAL_GOALS", str(k)))
        assert 0.0 <= p_not_k <= 1.0
        assert p_not_k == pytest.approx(1.0 - p_exact_k, abs=1e-9)
        total_probs.append(1.0 - p_not_k)

    p_not_5_plus = _win(_p(rows, "EXCLUDED_TOTAL_GOALS", "NOT_5_PLUS"))
    assert 0.0 <= p_not_5_plus <= 1.0
    assert math.fsum(total_probs) + (1.0 - p_not_5_plus) == pytest.approx(1.0, abs=1e-9)

    # Home and Away excluded goals: P(NOT_k) = 1 - P(TEAM_EXACT_GOALS=k), k in 0..2, and NOT_3_PLUS.
    for market_id, team in (("EXCLUDED_HOME_GOALS", "HOME"), ("EXCLUDED_AWAY_GOALS", "AWAY")):
        bucket_probs = []
        for k in range(3):
            p_not_k = _win(_p(rows, market_id, f"NOT_{k}"))
            p_exact_k = _win(_p(rows, "TEAM_EXACT_GOALS", str(k), team=team))
            assert 0.0 <= p_not_k <= 1.0
            assert p_not_k == pytest.approx(1.0 - p_exact_k, abs=1e-9)
            bucket_probs.append(1.0 - p_not_k)
        p_not_3_plus = _win(_p(rows, market_id, "NOT_3_PLUS"))
        p_3_plus = _win(_p(rows, "TEAM_EXACT_GOALS", "3_PLUS", team=team))
        assert 0.0 <= p_not_3_plus <= 1.0
        assert p_not_3_plus == pytest.approx(1.0 - p_3_plus, abs=1e-9)
        assert math.fsum(bucket_probs) + (1.0 - p_not_3_plus) == pytest.approx(1.0, abs=1e-9)


def test_excluded_goals_projection_matches_settlement_on_deterministic_scorelines() -> None:
    from football.markets.settlement import MatchSettlementData, settle_market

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
    for h, a in scorelines:
        projected_markets = project_score_markets(ScoreGrid((ScoreCell(h, a, 1.0),)))
        data = MatchSettlementData("FINISHED", "REGULATION_90", h, a)
        for market in projected_markets:
            market_id = market["market_id"]
            if market_id not in {
                "EXCLUDED_TOTAL_GOALS",
                "EXCLUDED_HOME_GOALS",
                "EXCLUDED_AWAY_GOALS",
            }:
                continue
            for sel in market["selections"]:
                prob = sel["probability"]
                outcome = settle_market(market_id, sel["key"], data).state
                assert prob in (0.0, 1.0)
                assert outcome == ("WON" if prob == 1.0 else "LOST")
