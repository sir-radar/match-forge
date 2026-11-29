"""Independent 1X2 outcome candidate on the match_outcome feature view (V3 M04).

An ordered logit (away < draw < home) on the view's Elo and goal-form differences.
It reads only a ``match_outcome`` FamilyFeatureView (M03), never another family's
view or prediction, and always returns normalized MatchResultProbabilitiesV1.

Readiness is declared per prediction: NATIVE when every input is observed, and
COLD_START otherwise, when missing inputs contribute nothing and the probabilities
fall back toward the fitted base rates. Until the M10_PRE scientific authorization
it is fitted on synthetic data only; fitting never touches protected outcomes.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit

from football.contracts.source import canonical_json_bytes
from football.forecasting.contracts import MatchResultProbabilitiesV1
from football.forecasting.family_views import OBSERVED, FamilyFeatureView

CONTRACT = "outcome-candidate-ordered-logit-v1"
FAMILY = "match_outcome"
OUTCOMES = ("AWAY", "DRAW", "HOME")
NATIVE, COLD_START = "NATIVE", "COLD_START"


class OutcomeCandidateError(ValueError):
    """The candidate was given inputs outside its contract."""


def _inputs(view: FamilyFeatureView) -> tuple[np.ndarray, str]:
    if view.family != FAMILY:
        raise OutcomeCandidateError(f"the outcome candidate reads {FAMILY} views only")
    terms = (
        (("home_elo", "away_elo"), 400.0),
        (("home_goals_for_avg", "away_goals_for_avg"), 1.0),
        (("home_goals_against_avg", "away_goals_against_avg"), 1.0),
    )
    values, ready = [], NATIVE
    for (home, away), scale in terms:
        left, right = view.features.get(home), view.features.get(away)
        observed = view.missingness.get(home) == OBSERVED and view.missingness.get(away) == OBSERVED
        if observed and left is not None and right is not None:
            values.append((float(left) - float(right)) / scale)
        else:
            values.append(0.0)
            ready = COLD_START
    return np.array(values), ready


@dataclass(frozen=True, slots=True)
class OutcomePrediction:
    probabilities: MatchResultProbabilitiesV1
    readiness: str
    view_sha256: str
    artifact_sha256: str


@dataclass(frozen=True, slots=True)
class OutcomeCandidate:
    coefficients: tuple[float, ...]
    thresholds: tuple[float, float]
    training_sha256: str

    @property
    def artifact_sha256(self) -> str:
        return hashlib.sha256(
            canonical_json_bytes(
                {
                    "contract": CONTRACT,
                    "coefficients": list(self.coefficients),
                    "thresholds": list(self.thresholds),
                    "training_sha256": self.training_sha256,
                }
            )
        ).hexdigest()

    def predict(self, view: FamilyFeatureView) -> OutcomePrediction:
        x, readiness = _inputs(view)
        away, home = _probabilities(np.array(self.coefficients), self.thresholds, x[None, :])
        p_away, p_home = float(away[0]), float(home[0])
        p_draw = 1.0 - p_away - p_home
        return OutcomePrediction(
            MatchResultProbabilitiesV1(home=p_home, draw=p_draw, away=p_away),
            readiness,
            str(view.manifest["view_sha256"]),
            self.artifact_sha256,
        )


def _probabilities(
    beta: np.ndarray, thresholds: tuple[float, float], x: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    eta = x @ beta
    away = expit(thresholds[0] - eta)
    not_home = expit(thresholds[1] - eta)
    return away, 1.0 - not_home


def fit(
    views: Sequence[FamilyFeatureView],
    outcomes: Sequence[str],
    *,
    l2: float = 1.0,
) -> OutcomeCandidate:
    """Maximum-likelihood ordered logit with an L2 penalty on the coefficients."""
    if len(views) != len(outcomes) or not views:
        raise OutcomeCandidateError("fitting needs one outcome per view")
    if any(outcome not in OUTCOMES for outcome in outcomes):
        raise OutcomeCandidateError(f"outcomes must be one of {OUTCOMES}")
    x = np.vstack([_inputs(view)[0] for view in views])
    y = np.array([OUTCOMES.index(outcome) for outcome in outcomes])
    k = x.shape[1]

    def loss(params: np.ndarray) -> float:
        beta, t1, gap = params[:k], float(params[k]), float(params[k + 1])
        away, home = _probabilities(beta, (t1, t1 + math.exp(gap)), x)
        draw = 1.0 - away - home
        chosen = np.choose(y, (away, draw, home))
        return float(-np.log(np.clip(chosen, 1e-12, None)).sum() + l2 * (beta @ beta))

    result = minimize(loss, np.zeros(k + 2), method="L-BFGS-B")
    if not result.success:
        raise OutcomeCandidateError(f"fit did not converge: {result.message}")
    beta, t1, gap = result.x[:k], float(result.x[k]), float(result.x[k + 1])
    training = hashlib.sha256(
        canonical_json_bytes(
            [
                [str(view.manifest["view_sha256"]), outcome]
                for view, outcome in zip(views, outcomes, strict=True)
            ]
        )
    ).hexdigest()
    return OutcomeCandidate(
        tuple(round(float(value), 10) for value in beta),
        (round(t1, 10), round(t1 + math.exp(gap), 10)),
        training,
    )
