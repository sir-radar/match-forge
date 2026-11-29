"""Coherent combined markets from one joint score distribution (V3 M13).

Every combined market (result with total goals, both teams to score with result,
double chance, correct-score bands) is a sum over cells of the same joint score
matrix, so combined, marginal and complementary prices are mutually coherent by
construction. A combination that would need another family (cards, corners) has no
joint distribution here: it is refused as NOT_FEASIBLE until that family has its
own qualified evidence and authority (corners and cards are SUPPORT_BLOCKED, M07/M08).
"""

from __future__ import annotations

from collections.abc import Callable

from football.forecasting.contracts import GoalForecastPayloadV1

CONTRACT = "combined-markets-v1"
CROSS_FAMILY_STATUS = "NOT_FEASIBLE"
_CROSS_FAMILY = ("CORNERS", "CARDS", "BOOKINGS")


class CombinedMarketError(ValueError):
    """A combined market cannot be priced coherently from the goals distribution."""


def _cells(payload: GoalForecastPayloadV1) -> list[tuple[int, int, float]]:
    """(home goals, away goals, probability); the tail label counts as its threshold."""
    values = [int(label.rstrip("+")) for label in payload.score_labels]
    return [
        (values[h], values[a], payload.score_probabilities[h][a])
        for h in range(len(values))
        for a in range(len(values))
    ]


EVENTS: dict[str, Callable[[int, int], bool]] = {
    "HOME": lambda h, a: h > a,
    "DRAW": lambda h, a: h == a,
    "AWAY": lambda h, a: h < a,
    "OVER_2_5": lambda h, a: h + a > 2,
    "UNDER_2_5": lambda h, a: h + a <= 2,
    "BTTS": lambda h, a: h > 0 and a > 0,
    "NO_BTTS": lambda h, a: h == 0 or a == 0,
    "HOME_OR_DRAW": lambda h, a: h >= a,
    "AWAY_OR_DRAW": lambda h, a: h <= a,
}


def price(payload: GoalForecastPayloadV1, *legs: str) -> float:
    """P(all legs) from the joint score matrix; legs are EVENTS names."""
    for leg in legs:
        if leg.split("_")[0] in _CROSS_FAMILY or leg in _CROSS_FAMILY:
            raise CombinedMarketError(
                f"{leg} needs a cross-family distribution: {CROSS_FAMILY_STATUS}"
            )
        if leg not in EVENTS:
            raise CombinedMarketError(f"unknown leg {leg}")
    cells = _cells(payload)
    total = sum(p for _, _, p in cells)
    hit = sum(p for h, a, p in cells if all(EVENTS[leg](h, a) for leg in legs))
    return hit / total
