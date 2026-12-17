from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from football.forecasting.recommendation_calibration import (
    CalibrationObservation,
    evaluate_calibration,
    evaluate_calibration_stratified,
    fit_chronological_calibrator,
)


def _obs(
    *,
    fid: str = "fx-1",
    prob: float = 0.92,
    settlement: str = "FULL_WIN",
    model_version: str = "poisson-v2",
    feature_key: str = "TEAM_GOALS",
    market_id: str = "TEAM_GOALS",
    selection_key: str = "AWAY_UNDER_4_5",
    post_kickoff: bool = False,
) -> CalibrationObservation:
    kickoff = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)
    created = kickoff + timedelta(minutes=5) if post_kickoff else kickoff - timedelta(hours=2)
    return CalibrationObservation(
        fixture_id=fid,
        kickoff_at=kickoff,
        created_at=created,
        model_id="MVP_FORECAST",
        model_version=model_version,
        feature_key=feature_key,
        market_id=market_id,
        selection_key=selection_key,
        raw_probability=prob,
        settlement=settlement,  # type: ignore[arg-type]
    )


def test_evaluate_calibration_buckets_and_non_binary_isolation() -> None:
    observations = [
        _obs(fid="fx-1", prob=0.82, settlement="FULL_WIN"),
        _obs(fid="fx-2", prob=0.83, settlement="FULL_LOSS"),
        _obs(fid="fx-3", prob=0.96, settlement="FULL_WIN"),
        _obs(fid="fx-4", prob=0.96, settlement="PUSH"),
        _obs(fid="fx-5", prob=0.96, settlement="VOID"),
        _obs(fid="fx-6", prob=0.96, settlement="HALF_WIN"),
    ]
    report = evaluate_calibration(observations)
    assert report.binary_count == 3
    assert report.full_wins == 2
    assert report.full_losses == 1
    assert report.non_binary_counts == {"PUSH": 1, "VOID": 1, "HALF_WIN": 1}
    assert len(report.buckets) == 2
    assert report.buckets[0].lower_bound == 0.80
    assert report.buckets[0].prediction_count == 2
    assert report.buckets[1].lower_bound == 0.95
    assert report.buckets[1].prediction_count == 1


def test_evaluate_calibration_rejects_post_kickoff_evidence() -> None:
    with pytest.raises(ValueError, match="post-kickoff"):
        evaluate_calibration([_obs(post_kickoff=True)])


def test_evaluate_calibration_stratified_separates_model_versions() -> None:
    observations = [
        _obs(fid="fx-1", model_version="poisson-v1", prob=0.84, settlement="FULL_LOSS"),
        _obs(fid="fx-2", model_version="poisson-v2", prob=0.96, settlement="FULL_WIN"),
    ]
    stratified = evaluate_calibration_stratified(observations)
    by_model = stratified["by_model_version"]
    assert "MVP_FORECAST|poisson-v1" in by_model
    assert "MVP_FORECAST|poisson-v2" in by_model
    assert by_model["MVP_FORECAST|poisson-v1"].full_losses == 1
    assert by_model["MVP_FORECAST|poisson-v2"].full_wins == 1


def test_fit_chronological_calibrator_insufficient_sample_retains_raw() -> None:
    small_dev = [_obs(fid=f"fx-{i}", prob=0.91, settlement="FULL_WIN") for i in range(10)]
    calibrator = fit_chronological_calibrator(small_dev, min_samples=100, min_events=20)
    assert calibrator.status == "INSUFFICIENT_SAMPLE"
    applied = calibrator.apply(small_dev[0])
    assert applied.raw_probability == 0.91
    assert applied.calibrated_probability == 0.91
    assert applied.calibration_version == "RAW_RETAINED"
