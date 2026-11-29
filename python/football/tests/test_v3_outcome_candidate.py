"""V3 M04: the independent outcome candidate, fitted on synthetic data only."""

from __future__ import annotations

import math

import numpy as np
import pytest
from football.forecasting.family_views import NO_HISTORY, OBSERVED, FamilyFeatureView
from football.forecasting.outcome_candidate import (
    COLD_START,
    NATIVE,
    OUTCOMES,
    OutcomeCandidateError,
    fit,
)
from scipy.special import expit

TRUE_BETA = np.array([1.2, 0.5, -0.4])
TRUE_THRESHOLDS = (-0.8, 0.4)


def _view(
    elo: float,
    gf: float,
    ga: float,
    *,
    family: str = "match_outcome",
    elo_state: str = OBSERVED,
    n: int = 0,
) -> FamilyFeatureView:
    features = {
        "home_elo": 1500 + elo * 200,
        "away_elo": 1500 - elo * 200,
        "home_goals_for_avg": 1.4 + gf / 2,
        "away_goals_for_avg": 1.4 - gf / 2,
        "home_goals_against_avg": 1.2 + ga / 2,
        "away_goals_against_avg": 1.2 - ga / 2,
    }
    missing = {key: OBSERVED for key in features} | {"home_elo": elo_state, "away_elo": elo_state}
    return FamilyFeatureView(family, features, missing, {"view_sha256": f"{n:064x}"})


def _synthetic(count: int, seed: int) -> tuple[list[FamilyFeatureView], list[str]]:
    rng = np.random.default_rng(seed)
    views, outcomes = [], []
    for n in range(count):
        x = rng.normal(0, 1, 3)
        eta = x @ TRUE_BETA
        p_away = expit(TRUE_THRESHOLDS[0] - eta)
        p_home = 1 - expit(TRUE_THRESHOLDS[1] - eta)
        u = rng.random()
        outcomes.append("AWAY" if u < p_away else ("HOME" if u > 1 - p_home else "DRAW"))
        views.append(_view(*x, n=n))
    return views, outcomes


def test_fit_recovers_a_known_ordered_logit_and_predicts_normalized_1x2() -> None:
    views, outcomes = _synthetic(6000, seed=7)
    model = fit(views, outcomes, l2=0.01)
    assert np.allclose(model.coefficients, TRUE_BETA, atol=0.12)
    assert np.allclose(model.thresholds, TRUE_THRESHOLDS, atol=0.12)
    prediction = model.predict(_view(1.0, 0.5, -0.5))
    p = prediction.probabilities
    assert math.isclose(p.home + p.draw + p.away, 1.0, abs_tol=1e-12)
    assert p.home > p.away and prediction.readiness == NATIVE
    # Same training views and outcomes give the same artifact.
    assert fit(views, outcomes, l2=0.01).artifact_sha256 == model.artifact_sha256


def test_cold_start_is_declared_and_falls_back_to_base_rates() -> None:
    views, outcomes = _synthetic(2000, seed=3)
    model = fit(views, outcomes)
    cold = model.predict(_view(2.0, 0.0, 0.0, elo_state=NO_HISTORY))
    assert cold.readiness == COLD_START
    base = model.predict(_view(0.0, 0.0, 0.0))
    away = float(expit(model.thresholds[0]))
    assert math.isclose(base.probabilities.away, away, rel_tol=1e-9)
    assert cold.probabilities == base.probabilities  # missing inputs contribute nothing


def test_the_candidate_reads_outcome_views_only_and_valid_labels() -> None:
    views, outcomes = _synthetic(50, seed=1)
    model = fit(views, outcomes)
    with pytest.raises(OutcomeCandidateError, match="match_outcome views only"):
        model.predict(_view(0, 0, 0, family="goals"))
    with pytest.raises(OutcomeCandidateError, match="one of"):
        fit(views[:1], ["WIN"])
    assert set(outcomes) <= set(OUTCOMES)
