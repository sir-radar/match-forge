"""Invalid stored comparisons cannot become published probability claims."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from football.product.public_analytics import (
    PerformanceObservation,
    ScoreCell,
    performance_intelligence_breakdown,
    performance_report,
)
from football.product.public_reports import _comparison


@pytest.mark.parametrize(
    "values",
    [{"home": True}, {"home": "0.6"}, {"home": float("nan")}, {"home": 1.1}, [0.6, 0.2, 0.2]],
)
def test_malformed_comparison_probabilities_are_rejected(values: Any) -> None:
    with pytest.raises(ValueError, match="comparison probabilities"):
        _comparison({"market": "RESULT_1X2", "selection": "HOME_WIN", "probabilities": values})


def test_no_forecast_remains_explicitly_unable_to_evaluate() -> None:
    assert _comparison(
        {
            "prediction_id": "prediction",
            "forecast_id": None,
            "market": "RESULT_1X2",
            "selection": "HOME_WIN",
            "probabilities": None,
        }
    ) == {
        "prediction_id": "prediction",
        "forecast_id": None,
        "matchforge_probability": None,
        "agreement": "UNABLE_TO_EVALUATE",
    }


def _obs(idx: int, kickoff: datetime, home_goals: int = 2, away_goals: int = 1) -> PerformanceObservation:
    probs = {
        "home": 0.55 if idx % 2 == 0 else 0.30,
        "draw": 0.25,
        "away": 0.20 if idx % 2 == 0 else 0.45,
        "total_over_2_5": 0.60,
        "btts_yes": 0.55,
    }
    return PerformanceObservation(
        probabilities=probs,
        scores=(ScoreCell(2, 1, 0.25, "EXACT", "EXACT"), ScoreCell(1, 1, 0.20, "EXACT", "EXACT")),
        home_goals=home_goals,
        away_goals=away_goals,
        kickoff_at=kickoff,
        knowledge_cutoff=kickoff - timedelta(hours=1),
        outcome_known_at=kickoff + timedelta(hours=2),
    )


def test_intelligence_breakdown_empty_and_small_sample() -> None:
    empty = performance_intelligence_breakdown(())
    assert empty["monthly_series"] == []
    assert empty["distribution"] is None
    assert empty["season_breakdown"] == []
    assert empty["trend"]["direction"] == "INSUFFICIENT_DATA"
    assert empty["trend"]["brier_delta"] is None

    small = tuple(_obs(i, datetime(2026, 8, 10, 15, 0, tzinfo=UTC) + timedelta(days=i)) for i in range(6))
    result = performance_intelligence_breakdown(small)
    assert len(result["monthly_series"]) == 1
    assert result["monthly_series"][0]["period"] == "2026-08"
    assert result["monthly_series"][0]["forecasts"] == 6
    assert result["distribution"] is None
    assert result["season_breakdown"][0]["season"] == "2026/27"
    assert result["trend"]["direction"] == "INSUFFICIENT_DATA"
    assert result["trend"]["recent_forecasts"] == 6


def test_intelligence_breakdown_multi_period_and_trend() -> None:
    records = []
    for i in range(30):
        records.append(_obs(i, datetime(2026, 1, 5, 15, 0, tzinfo=UTC) + timedelta(hours=i * 12), 1, 0))
    for i in range(30):
        records.append(_obs(i, datetime(2026, 2, 5, 15, 0, tzinfo=UTC) + timedelta(hours=i * 12), 2, 1))
    result = performance_intelligence_breakdown(tuple(records))
    assert [m["period"] for m in result["monthly_series"]] == ["2026-01", "2026-02"]
    assert result["distribution"] is not None
    assert result["distribution"]["periods"] == 2
    assert result["season_breakdown"][0]["season"] == "2025/26"
    assert result["trend"]["direction"] in ("IMPROVING", "DECLINING", "STABLE")
    assert result["trend"]["brier_delta"] is not None
    assert result["trend"]["recent_forecasts"] == 50

    report = performance_report("comp-1", tuple(records), horizon="LATEST")
    assert report["forecasts"] == 60
