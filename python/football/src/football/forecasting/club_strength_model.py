"""Shadow club-strength extension of TransferableGoalModelV1 (PitchAPI V3).

This module extends the existing rolling-10 Poisson goal model with learned
underlying club-strength parameters (e.g. StatsUltra overall, attack, defence
ratings) and cross-league context. It does NOT replace TransferableGoalModelV1
or team_elo_history, and must remain shadow/opt-in until prospective evaluation
justifies production activation.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from scipy.optimize import minimize

from football.forecasting.dixon_coles import GoalForecast
from football.forecasting.pitchapi_v3 import (
    MatchHistoryFeaturesV1,
    TransferableModelError,
    TransferableParametersV1,
    _log_ratio,
    _poisson_forecast,
    expected_goals,
)

CLUB_STRENGTH_SHADOW_ALGORITHM = "transferable-rolling-goals-club-strength-shadow-v1"


@dataclass(frozen=True, slots=True)
class ClubStrengthSnapshotInput:
    """Point-in-time club-strength observation pair strictly preceding kickoff."""

    provider_code: str
    observed_date: date
    source_updated_at: datetime | None
    home_overall: float
    away_overall: float
    home_attack: float | None = None
    away_attack: float | None = None
    home_defence: float | None = None
    away_defence: float | None = None
    home_global_rank: int | None = None
    away_global_rank: int | None = None
    cross_league: bool = False
    gender: str = "MEN"
    home_league_rating: float | None = None
    away_league_rating: float | None = None

    def __post_init__(self) -> None:
        for name, value in (
            ("home_overall", self.home_overall),
            ("away_overall", self.away_overall),
        ):
            if not math.isfinite(value):
                raise TransferableModelError(f"{name} must be finite")


@dataclass(frozen=True, slots=True)
class ClubStrengthTransferableParametersV1:
    """Learned baseline + club-strength parameters; falls back to base when strength is absent."""

    base: TransferableParametersV1
    strength_overall_weight: float = 0.0
    strength_attack_weight: float = 0.0
    strength_defence_weight: float = 0.0
    cross_league_strength_weight: float = 0.0
    cross_league_home_offset: float = 0.0
    league_strength_weight: float = 0.0

    def __post_init__(self) -> None:
        for name, value in (
            ("strength_overall_weight", self.strength_overall_weight),
            ("strength_attack_weight", self.strength_attack_weight),
            ("strength_defence_weight", self.strength_defence_weight),
            ("cross_league_strength_weight", self.cross_league_strength_weight),
            ("cross_league_home_offset", self.cross_league_home_offset),
            ("league_strength_weight", self.league_strength_weight),
        ):
            if not math.isfinite(value):
                raise TransferableModelError(f"{name} must be finite")

    def to_dict(self) -> dict[str, object]:
        return {
            "base": self.base.to_dict(),
            "strength_overall_weight": self.strength_overall_weight,
            "strength_attack_weight": self.strength_attack_weight,
            "strength_defence_weight": self.strength_defence_weight,
            "cross_league_strength_weight": self.cross_league_strength_weight,
            "cross_league_home_offset": self.cross_league_home_offset,
            "league_strength_weight": self.league_strength_weight,
        }


@dataclass(frozen=True, slots=True)
class ClubStrengthTrainingRowV1:
    features: MatchHistoryFeaturesV1
    strength: ClubStrengthSnapshotInput | None
    home_goals: int
    away_goals: int


class ClubStrengthGoalModelV1:
    """Poisson goal model combining rolling form with optional point-in-time club strength."""

    def __init__(self, parameters: ClubStrengthTransferableParametersV1) -> None:
        self.parameters = parameters

    def forecast_features(
        self,
        features: MatchHistoryFeaturesV1,
        strength: ClubStrengthSnapshotInput | None = None,
    ) -> GoalForecast:
        home_mean, away_mean = club_strength_expected_goals(self.parameters, features, strength)
        return _poisson_forecast(home_mean, away_mean)


def club_strength_expected_goals(
    parameters: ClubStrengthTransferableParametersV1,
    features: MatchHistoryFeaturesV1,
    strength: ClubStrengthSnapshotInput | None = None,
) -> tuple[float, float]:
    """Compute (lambda_home, lambda_away); identical to baseline when strength is None."""
    if strength is None:
        return expected_goals(parameters.base, features)

    base = parameters.base
    home_attack = _log_ratio(features.home.goals_for_mean, base.population_goal_mean)
    away_attack = _log_ratio(features.away.goals_for_mean, base.population_goal_mean)
    home_defense = _log_ratio(features.home.goals_against_mean, base.population_goal_mean)
    away_defense = _log_ratio(features.away.goals_against_mean, base.population_goal_mean)
    home_xg = _log_ratio(features.home.npxg_for_mean, base.population_npxg_mean)
    away_xg = _log_ratio(features.away.npxg_for_mean, base.population_npxg_mean)

    overall_diff = (strength.home_overall - strength.away_overall) / 100.0
    home_att_term = (
        ((strength.home_attack - 50.0) / 50.0) if strength.home_attack is not None else 0.0
    )
    away_att_term = (
        ((strength.away_attack - 50.0) / 50.0) if strength.away_attack is not None else 0.0
    )
    # Higher StatsUltra defence_rating = stronger defence -> reduces opponent expected goals.
    away_def_suppression = (
        ((50.0 - strength.away_defence) / 50.0) if strength.away_defence is not None else 0.0
    )
    home_def_suppression = (
        ((50.0 - strength.home_defence) / 50.0) if strength.home_defence is not None else 0.0
    )

    cross_flag = 1.0 if strength.cross_league else 0.0
    league_diff = (
        (strength.home_league_rating - strength.away_league_rating) / 100.0
        if (strength.home_league_rating is not None and strength.away_league_rating is not None)
        else 0.0
    )

    home_eta = (
        base.home_intercept
        + cross_flag * parameters.cross_league_home_offset
        + base.attack_goals_weight * home_attack
        + base.defense_goals_weight * away_defense
        + base.beta_xg_for * home_xg
        + parameters.strength_overall_weight * overall_diff
        + cross_flag * parameters.cross_league_strength_weight * overall_diff
        + parameters.strength_attack_weight * home_att_term
        + parameters.strength_defence_weight * away_def_suppression
        + parameters.league_strength_weight * league_diff
    )
    away_eta = (
        base.away_intercept
        + base.attack_goals_weight * away_attack
        + base.defense_goals_weight * home_defense
        + base.beta_xg_for * away_xg
        - parameters.strength_overall_weight * overall_diff
        - cross_flag * parameters.cross_league_strength_weight * overall_diff
        + parameters.strength_attack_weight * away_att_term
        + parameters.strength_defence_weight * home_def_suppression
        - parameters.league_strength_weight * league_diff
    )
    home = math.exp(home_eta)
    away = math.exp(away_eta)
    if not math.isfinite(home) or not math.isfinite(away) or home <= 0.0 or away <= 0.0:
        raise TransferableModelError("club-strength goal means must be finite and positive")
    return home, away


def fit_club_strength_parameters(
    rows: Sequence[ClubStrengthTrainingRowV1],
    base_parameters: TransferableParametersV1,
    *,
    l2_penalty: float = 1e-2,
) -> ClubStrengthTransferableParametersV1:
    """Learn club-strength weights via L2-regularized Poisson MLE on chronological rows."""
    if not rows:
        raise TransferableModelError("club-strength fitting requires training rows")

    has_league = any(
        r.strength is not None
        and r.strength.home_league_rating is not None
        and r.strength.away_league_rating is not None
        for r in rows
    )
    initial = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0] if has_league else [0.0, 0.0, 0.0, 0.0, 0.0]
    bounds = [(-3.0, 3.0), (-2.0, 2.0), (-2.0, 2.0), (-3.0, 3.0), (-1.5, 1.5)]
    if has_league:
        bounds.append((-3.0, 3.0))

    def objective(values: Sequence[float]) -> float:
        params = ClubStrengthTransferableParametersV1(
            base=base_parameters,
            strength_overall_weight=float(values[0]),
            strength_attack_weight=float(values[1]),
            strength_defence_weight=float(values[2]),
            cross_league_strength_weight=float(values[3]),
            cross_league_home_offset=float(values[4]),
            league_strength_weight=float(values[5]) if has_league else 0.0,
        )
        nll = 0.0
        for row in rows:
            home, away = club_strength_expected_goals(params, row.features, row.strength)
            nll += (
                home
                - row.home_goals * math.log(home)
                + math.lgamma(row.home_goals + 1)
                + away
                - row.away_goals * math.log(away)
                + math.lgamma(row.away_goals + 1)
            )
        reg = l2_penalty * sum(float(v) * float(v) for v in values)
        return nll + reg

    result = minimize(
        objective,
        initial,
        method="L-BFGS-B",
        bounds=bounds,
        options={"ftol": 1e-10, "maxiter": 500},
    )
    if not result.success or not math.isfinite(float(result.fun)):
        raise TransferableModelError(f"club-strength optimizer failed: {result.message}")
    return ClubStrengthTransferableParametersV1(
        base=base_parameters,
        strength_overall_weight=float(result.x[0]),
        strength_attack_weight=float(result.x[1]),
        strength_defence_weight=float(result.x[2]),
        cross_league_strength_weight=float(result.x[3]),
        cross_league_home_offset=float(result.x[4]),
        league_strength_weight=float(result.x[5]) if has_league else 0.0,
    )
