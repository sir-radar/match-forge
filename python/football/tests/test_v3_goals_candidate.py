"""V3 M05: the independent goals candidate, fitted on synthetic data only."""

from __future__ import annotations

import math
from collections.abc import Mapping

import numpy as np
import pytest
from football.forecasting.family_views import NO_HISTORY, OBSERVED, FamilyFeatureView
from football.forecasting.goals_candidate import (
    COLD_START,
    NATIVE,
    GoalsCandidateError,
    fit,
    result_marginals,
)
from scipy.stats import skellam

TRUE_BETA = np.array([0.1, 0.25, 0.6, 0.4, 0.3])
NAMES = (
    "home_goals_for_avg",
    "away_goals_for_avg",
    "home_goals_against_avg",
    "away_goals_against_avg",
)


def _view(
    values: Mapping[str, float | int | None],
    *,
    family: str = "goals",
    state: str = OBSERVED,
    n: int = 0,
) -> FamilyFeatureView:
    missing = {name: OBSERVED for name in values} | {"home_goals_for_avg": state}
    return FamilyFeatureView(family, values, missing, {"view_sha256": f"{n:064x}"})


def _synthetic(count: int, seed: int) -> tuple[list[FamilyFeatureView], list[tuple[int, int]]]:
    rng = np.random.default_rng(seed)
    views, scores = [], []
    for n in range(count):
        averages = {name: float(rng.gamma(6.0, 0.23)) for name in NAMES}
        diff = float(rng.normal(0, 0.5))
        values = averages | {"home_elo": 1500 + diff * 200, "away_elo": 1500 - diff * 200}
        logs = {name: math.log(value + 0.25) for name, value in averages.items()}
        home = np.array([1, 1, logs["home_goals_for_avg"], logs["away_goals_against_avg"], diff])
        away = np.array([1, 0, logs["away_goals_for_avg"], logs["home_goals_against_avg"], -diff])
        scores.append(
            (
                int(rng.poisson(math.exp(home @ TRUE_BETA))),
                int(rng.poisson(math.exp(away @ TRUE_BETA))),
            )
        )
        views.append(_view(values, n=n))
    return views, scores


def test_fit_recovers_rates_and_the_joint_score_is_coherent() -> None:
    views, scores = _synthetic(8000, seed=11)
    model = fit(views, scores, l2=0.01)
    assert np.allclose(model.coefficients, TRUE_BETA, atol=0.08)
    prediction = model.predict(views[0])
    payload = prediction.payload
    matrix = np.array(payload.score_probabilities)
    assert prediction.readiness == NATIVE
    assert math.isclose(matrix.sum(), 1.0, abs_tol=1e-9)  # the tail bucket closes the matrix
    inner = matrix
    lam_h, lam_a, _ = model.rates(views[0])
    marginals = result_marginals(payload)
    assert math.isclose(marginals.home, float(skellam.sf(0, lam_h, lam_a)), abs_tol=1e-6)
    assert math.isclose(marginals.away, float(skellam.cdf(-1, lam_h, lam_a)), abs_tol=1e-6)
    assert math.isclose(marginals.home + marginals.draw + marginals.away, 1.0, abs_tol=1e-12)
    under_2_5 = sum(inner[h, a] for h in range(3) for a in range(3 - h))
    assert math.isclose(1.0 - under_2_5, payload.over_2_5, abs_tol=1e-6)
    assert math.isclose(payload.home_clean_sheet, math.exp(-lam_a), rel_tol=1e-9)
    assert fit(views, scores, l2=0.01).artifact_sha256 == model.artifact_sha256


def test_cold_start_uses_training_means_and_is_declared() -> None:
    views, scores = _synthetic(1000, seed=5)
    model = fit(views, scores)
    values = dict(views[0].features)
    cold = model.predict(_view(values, state=NO_HISTORY))
    assert cold.readiness == COLD_START
    means = dict(model.input_means)
    filled = values | {"home_goals_for_avg": math.exp(means["home_goals_for_avg"]) - 0.25}
    assert math.isclose(
        model.rates(_view(filled))[0], model.rates(_view(values, state=NO_HISTORY))[0], rel_tol=1e-9
    )


def test_the_candidate_reads_goals_views_only() -> None:
    views, scores = _synthetic(50, seed=2)
    model = fit(views, scores)
    with pytest.raises(GoalsCandidateError, match="goals views only"):
        model.predict(_view(dict(views[0].features), family="match_outcome"))
    with pytest.raises(GoalsCandidateError, match="non-negative"):
        fit(views[:1], [(-1, 0)])
