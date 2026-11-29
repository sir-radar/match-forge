"""Read-only disagreement check between independent families (V3 M06).

The outcome candidate (M04) and the goals candidate (M05) each produce a 1X2 for
the same fixture without reading each other. This check pairs them only when
both views were built from the same fact set at the same cutoffs (the same
horizon and basis) and each prediction is bound to its view, then reports how
far the two distributions are apart. It never adjusts, blends or "corrects"
either one: disagreement is a diagnostic, not a repair.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from football.forecasting.contracts import MatchResultProbabilitiesV1
from football.forecasting.family_views import FamilyFeatureView
from football.forecasting.goals_candidate import GoalsPrediction, result_marginals
from football.forecasting.outcome_candidate import OutcomePrediction

CONTRACT = "family-disagreement-v1"
_PAIRING_KEYS = (
    "facts_sha256",
    "football_cutoff",
    "knowledge_cutoff",
    "home_team_id",
    "away_team_id",
)


class DisagreementError(ValueError):
    """The two predictions are not a like-for-like pair."""


@dataclass(frozen=True, slots=True)
class FamilyDisagreement:
    outcome: MatchResultProbabilitiesV1
    goals_implied: MatchResultProbabilitiesV1
    total_variation: float
    max_abs_difference: float
    jensen_shannon: float
    manifest: dict[str, object]


def _vector(p: MatchResultProbabilitiesV1) -> tuple[float, float, float]:
    return (p.home, p.draw, p.away)


def compare(
    outcome_view: FamilyFeatureView,
    outcome: OutcomePrediction,
    goals_view: FamilyFeatureView,
    goals: GoalsPrediction,
) -> FamilyDisagreement:
    if (outcome_view.family, goals_view.family) != ("match_outcome", "goals"):
        raise DisagreementError("compare a match_outcome view with a goals view")
    for key in _PAIRING_KEYS:
        if outcome_view.manifest.get(key) != goals_view.manifest.get(key):
            raise DisagreementError(f"views differ in {key}: not the same horizon and basis")
    if outcome.view_sha256 != outcome_view.manifest["view_sha256"]:
        raise DisagreementError("the outcome prediction was not made from this view")
    if goals.view_sha256 != goals_view.manifest["view_sha256"]:
        raise DisagreementError("the goals prediction was not made from this view")
    a = _vector(outcome.probabilities)
    implied = result_marginals(goals.payload)
    b = _vector(implied)
    m = tuple((x + y) / 2 for x, y in zip(a, b, strict=True))

    def kl(p: tuple[float, ...], q: tuple[float, ...]) -> float:
        return sum(x * math.log(x / y) for x, y in zip(p, q, strict=True) if x > 0)

    return FamilyDisagreement(
        outcome=outcome.probabilities,
        goals_implied=implied,
        total_variation=0.5 * sum(abs(x - y) for x, y in zip(a, b, strict=True)),
        max_abs_difference=max(abs(x - y) for x, y in zip(a, b, strict=True)),
        jensen_shannon=0.5 * kl(a, m) + 0.5 * kl(b, m),
        manifest={
            "contract": CONTRACT,
            "facts_sha256": outcome_view.manifest["facts_sha256"],
            "football_cutoff": outcome_view.manifest["football_cutoff"],
            "knowledge_cutoff": outcome_view.manifest["knowledge_cutoff"],
            "outcome_artifact_sha256": outcome.artifact_sha256,
            "goals_artifact_sha256": goals.artifact_sha256,
            "outcome_readiness": outcome.readiness,
            "goals_readiness": goals.readiness,
        },
    )
