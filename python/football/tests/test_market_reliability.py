"""Market reliability scores only exact selections and never repairs bad records."""

import math
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any

from football.forecasting.pitchapi_v3 import _poisson_forecast
from football.product.public_analytics import (
    MINIMUM_RELIABILITY_SAMPLE,
    PerformanceObservation,
    ScoreCell,
    market_reliability,
)

KICKOFF = datetime(2026, 10, 1, 15, tzinfo=UTC)


def _observation(
    index: int, home_mean: float, away_mean: float, score: tuple[int, int]
) -> PerformanceObservation:
    forecast = _poisson_forecast(home_mean, away_mean)
    labels = forecast.score_matrix.labels
    cells = tuple(
        ScoreCell(h, a, p, "AT_LEAST" if labels[h].endswith("+") else "EXACT",
                  "AT_LEAST" if labels[a].endswith("+") else "EXACT")
        for h, row in enumerate(forecast.score_matrix.probabilities)
        for a, p in enumerate(row)
    )  # fmt: skip
    probabilities = {
        "home": forecast.markets.home_win,
        "draw": forecast.markets.draw,
        "away": forecast.markets.away_win,
        "btts_yes": forecast.markets.both_teams_to_score,
        "home_clean_sheet": forecast.markets.home_clean_sheet,
        "away_clean_sheet": forecast.markets.away_clean_sheet,
        "total_over_2_5": forecast.markets.over_2_5,
    }
    kickoff = KICKOFF + timedelta(days=index)
    return PerformanceObservation(
        MappingProxyType(probabilities), cells, score[0], score[1],
        kickoff, kickoff - timedelta(hours=2), kickoff + timedelta(hours=2),
    )  # fmt: skip


def _row(report: dict[str, Any], market: str, selection: str, **parameters: object) -> Any:
    return next(
        row
        for row in report["selections"]
        if (row["market_id"], row["selection"], row["parameters"])
        == (market, selection, parameters)
    )


def test_observed_rates_match_settled_scores() -> None:
    scores = [(2, 1), (0, 0), (1, 3), (1, 1)] * 20
    records = tuple(_observation(i, 1.4, 1.1, score) for i, score in enumerate(scores))
    report = market_reliability("competition", records)
    home = _row(report, "RESULT_1X2", "HOME")
    assert home["matches"] == len(records)
    assert home["observed_rate"] == 0.25
    assert math.isclose(home["mean_probability"], records[0].probabilities["home"])
    assert sum(item["matches"] for item in home["bins"]) == home["matches"]
    over = _row(report, "TOTAL_GOALS", "OVER", line=2.5)
    assert over["observed_rate"] == 0.5
    double = _row(report, "DOUBLE_CHANCE", "HOME_OR_DRAW")
    assert double["observed_rate"] == 0.75
    brier = sum((records[0].probabilities["btts_yes"] - o) ** 2 for o in (1, 0, 1, 1)) / 4
    assert math.isclose(_row(report, "BTTS", "YES")["brier"], brier)
    assert "correlated" in report["dependence"]


def test_small_samples_are_flagged_and_inconsistent_records_are_excluded() -> None:
    good = tuple(_observation(i, 1.3, 1.2, (1, 0)) for i in range(MINIMUM_RELIABILITY_SAMPLE - 1))
    bad = _observation(99, 1.3, 1.2, (1, 0))
    broken = PerformanceObservation(
        MappingProxyType({**bad.probabilities, "home": 0.99, "draw": 0.005, "away": 0.005}),
        bad.scores, 1, 0, bad.kickoff_at, bad.knowledge_cutoff, bad.outcome_known_at,
    )  # fmt: skip
    report = market_reliability("competition", (*good, broken))
    assert report["inconsistent_forecasts"] == 1
    home = _row(report, "RESULT_1X2", "HOME")
    assert home["matches"] == len(good)
    assert home["sample"] == "INSUFFICIENT"


def test_no_records_gives_empty_rows() -> None:
    report = market_reliability("competition", ())
    assert all(row["matches"] == 0 and row["observed_rate"] is None for row in report["selections"])
