"""Independent goals candidate on the goals feature view (V3 M05).

A log-linear Poisson model for each side, driven only by the M03 ``goals`` view:

    log λ_home = μ + h + β1·log(home goals for) + β2·log(away goals against) + β3·Δelo
    log λ_away = μ     + β1·log(away goals for) + β2·log(home goals against) - β3·Δelo

It has no team-identity parameters, so it is independent of the Dixon–Coles Champion,
and it never reads another family's view or prediction. The joint score matrix carries
an explicit tail bucket, so it sums to one, and the 1X2 and goal-market marginals are
derived from the same rates (``GoalForecastPayloadV1``). Missing inputs fall back to the
training means and the prediction is labelled COLD_START. It is fitted on synthetic
data only until the M10_PRE scientific authorization.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize

from football.contracts.source import canonical_json_bytes
from football.forecasting.adapters import goal_forecast_payload
from football.forecasting.contracts import GoalForecastPayloadV1, MatchResultProbabilitiesV1
from football.forecasting.dixon_coles import GoalForecast, _markets, _score_matrix
from football.forecasting.family_views import OBSERVED, FamilyFeatureView

CONTRACT = "goals-candidate-log-linear-poisson-v1"
FAMILY = "goals"
TAIL_START = 10
NATIVE, COLD_START = "NATIVE", "COLD_START"
_OFFSET = 0.25
_INPUTS = (
    "home_goals_for_avg",
    "away_goals_for_avg",
    "home_goals_against_avg",
    "away_goals_against_avg",
)


class GoalsCandidateError(ValueError):
    """The candidate was given inputs outside its contract."""


def _raw(view: FamilyFeatureView) -> tuple[dict[str, float | None], float | None]:
    if view.family != FAMILY:
        raise GoalsCandidateError(f"the goals candidate reads {FAMILY} views only")
    values: dict[str, float | None] = {}
    for name in _INPUTS:
        value = view.features.get(name)
        observed = view.missingness.get(name) == OBSERVED and value is not None
        values[name] = math.log(float(value) + _OFFSET) if observed and value is not None else None
    home, away = view.features.get("home_elo"), view.features.get("away_elo")
    elo_ok = (
        view.missingness.get("home_elo") == OBSERVED
        and view.missingness.get("away_elo") == OBSERVED
        and home is not None
        and away is not None
    )
    elo = (
        (float(home) - float(away)) / 400.0
        if elo_ok and home is not None and away is not None
        else None
    )
    return values, elo


def _design(view: FamilyFeatureView, means: dict[str, float]) -> tuple[np.ndarray, np.ndarray, str]:
    values, elo = _raw(view)
    readiness = (
        NATIVE if elo is not None and all(v is not None for v in values.values()) else COLD_START
    )
    filled = {name: value if value is not None else means[name] for name, value in values.items()}
    delta = elo if elo is not None else 0.0
    # Columns: intercept, home advantage, attack term, defence term, Elo difference.
    home = np.array(
        [1.0, 1.0, filled["home_goals_for_avg"], filled["away_goals_against_avg"], delta]
    )
    away = np.array(
        [1.0, 0.0, filled["away_goals_for_avg"], filled["home_goals_against_avg"], -delta]
    )
    return home, away, readiness


@dataclass(frozen=True, slots=True)
class GoalsPrediction:
    payload: GoalForecastPayloadV1
    readiness: str
    view_sha256: str
    artifact_sha256: str


@dataclass(frozen=True, slots=True)
class GoalsCandidate:
    coefficients: tuple[float, ...]
    input_means: tuple[tuple[str, float], ...]
    training_sha256: str

    @property
    def artifact_sha256(self) -> str:
        return hashlib.sha256(
            canonical_json_bytes(
                {
                    "contract": CONTRACT,
                    "coefficients": list(self.coefficients),
                    "input_means": [list(item) for item in self.input_means],
                    "training_sha256": self.training_sha256,
                }
            )
        ).hexdigest()

    def rates(self, view: FamilyFeatureView) -> tuple[float, float, str]:
        home, away, readiness = _design(view, dict(self.input_means))
        beta = np.array(self.coefficients)
        return float(math.exp(home @ beta)), float(math.exp(away @ beta)), readiness

    def predict(self, view: FamilyFeatureView) -> GoalsPrediction:
        lambda_home, lambda_away, readiness = self.rates(view)
        forecast = GoalForecast(
            lambda_home=lambda_home,
            lambda_away=lambda_away,
            low_score_correlation=0.0,
            score_matrix=_score_matrix(lambda_home, lambda_away, 0.0, TAIL_START),
            markets=_markets(lambda_home, lambda_away, 0.0),
        )
        return GoalsPrediction(
            goal_forecast_payload(forecast),
            readiness,
            str(view.manifest["view_sha256"]),
            self.artifact_sha256,
        )


def fit(
    views: Sequence[FamilyFeatureView],
    scores: Sequence[tuple[int, int]],
    *,
    l2: float = 1.0,
) -> GoalsCandidate:
    """Poisson maximum likelihood over both sides with an L2 penalty on the slopes."""
    if len(views) != len(scores) or not views:
        raise GoalsCandidateError("fitting needs one score per view")
    if any(type(g) is not int or g < 0 for score in scores for g in score):
        raise GoalsCandidateError("scores must be non-negative integers")
    observed: dict[str, list[float]] = {name: [] for name in _INPUTS}
    for view in views:
        for name, value in _raw(view)[0].items():
            if value is not None:
                observed[name].append(value)
    means = {
        name: float(np.mean(values)) if values else math.log(1.35 + _OFFSET)
        for name, values in observed.items()
    }
    rows = [_design(view, means) for view in views]
    x = np.vstack([row[0] for row in rows] + [row[1] for row in rows])
    y = np.array([s[0] for s in scores] + [s[1] for s in scores], dtype=float)
    penalty = np.array([0.0, 0.0, 1.0, 1.0, 1.0])

    def loss(beta: np.ndarray) -> tuple[float, np.ndarray]:
        eta = x @ beta
        rate = np.exp(eta)
        value = float((rate - y * eta).sum() + l2 * (penalty * beta * beta).sum())
        gradient = x.T @ (rate - y) + 2 * l2 * penalty * beta
        return value, gradient

    result = minimize(loss, np.zeros(x.shape[1]), jac=True, method="L-BFGS-B")
    if not result.success:
        raise GoalsCandidateError(f"fit did not converge: {result.message}")
    training = hashlib.sha256(
        canonical_json_bytes(
            [[str(v.manifest["view_sha256"]), list(s)] for v, s in zip(views, scores, strict=True)]
        )
    ).hexdigest()
    return GoalsCandidate(
        tuple(round(float(value), 10) for value in result.x),
        tuple(sorted((name, round(value, 10)) for name, value in means.items())),
        training,
    )


def result_marginals(payload: GoalForecastPayloadV1) -> MatchResultProbabilitiesV1:
    """The 1X2 implied by the joint score matrix (the shared tail cell counts as a draw)."""
    matrix = payload.score_probabilities
    size = len(matrix)
    home = sum(matrix[h][a] for h in range(size) for a in range(size) if h > a)
    away = sum(matrix[h][a] for h in range(size) for a in range(size) if h < a)
    total = sum(sum(row) for row in matrix)
    home, away = home / total, away / total
    return MatchResultProbabilitiesV1(home=home, draw=1.0 - home - away, away=away)
