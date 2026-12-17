from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

from football.forecasting.calibration import (
    BinaryIsotonicCalibratorV1,
    BinaryPlattCalibratorV1,
)

SettlementOutcome = Literal[
    "FULL_WIN",
    "FULL_LOSS",
    "HALF_WIN",
    "HALF_LOSS",
    "PUSH",
    "VOID",
]

DEFAULT_PROBABILITY_BUCKETS: tuple[tuple[float, float], ...] = (
    (0.80, 0.85),
    (0.85, 0.90),
    (0.90, 0.95),
    (0.95, 0.97),
    (0.97, 0.99),
    (0.99, 1.0001),
)

_EPSILON = 1e-15
_Z_95 = 1.959963984540054


@dataclass(frozen=True, slots=True)
class CalibrationObservation:
    """Single pre-kickoff market prediction and its realized settlement outcome."""

    fixture_id: str
    kickoff_at: datetime
    created_at: datetime
    model_id: str
    model_version: str
    feature_key: str
    market_id: str
    selection_key: str
    raw_probability: float
    settlement: SettlementOutcome
    calibrated_probability: float | None = None
    calibration_version: str | None = None


@dataclass(frozen=True, slots=True)
class CalibrationBucketReport:
    lower_bound: float
    upper_bound: float
    prediction_count: int
    unique_fixtures: int
    full_wins: int
    full_losses: int
    observed_win_pct: float
    avg_predicted_pct: float
    calibration_gap_pp: float
    wilson_ci_low_pct: float
    wilson_ci_high_pct: float


@dataclass(frozen=True, slots=True)
class CalibrationReport:
    binary_count: int
    unique_fixtures: int
    full_wins: int
    full_losses: int
    non_binary_counts: dict[str, int]
    observed_win_pct: float
    avg_predicted_pct: float
    calibration_gap_pp: float
    brier_score: float
    log_loss: float
    ece: float
    buckets: tuple[CalibrationBucketReport, ...]


@dataclass(frozen=True, slots=True)
class FittedRecommendationCalibrator:
    status: Literal["AVAILABLE", "INSUFFICIENT_SAMPLE"]
    method: Literal["platt", "isotonic"]
    calibration_version: str
    sample_count: int
    event_count: int
    calibrator: BinaryPlattCalibratorV1 | BinaryIsotonicCalibratorV1 | None = None

    def apply(self, obs: CalibrationObservation) -> CalibrationObservation:
        if self.status != "AVAILABLE" or self.calibrator is None:
            return replace(
                obs,
                calibrated_probability=obs.raw_probability,
                calibration_version="RAW_RETAINED",
            )
        calibrated = self.calibrator.calibrate(obs.raw_probability)
        return replace(
            obs,
            calibrated_probability=calibrated,
            calibration_version=self.calibration_version,
        )


def wilson_ci_pct(wins: int, total: int, z: float = _Z_95) -> tuple[float, float]:
    """Return 95% Wilson score confidence interval bounds in percentage [0, 100]."""
    if total <= 0:
        return 0.0, 0.0
    p = wins / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return max(0.0, center - half) * 100.0, min(1.0, center + half) * 100.0


def validate_pre_kickoff(obs: CalibrationObservation) -> None:
    """Reject post-kickoff predictions so calibration never leaks future information."""
    if obs.created_at > obs.kickoff_at:
        raise ValueError(
            f"post-kickoff prediction rejected for fixture {obs.fixture_id}: "
            f"created_at={obs.created_at.isoformat()} > kickoff_at={obs.kickoff_at.isoformat()}"
        )
    if not (0.0 <= obs.raw_probability <= 1.0) or not math.isfinite(obs.raw_probability):
        raise ValueError(f"invalid probability {obs.raw_probability} for fixture {obs.fixture_id}")


def evaluate_calibration(
    observations: Sequence[CalibrationObservation],
    *,
    buckets: Sequence[tuple[float, float]] = DEFAULT_PROBABILITY_BUCKETS,
    use_calibrated: bool = False,
) -> CalibrationReport:
    """Evaluate binary probability calibration while isolating non-binary settlements."""
    binary: list[tuple[CalibrationObservation, float, float]] = []
    non_binary: Counter[str] = Counter()

    for obs in observations:
        validate_pre_kickoff(obs)
        if obs.settlement in ("FULL_WIN", "FULL_LOSS"):
            prob = (
                obs.calibrated_probability
                if use_calibrated and obs.calibrated_probability is not None
                else obs.raw_probability
            )
            y = 1.0 if obs.settlement == "FULL_WIN" else 0.0
            binary.append((obs, prob, y))
        else:
            non_binary[obs.settlement] += 1

    n = len(binary)
    if n == 0:
        return CalibrationReport(
            binary_count=0,
            unique_fixtures=0,
            full_wins=0,
            full_losses=0,
            non_binary_counts=dict(non_binary),
            observed_win_pct=0.0,
            avg_predicted_pct=0.0,
            calibration_gap_pp=0.0,
            brier_score=0.0,
            log_loss=0.0,
            ece=0.0,
            buckets=(),
        )

    brier = sum((p - y) ** 2 for _, p, y in binary) / n
    log_loss = -sum(
        y * math.log(max(_EPSILON, min(1.0 - _EPSILON, p)))
        + (1.0 - y) * math.log(max(_EPSILON, min(1.0 - _EPSILON, 1.0 - p)))
        for _, p, y in binary
    ) / n

    bucket_reports: list[CalibrationBucketReport] = []
    ece = 0.0
    for lo, hi in buckets:
        sub = [(obs, p, y) for obs, p, y in binary if lo <= p < hi]
        if not sub:
            continue
        bn = len(sub)
        bw = sum(int(y) for _, _, y in sub)
        avg_p = sum(p for _, p, _ in sub) / bn
        obs_rate = bw / bn
        ece += (bn / n) * abs(avg_p - obs_rate)
        ci_lo, ci_hi = wilson_ci_pct(bw, bn)
        bucket_reports.append(
            CalibrationBucketReport(
                lower_bound=lo,
                upper_bound=hi,
                prediction_count=bn,
                unique_fixtures=len({obs.fixture_id for obs, _, _ in sub}),
                full_wins=bw,
                full_losses=bn - bw,
                observed_win_pct=obs_rate * 100.0,
                avg_predicted_pct=avg_p * 100.0,
                calibration_gap_pp=(obs_rate - avg_p) * 100.0,
                wilson_ci_low_pct=ci_lo,
                wilson_ci_high_pct=ci_hi,
            )
        )

    wins = sum(int(y) for _, _, y in binary)
    avg_p_all = sum(p for _, p, _ in binary) / n
    obs_all = wins / n
    return CalibrationReport(
        binary_count=n,
        unique_fixtures=len({obs.fixture_id for obs, _, _ in binary}),
        full_wins=wins,
        full_losses=n - wins,
        non_binary_counts=dict(non_binary),
        observed_win_pct=obs_all * 100.0,
        avg_predicted_pct=avg_p_all * 100.0,
        calibration_gap_pp=(obs_all - avg_p_all) * 100.0,
        brier_score=brier,
        log_loss=log_loss,
        ece=ece,
        buckets=tuple(bucket_reports),
    )


def evaluate_calibration_stratified(
    observations: Sequence[CalibrationObservation],
    *,
    buckets: Sequence[tuple[float, float]] = DEFAULT_PROBABILITY_BUCKETS,
) -> dict[str, dict[str, CalibrationReport]]:
    """Produce separate calibration reports by model version, feature, and market line."""
    by_model: dict[str, list[CalibrationObservation]] = defaultdict(list)
    by_feature: dict[str, list[CalibrationObservation]] = defaultdict(list)
    by_line: dict[str, list[CalibrationObservation]] = defaultdict(list)

    for obs in observations:
        validate_pre_kickoff(obs)
        by_model[f"{obs.model_id}|{obs.model_version}"].append(obs)
        by_feature[obs.feature_key].append(obs)
        by_line[f"{obs.feature_key}|{obs.market_id}|{obs.selection_key}"].append(obs)

    return {
        "by_model_version": {
            k: evaluate_calibration(v, buckets=buckets) for k, v in sorted(by_model.items())
        },
        "by_feature": {
            k: evaluate_calibration(v, buckets=buckets) for k, v in sorted(by_feature.items())
        },
        "by_market_line": {
            k: evaluate_calibration(v, buckets=buckets) for k, v in sorted(by_line.items())
        },
    }


def fit_chronological_calibrator(
    dev_observations: Sequence[CalibrationObservation],
    *,
    method: Literal["platt", "isotonic"] = "platt",
    min_samples: int = 100,
    min_events: int = 20,
    calibration_version: str = "cal-v1",
) -> FittedRecommendationCalibrator:
    """Fit a binary calibrator strictly on development observations with sample-size safeguards."""
    probs: list[float] = []
    targets: list[float] = []
    for obs in dev_observations:
        validate_pre_kickoff(obs)
        if obs.settlement == "FULL_WIN":
            probs.append(obs.raw_probability)
            targets.append(1.0)
        elif obs.settlement == "FULL_LOSS":
            probs.append(obs.raw_probability)
            targets.append(0.0)

    n = len(probs)
    pos = sum(1 for t in targets if t == 1.0)
    neg = n - pos
    minority_events = min(pos, neg)

    if n < min_samples or minority_events < min_events:
        return FittedRecommendationCalibrator(
            status="INSUFFICIENT_SAMPLE",
            method=method,
            calibration_version="RAW_RETAINED",
            sample_count=n,
            event_count=minority_events,
            calibrator=None,
        )

    calibrator: BinaryPlattCalibratorV1 | BinaryIsotonicCalibratorV1
    if method == "isotonic":
        calibrator = BinaryIsotonicCalibratorV1.fit(tuple(probs), tuple(targets))
    else:
        calibrator = BinaryPlattCalibratorV1.fit(tuple(probs), tuple(targets))

    return FittedRecommendationCalibrator(
        status="AVAILABLE",
        method=method,
        calibration_version=calibration_version,
        sample_count=n,
        event_count=minority_events,
        calibrator=calibrator,
    )
