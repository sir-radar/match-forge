from __future__ import annotations

import math
from collections.abc import Sequence

from football.forecasting.evaluation import MatchOutcome


def quantile(values: Sequence[float], probability: float) -> float:
    """Compute a linear-interpolated quantile over an ordered numeric sequence."""
    position = (len(values) - 1) * probability
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return values[lower]
    fraction = position - lower
    return values[lower] * (1.0 - fraction) + values[upper] * fraction


def binary_ece(samples: Sequence[tuple[float, int]], *, bins: int = 10) -> float:
    """Compute equal-width Expected Calibration Error over ``(probability, target)`` pairs."""
    grouped: list[list[tuple[float, int]]] = [[] for _ in range(bins)]
    for probability, target in samples:
        grouped[min(int(probability * bins), bins - 1)].append((probability, target))
    return sum(
        len(values)
        / len(samples)
        * abs(
            sum(probability for probability, _target in values) / len(values)
            - sum(target for _probability, target in values) / len(values)
        )
        for values in grouped
        if values
    )


def match_outcome(home_goals: int, away_goals: int) -> MatchOutcome:
    """Map full-time goals to canonical ``HOME`` / ``DRAW`` / ``AWAY`` outcome."""
    if home_goals > away_goals:
        return "HOME"
    if home_goals < away_goals:
        return "AWAY"
    return "DRAW"


def match_outcome_index(home_goals: int, away_goals: int) -> int:
    """Map full-time goals to ``0`` (home), ``1`` (draw), or ``2`` (away)."""
    if home_goals > away_goals:
        return 0
    return 2 if home_goals < away_goals else 1


def away_draw_home_index(home_goals: int, away_goals: int) -> int:
    """Map full-time goals to ``2`` (home), ``1`` (draw), or ``0`` (away)."""
    if home_goals > away_goals:
        return 2
    return 0 if home_goals < away_goals else 1
