from __future__ import annotations

import math
from collections.abc import Sequence

import pytest
from football.forecasting.metrics import (
    away_draw_home_index,
    binary_ece,
    match_outcome,
    match_outcome_index,
    quantile,
)


def _legacy_quantile(values: Sequence[float], probability: float) -> float:
    position = (len(values) - 1) * probability
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return values[lower]
    fraction = position - lower
    return values[lower] * (1.0 - fraction) + values[upper] * fraction


def _legacy_ece(samples: Sequence[tuple[float, int]]) -> float:
    grouped: list[list[tuple[float, int]]] = [[] for _ in range(10)]
    for probability, target in samples:
        grouped[min(int(probability * 10), 9)].append((probability, target))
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


@pytest.mark.parametrize(
    ("values", "probability"),
    [
        ([42.0], 0.0),
        ([42.0], 0.5),
        ([42.0], 1.0),
        ((1.0, 2.0, 3.0, 4.0), 0.0),
        ((1.0, 2.0, 3.0, 4.0), 0.025),
        ((1.0, 2.0, 3.0, 4.0), 0.5),
        ((1.0, 2.0, 3.0, 4.0), 0.975),
        ((1.0, 2.0, 3.0, 4.0), 1.0),
    ],
)
def test_quantile_matches_legacy_formula(values: Sequence[float], probability: float) -> None:
    assert quantile(values, probability) == _legacy_quantile(values, probability)


def test_binary_ece_matches_legacy_formula_across_bin_boundaries() -> None:
    samples = (
        (0.0, 0),
        (0.09, 0),
        (0.1, 1),
        (0.55, 1),
        (0.99, 1),
        (1.0, 1),
    )
    assert binary_ece(samples) == pytest.approx(_legacy_ece(samples))


def test_match_outcome_and_index_cover_all_results() -> None:
    assert match_outcome(2, 1) == "HOME"
    assert match_outcome(1, 1) == "DRAW"
    assert match_outcome(0, 3) == "AWAY"
    assert match_outcome_index(2, 1) == 0
    assert match_outcome_index(1, 1) == 1
    assert match_outcome_index(0, 3) == 2
    assert away_draw_home_index(2, 1) == 2
    assert away_draw_home_index(1, 1) == 1
    assert away_draw_home_index(0, 3) == 0
