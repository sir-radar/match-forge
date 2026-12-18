from __future__ import annotations

import json
import math
import statistics
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from football.forecasting.recommendation_calibration import (
    CalibrationObservation,
    evaluate_calibration,
    wilson_ci_pct,
)
from football.forecasting.recommendation_evaluation import (
    fixture_clustered_win_rate_ci,
)

TEAM_GOALS_TARGET_LINES: tuple[str, ...] = (
    "HOME_UNDER_2_5",
    "HOME_UNDER_3_5",
    "HOME_UNDER_4_5",
    "HOME_OVER_0_5",
    "HOME_OVER_1_5",
    "HOME_OVER_2_5",
    "AWAY_UNDER_2_5",
    "AWAY_UNDER_3_5",
    "AWAY_UNDER_4_5",
    "AWAY_OVER_0_5",
    "AWAY_OVER_1_5",
    "AWAY_OVER_2_5",
)


@dataclass(frozen=True, slots=True)
class RecommendationAcceptancePolicy:
    """Statistically derived minimum sample and quality gates before production activation.

    - min_calibration_samples=200: limits 95% Wilson CI half-width at p=0.90 to <= +/-4.2 pp.
    - min_prospective_odds_samples=100: minimum settled authentic-odds picks before EV ranking.
    - max_calibration_ece=0.02: maximum tolerated Expected Calibration Error.
    - min_independent_models_for_consensus=2: minimum distinct model families for consensus.
    """

    min_calibration_samples: int = 200
    min_prospective_odds_samples: int = 100
    max_calibration_ece: float = 0.02
    min_independent_models_for_consensus: int = 2


@dataclass(frozen=True, slots=True)
class TeamGoalsLineMetrics:
    selection_key: str
    side: str
    total_fixtures: int
    qualifying_count: int
    coverage_pct: float
    full_wins: int
    full_losses: int
    win_rate_pct: float
    avg_predicted_pct: float
    calibration_gap_pp: float
    brier_score: float
    log_loss: float
    ece: float
    wilson_ci_low_pct: float
    wilson_ci_high_pct: float
    clustered_ci_low_pct: float
    clustered_ci_high_pct: float
    competition_count: int
    competition_win_rate_std_pp: float | None
    same_fixture_other_picks: int
    same_fixture_co_win_pct: float | None
    avg_decimal_odds: float | None
    avg_expected_value: float | None
    realized_roi_pct: float | None


@dataclass(frozen=True, slots=True)
class TeamGoalsUnderComparison:
    side: str
    under_3_5: TeamGoalsLineMetrics
    under_4_5: TeamGoalsLineMetrics
    coverage_diff_pp: float
    win_rate_diff_pp: float
    brier_diff: float


@dataclass
class EvaluationCheckpoint:
    processed_fixture_ids: list[str]
    line_counts: dict[str, dict[str, int]]

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "processed_fixture_ids": self.processed_fixture_ids,
            "line_counts": self.line_counts,
        }
        path.write_text(json.dumps(payload, indent=2, sort_keys=True))

    @classmethod
    def load(cls, path: Path) -> EvaluationCheckpoint:
        if not path.exists():
            return cls(processed_fixture_ids=[], line_counts={})
        raw = json.loads(path.read_text())
        return cls(
            processed_fixture_ids=list(raw.get("processed_fixture_ids", [])),
            line_counts={k: dict(v) for k, v in raw.get("line_counts", {}).items()},
        )


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _team_goals_side(selection_key: str) -> str:
    return "HOME" if selection_key.startswith("HOME_") else "AWAY"


def _extract_odds_metrics(
    matched_items: Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]],
) -> tuple[float | None, float | None, float | None]:
    odds_vals: list[float] = []
    ev_vals: list[float] = []
    returns: list[float] = []
    for _, cand in matched_items:
        odds = cand.get("decimal_odds")
        if odds is None or not isinstance(odds, (int, float)) or odds <= 1.0:
            continue
        if not math.isfinite(float(odds)):
            continue
        o_val = float(odds)
        p_val = float(cand["probability"])
        odds_vals.append(o_val)
        ev_vals.append((p_val * o_val) - 1.0)
        if cand.get("settlement") == "FULL_WIN":
            returns.append(o_val - 1.0)
        elif cand.get("settlement") == "FULL_LOSS":
            returns.append(-1.0)
    if not odds_vals:
        return None, None, None
    roi = (sum(returns) / len(returns) * 100.0) if returns else None
    return statistics.mean(odds_vals), statistics.mean(ev_vals), roi


def _competition_consistency(
    matched_items: Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]],
    min_comp_fixtures: int = 10,
) -> tuple[int, float | None]:
    by_comp: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for fx, cand in matched_items:
        comp = str(fx.get("competition", "") or "UNKNOWN")
        sett = cand.get("settlement")
        if sett in ("FULL_WIN", "FULL_LOSS"):
            by_comp[comp][1] += 1
            if sett == "FULL_WIN":
                by_comp[comp][0] += 1
    eligible_rates = [
        (w / n * 100.0) for w, n in by_comp.values() if n >= min_comp_fixtures
    ]
    if len(eligible_rates) < 2:
        return len(by_comp), None
    return len(by_comp), statistics.stdev(eligible_rates)


def _same_fixture_correlation(
    matched_items: Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]],
) -> tuple[int, float | None]:
    other_count = 0
    co_wins = 0
    for fx, cand in matched_items:
        sel_key = str(cand.get("selection_key", ""))
        cand_won = cand.get("settlement") == "FULL_WIN"
        for peer in fx.get("candidates", ()):
            if not (peer.get("odds_eligible", peer.get("oddsrelay_eligible")) and peer.get("alignment", {}).get("eligible")):
                continue
            if peer.get("market_id") == "TEAM_GOALS" and peer.get("selection_key") == sel_key:
                continue
            if peer.get("settlement") in ("FULL_WIN", "FULL_LOSS"):
                other_count += 1
                if cand_won and peer.get("settlement") == "FULL_WIN":
                    co_wins += 1
    co_pct = (co_wins / other_count * 100.0) if other_count > 0 else None
    return other_count, co_pct


def evaluate_team_goals_lines(
    fixtures: Sequence[Mapping[str, Any]],
    *,
    lines: Sequence[str] = TEAM_GOALS_TARGET_LINES,
) -> dict[str, TeamGoalsLineMetrics]:
    """Evaluate independent home and away team-goals lines across all quality dimensions."""
    total_fx = len(fixtures)
    by_line: dict[str, list[tuple[Mapping[str, Any], Mapping[str, Any]]]] = {k: [] for k in lines}
    for fx in fixtures:
        for cand in fx.get("candidates", ()):
            if cand.get("market_id") != "TEAM_GOALS":
                continue
            if not (cand.get("odds_eligible", cand.get("oddsrelay_eligible")) and cand.get("alignment", {}).get("eligible")):
                continue
            sk = str(cand.get("selection_key", "")).upper()
            if sk in by_line:
                by_line[sk].append((fx, cand))

    results: dict[str, TeamGoalsLineMetrics] = {}
    for sk in lines:
        matched = by_line[sk]
        results[sk] = _summarize_single_line(sk, matched, total_fx)
    return results


def _summarize_single_line(
    selection_key: str,
    matched: Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]],
    total_fx: int,
) -> TeamGoalsLineMetrics:
    side = _team_goals_side(selection_key)
    if not matched:
        return TeamGoalsLineMetrics(
            selection_key=selection_key,
            side=side,
            total_fixtures=total_fx,
            qualifying_count=0,
            coverage_pct=0.0,
            full_wins=0,
            full_losses=0,
            win_rate_pct=0.0,
            avg_predicted_pct=0.0,
            calibration_gap_pp=0.0,
            brier_score=0.0,
            log_loss=0.0,
            ece=0.0,
            wilson_ci_low_pct=0.0,
            wilson_ci_high_pct=0.0,
            clustered_ci_low_pct=0.0,
            clustered_ci_high_pct=0.0,
            competition_count=0,
            competition_win_rate_std_pp=None,
            same_fixture_other_picks=0,
            same_fixture_co_win_pct=None,
            avg_decimal_odds=None,
            avg_expected_value=None,
            realized_roi_pct=None,
        )

    cal_obs: list[CalibrationObservation] = []
    fx_pairs: list[tuple[int, int]] = []
    for fx, cand in matched:
        ko = _parse_dt(fx["kickoff_at"])
        sett = str(cand.get("settlement", "FULL_WIN"))
        cal_obs.append(
            CalibrationObservation(
                fixture_id=str(fx["fixture_id"]),
                kickoff_at=ko,
                created_at=ko,
                model_id=str(cand.get("model_id", "MVP_FORECAST")),
                model_version=str(cand.get("model_version", "")),
                feature_key="TEAM_GOALS",
                market_id="TEAM_GOALS",
                selection_key=selection_key,
                raw_probability=float(cand["probability"]),
                settlement=sett,  # type: ignore[arg-type]
            )
        )
        if sett in ("FULL_WIN", "FULL_LOSS"):
            fx_pairs.append((1 if sett == "FULL_WIN" else 0, 1))

    cal = evaluate_calibration(cal_obs)
    ci_lo, ci_hi = wilson_ci_pct(cal.full_wins, cal.binary_count)
    cl = fixture_clustered_win_rate_ci(fx_pairs)
    comp_cnt, comp_std = _competition_consistency(matched)
    other_picks, co_win_pct = _same_fixture_correlation(matched)
    avg_odds, avg_ev, roi = _extract_odds_metrics(matched)

    return TeamGoalsLineMetrics(
        selection_key=selection_key,
        side=side,
        total_fixtures=total_fx,
        qualifying_count=len(matched),
        coverage_pct=(len(matched) / total_fx * 100.0) if total_fx else 0.0,
        full_wins=cal.full_wins,
        full_losses=cal.full_losses,
        win_rate_pct=cal.observed_win_pct,
        avg_predicted_pct=cal.avg_predicted_pct,
        calibration_gap_pp=cal.calibration_gap_pp,
        brier_score=cal.brier_score,
        log_loss=cal.log_loss,
        ece=cal.ece,
        wilson_ci_low_pct=ci_lo,
        wilson_ci_high_pct=ci_hi,
        clustered_ci_low_pct=cl.ci_low_pct,
        clustered_ci_high_pct=cl.ci_high_pct,
        competition_count=comp_cnt,
        competition_win_rate_std_pp=comp_std,
        same_fixture_other_picks=other_picks,
        same_fixture_co_win_pct=co_win_pct,
        avg_decimal_odds=avg_odds,
        avg_expected_value=avg_ev,
        realized_roi_pct=roi,
    )


def compare_team_goals_under35_vs_under45(
    fixtures: Sequence[Mapping[str, Any]],
) -> dict[str, TeamGoalsUnderComparison]:
    """Compare Under 3.5 vs Under 4.5 independently for Home and Away teams."""
    metrics = evaluate_team_goals_lines(
        fixtures,
        lines=("HOME_UNDER_3_5", "HOME_UNDER_4_5", "AWAY_UNDER_3_5", "AWAY_UNDER_4_5"),
    )
    out: dict[str, TeamGoalsUnderComparison] = {}
    for side in ("HOME", "AWAY"):
        u35 = metrics[f"{side}_UNDER_3_5"]
        u45 = metrics[f"{side}_UNDER_4_5"]
        out[side] = TeamGoalsUnderComparison(
            side=side,
            under_3_5=u35,
            under_4_5=u45,
            coverage_diff_pp=u35.coverage_pct - u45.coverage_pct,
            win_rate_diff_pp=u35.win_rate_pct - u45.win_rate_pct,
            brier_diff=u35.brier_score - u45.brier_score,
        )
    return out


def run_resumable_team_goals_audit(
    fixtures: Sequence[Mapping[str, Any]],
    checkpoint_path: Path,
) -> dict[str, Any]:
    """Run resumable line-count accumulation using EvaluationCheckpoint."""
    ckpt = EvaluationCheckpoint.load(checkpoint_path)
    done_ids = set(ckpt.processed_fixture_ids)
    counts: dict[str, Counter[str]] = {
        k: Counter(ckpt.line_counts.get(k, {})) for k in TEAM_GOALS_TARGET_LINES
    }
    for fx in fixtures:
        fid = str(fx["fixture_id"])
        if fid in done_ids:
            continue
        for cand in fx.get("candidates", ()):
            if cand.get("market_id") != "TEAM_GOALS":
                continue
            sk = str(cand.get("selection_key", "")).upper()
            if sk in counts:
                counts[sk][str(cand.get("settlement", "UNKNOWN"))] += 1
        ckpt.processed_fixture_ids.append(fid)
        done_ids.add(fid)

    ckpt.line_counts = {k: dict(v) for k, v in counts.items()}
    ckpt.save(checkpoint_path)
    return {
        "processed": len(ckpt.processed_fixture_ids),
        "line_counts": asdict(ckpt)["line_counts"],
    }
