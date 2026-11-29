"""V3 M13: combined markets are coherent sums over one joint score matrix."""

from __future__ import annotations

import math

import pytest
from football.forecasting.adapters import goal_forecast_payload
from football.forecasting.combined_markets import CombinedMarketError, price
from football.forecasting.dixon_coles import GoalForecast, _markets, _score_matrix


def _payload(lam_h: float = 1.6, lam_a: float = 1.1):  # type: ignore[no-untyped-def]
    forecast = GoalForecast(
        lam_h, lam_a, 0.0, _score_matrix(lam_h, lam_a, 0.0, 10), _markets(lam_h, lam_a, 0.0)
    )
    return goal_forecast_payload(forecast)


def test_combined_marginal_and_complementary_prices_are_coherent() -> None:
    p = _payload()
    assert math.isclose(price(p, "HOME") + price(p, "DRAW") + price(p, "AWAY"), 1.0, abs_tol=1e-12)
    for result in ("HOME", "DRAW", "AWAY"):
        split = price(p, result, "OVER_2_5") + price(p, result, "UNDER_2_5")
        assert math.isclose(split, price(p, result), abs_tol=1e-12)
        both = price(p, result, "BTTS") + price(p, result, "NO_BTTS")
        assert math.isclose(both, price(p, result), abs_tol=1e-12)
    assert math.isclose(
        price(p, "HOME_OR_DRAW"), price(p, "HOME") + price(p, "DRAW"), abs_tol=1e-12
    )
    assert math.isclose(price(p, "OVER_2_5"), p.over_2_5, abs_tol=1e-6)
    assert math.isclose(price(p, "BTTS"), p.btts_yes, abs_tol=1e-6)
    assert price(p, "HOME", "OVER_2_5") <= min(price(p, "HOME"), price(p, "OVER_2_5"))


def test_cross_family_and_unknown_combinations_are_refused() -> None:
    p = _payload()
    with pytest.raises(CombinedMarketError, match="NOT_FEASIBLE"):
        price(p, "HOME", "CARDS")
    with pytest.raises(CombinedMarketError, match="NOT_FEASIBLE"):
        price(p, "CORNERS_OVER_9_5")
    with pytest.raises(CombinedMarketError, match="unknown leg"):
        price(p, "HOME", "FIRST_SCORER")
