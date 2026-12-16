"""Existing public descriptive analytics, owned by Python rather than the HTTP server."""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, cast

from football.forecasting.market_projection import (
    ScoreGrid,
    project_score_markets,
    score_markets,
)
from football.forecasting.model_contracts import PROBABILITY_TOLERANCE
from football.product.domain import league_rating

POLICY_VERSION = "pre-match-revisions-v2"
_OUTCOMES = ("home", "draw", "away")
_METRICS = (
    "outcome_hit_rate",
    "brier",
    "log_loss",
    "baseline_brier",
    "baseline_log_loss",
    "exact_score_rate",
    "top_three_score_rate",
    "top_five_score_rate",
    "total_goals_hit_rate",
    "btts_hit_rate",
)
_CHAMPION_ALGORITHMS = (
    "transferable-rolling-goals-poisson-v1",
    "transferable-rolling-goals-poisson-v1-rolling10-v2",
)


def _valid_probability(value: object) -> bool:
    if type(value) not in (int, float):
        return False
    number = cast(int | float, value)
    return math.isfinite(number) and 0 <= number <= 1


def _clock(value: str | datetime) -> datetime:
    result = datetime.fromisoformat(value) if isinstance(value, str) else value
    if result.utcoffset() is None:
        raise ValueError("public analytics clocks require timezones")
    return result


@dataclass(frozen=True, slots=True)
class ScoreCell:
    home_goals: int
    away_goals: int
    probability: float
    home_kind: str
    away_kind: str

    def matches(self, home: int, away: int) -> bool:
        return (
            home >= self.home_goals if self.home_kind == "AT_LEAST" else home == self.home_goals
        ) and (away >= self.away_goals if self.away_kind == "AT_LEAST" else away == self.away_goals)


def _bucket(cell: Mapping[str, Any], side: str, version: str) -> tuple[int, str]:
    goals = cell[side + "_goals"]
    if type(goals) is not int or goals < 0:
        raise ValueError("invalid score bucket")
    if version == "legacy-compact-index-v1":
        if goals > 5:
            raise ValueError("invalid legacy score bucket")
        return goals, "AT_LEAST" if goals == 5 else "EXACT"
    kind, label = cell.get(side + "_bucket_kind"), cell.get(side + "_label")
    if kind not in ("EXACT", "AT_LEAST") or label != str(goals) + (
        "+" if kind == "AT_LEAST" else ""
    ):
        raise ValueError("inconsistent score bucket label")
    return goals, kind


def score_cells(cells: list[dict[str, Any]], version: str, algorithm: str) -> tuple[ScoreCell, ...]:
    if version not in ("legacy-compact-index-v1", "compact-buckets-v2"):
        raise ValueError("unsupported score matrix version")
    if version == "legacy-compact-index-v1" and algorithm not in _CHAMPION_ALGORITHMS:
        raise ValueError("unsupported legacy score interpretation")
    result = []
    for cell in cells:
        home, home_kind = _bucket(cell, "home", version)
        away, away_kind = _bucket(cell, "away", version)
        if not _valid_probability(cell["probability"]):
            raise ValueError("invalid score cell probability")
        result.append(ScoreCell(home, away, cell["probability"], home_kind, away_kind))
    return tuple(result)


def _performance_probabilities(raw: Mapping[str, Any]) -> Mapping[str, float]:
    values = dict(raw)
    if any(
        type(value) not in (int, float) or not math.isfinite(value) for value in values.values()
    ):
        raise ValueError("invalid stored performance probabilities")
    if any(
        not _valid_probability(values.get(key))
        for key in (*_OUTCOMES, "total_over_2_5", "btts_yes")
    ):
        raise ValueError("invalid stored performance probabilities")
    if abs(sum(values[key] for key in _OUTCOMES) - 1) > PROBABILITY_TOLERANCE:
        raise ValueError("invalid stored outcome probability sum")
    return MappingProxyType(values)


@dataclass(frozen=True, slots=True)
class PerformanceObservation:
    probabilities: Mapping[str, float]
    scores: tuple[ScoreCell, ...]
    home_goals: int
    away_goals: int
    kickoff_at: datetime
    knowledge_cutoff: datetime
    outcome_known_at: datetime | None

    @classmethod
    def from_source(cls, row: Mapping[str, Any]) -> PerformanceObservation:
        values = _performance_probabilities(row["probabilities"])
        if any(type(row[key]) is not int or row[key] < 0 for key in ("home_score", "away_score")):
            raise ValueError("invalid final scores")
        kickoff, cutoff = _clock(row["kickoff_at"]), _clock(row["knowledge_cutoff"])
        if cutoff >= kickoff:
            raise ValueError("public analytics requires pre-match forecast knowledge")
        return cls(
            values,
            score_cells(
                row["score_matrix"], row["score_matrix_version"], row["model_algorithm_version"]
            ),
            row["home_score"],
            row["away_score"],
            kickoff,
            cutoff,
            _clock(row["outcome_known_at"]) if row["outcome_known_at"] is not None else None,
        )


def _outcome(home: int, away: int) -> str:
    return "home" if home > away else "away" if away > home else "draw"


def _max_outcome(values: Mapping[str, float]) -> str:
    return max(_OUTCOMES, key=lambda key: values.get(key, 0))


def performance_baselines(
    records: tuple[PerformanceObservation, ...],
) -> tuple[dict[str, float], ...]:
    """Preserve the existing known-outcome sweep and inclusive knowledge boundary."""
    events = sorted(
        (
            row
            for row in records
            if row.outcome_known_at is not None and row.outcome_known_at > row.kickoff_at
        ),
        key=lambda row: row.outcome_known_at or row.kickoff_at,
    )
    counts = dict.fromkeys(_OUTCOMES, 1.0)
    baselines: list[dict[str, float]] = [{} for _ in records]
    event, total = 0, 3.0
    for index in sorted(range(len(records)), key=lambda i: records[i].knowledge_cutoff):
        while event < len(events):
            prior = events[event]
            if (
                prior.outcome_known_at is None
                or prior.outcome_known_at > records[index].knowledge_cutoff
            ):
                break
            counts[_outcome(prior.home_goals, prior.away_goals)] += 1
            total += 1
            event += 1
        baselines[index] = {key: counts[key] / total for key in _OUTCOMES}
    return tuple(baselines)


def _accumulate_outcome(
    values: dict[str, float], row: PerformanceObservation, baseline: Mapping[str, float]
) -> None:
    outcome = _outcome(row.home_goals, row.away_goals)
    values["outcome_hit_rate"] += float(_max_outcome(row.probabilities) == outcome)
    for key in _OUTCOMES:
        target = float(key == outcome)
        values["brier"] += (row.probabilities[key] - target) ** 2
        values["baseline_brier"] += (baseline[key] - target) ** 2
    values["log_loss"] -= math.log(max(row.probabilities[outcome], 1e-15))
    values["baseline_log_loss"] -= math.log(max(baseline[outcome], 1e-15))


def _accumulate_scores(values: dict[str, float], row: PerformanceObservation) -> None:
    ranked = sorted(
        row.scores, key=lambda cell: (-cell.probability, cell.home_goals, cell.away_goals)
    )
    position = next(
        (i for i, cell in enumerate(ranked) if cell.matches(row.home_goals, row.away_goals)), -1
    )
    values["exact_score_rate"] += float(
        position == 0 and ranked[0].home_kind != "AT_LEAST" and ranked[0].away_kind != "AT_LEAST"
    )
    values["top_three_score_rate"] += float(0 <= position < 3)
    values["top_five_score_rate"] += float(0 <= position < 5)
    values["total_goals_hit_rate"] += float(
        (row.probabilities["total_over_2_5"] >= 0.5) == (row.home_goals + row.away_goals > 2)
    )
    values["btts_hit_rate"] += float(
        (row.probabilities["btts_yes"] >= 0.5) == (row.home_goals > 0 and row.away_goals > 0)
    )


def _window(
    records: tuple[PerformanceObservation, ...], baselines: tuple[dict[str, float], ...], start: int
) -> dict[str, float]:
    values = dict.fromkeys(_METRICS, 0.0)
    for index in range(start, len(records)):
        _accumulate_outcome(values, records[index], baselines[index])
        _accumulate_scores(values, records[index])
    return {key: value / (len(records) - start) for key, value in values.items()}


def _season_label(kickoff: datetime) -> str:
    utc_dt = kickoff.astimezone(UTC)
    year = utc_dt.year if utc_dt.month >= 7 else utc_dt.year - 1
    return f"{year}/{str(year + 1)[-2:]}"


def _brier_skill(brier: float, baseline_brier: float) -> float | None:
    if baseline_brier <= 0:
        return None
    return 1.0 - (brier / baseline_brier)


def performance_intelligence_breakdown(
    records: tuple[PerformanceObservation, ...],
) -> dict[str, Any]:
    """Compute additive monthly series, consistency distribution, season splits, and trend."""
    if not records:
        return {
            "monthly_series": [],
            "distribution": None,
            "season_breakdown": [],
            "trend": {
                "direction": "INSUFFICIENT_DATA",
                "brier_delta": None,
                "recent_forecasts": 0,
            },
        }
    baselines = performance_baselines(records)
    by_month: dict[str, list[tuple[PerformanceObservation, dict[str, float]]]] = defaultdict(list)
    by_season: dict[str, list[tuple[PerformanceObservation, dict[str, float]]]] = defaultdict(list)
    for row, base in zip(records, baselines, strict=True):
        by_month[row.kickoff_at.astimezone(UTC).strftime("%Y-%m")].append((row, base))
        by_season[_season_label(row.kickoff_at)].append((row, base))

    monthly_series: list[dict[str, Any]] = []
    for period in sorted(by_month):
        bucket = by_month[period]
        recs = tuple(item[0] for item in bucket)
        bases = tuple(item[1] for item in bucket)
        metrics = _window(recs, bases, 0)
        monthly_series.append(
            {
                "period": period,
                "forecasts": len(recs),
                "outcome_hit_rate": metrics["outcome_hit_rate"],
                "brier": metrics["brier"],
                "baseline_brier": metrics["baseline_brier"],
                "brier_skill": _brier_skill(metrics["brier"], metrics["baseline_brier"]),
                "log_loss": metrics["log_loss"],
                "total_goals_hit_rate": metrics["total_goals_hit_rate"],
                "btts_hit_rate": metrics["btts_hit_rate"],
            }
        )

    qualifying = [item for item in monthly_series if item["forecasts"] >= 5]
    distribution: dict[str, Any] | None = None
    if len(qualifying) >= 2:
        hit_rates = [item["outcome_hit_rate"] for item in qualifying]
        briers = [item["brier"] for item in qualifying]
        skills = [item["brier_skill"] for item in qualifying if item["brier_skill"] is not None]
        distribution = {
            "periods": len(qualifying),
            "min_hit_rate": min(hit_rates),
            "median_hit_rate": statistics.median(hit_rates),
            "max_hit_rate": max(hit_rates),
            "min_brier": min(briers),
            "median_brier": statistics.median(briers),
            "max_brier": max(briers),
            "std_brier": statistics.pstdev(briers),
            "min_brier_skill": min(skills) if skills else None,
            "median_brier_skill": statistics.median(skills) if skills else None,
            "max_brier_skill": max(skills) if skills else None,
        }

    season_breakdown: list[dict[str, Any]] = []
    for season in sorted(by_season):
        bucket = by_season[season]
        recs = tuple(item[0] for item in bucket)
        bases = tuple(item[1] for item in bucket)
        metrics = _window(recs, bases, 0)
        count = len(recs)
        total_goals = sum(r.home_goals + r.away_goals for r in recs)
        over_2_5 = sum(1 for r in recs if r.home_goals + r.away_goals > 2)
        btts = sum(1 for r in recs if r.home_goals > 0 and r.away_goals > 0)
        season_breakdown.append(
            {
                "season": season,
                "forecasts": count,
                "outcome_hit_rate": metrics["outcome_hit_rate"],
                "brier": metrics["brier"],
                "baseline_brier": metrics["baseline_brier"],
                "brier_skill": _brier_skill(metrics["brier"], metrics["baseline_brier"]),
                "log_loss": metrics["log_loss"],
                "total_goals_hit_rate": metrics["total_goals_hit_rate"],
                "btts_hit_rate": metrics["btts_hit_rate"],
                "avg_goals": total_goals / count,
                "over_2_5_rate": over_2_5 / count,
                "btts_rate": btts / count,
            }
        )

    all_metrics = _window(records, baselines, 0)
    latest_metrics = _window(records, baselines, max(0, len(records) - 50))
    if len(records) < 50:
        direction = "INSUFFICIENT_DATA"
        brier_delta: float | None = None
    else:
        brier_delta = latest_metrics["brier"] - all_metrics["brier"]
        if brier_delta <= -0.01:
            direction = "IMPROVING"
        elif brier_delta >= 0.01:
            direction = "DECLINING"
        else:
            direction = "STABLE"

    return {
        "monthly_series": monthly_series,
        "distribution": distribution,
        "season_breakdown": season_breakdown,
        "trend": {
            "direction": direction,
            "brier_delta": brier_delta,
            "recent_forecasts": min(50, len(records)),
        },
    }


def performance_report(
    competition_id: str, records: tuple[PerformanceObservation, ...], *, horizon: str
) -> dict[str, Any]:
    result = {
        "competition_id": competition_id,
        "analytics_policy_version": POLICY_VERSION,
        "analytics_horizon": horizon or "LATEST",
        "rating": "UNRATED",
        "forecasts": len(records),
        **dict.fromkeys(
            (
                *_METRICS,
                "latest_fifty_brier",
                "latest_fifty_log_loss",
                "latest_fifty_baseline_brier",
                "latest_fifty_baseline_log_loss",
            )
        ),
    }
    if not records:
        return result
    baselines = performance_baselines(records)
    all_records = _window(records, baselines, 0)
    latest = _window(records, baselines, max(0, len(records) - 50))
    result.update(all_records)
    result.update(
        latest_fifty_brier=latest["brier"],
        latest_fifty_log_loss=latest["log_loss"],
        latest_fifty_baseline_brier=latest["baseline_brier"],
        latest_fifty_baseline_log_loss=latest["baseline_log_loss"],
    )
    result["rating"] = league_rating(
        total_forecasts=len(records),
        brier=all_records["brier"],
        log_loss=all_records["log_loss"],
        baseline_brier=all_records["baseline_brier"],
        baseline_log_loss=all_records["baseline_log_loss"],
        recent_brier=latest["brier"],
        recent_log_loss=latest["log_loss"],
        recent_baseline_brier=latest["baseline_brier"],
        recent_baseline_log_loss=latest["baseline_log_loss"],
    ).value
    return result


# Headline binary selections whose history is summarised. Each settled match
# contributes once to every row, so the rows are correlated, not independent.
RELIABILITY_SELECTIONS: tuple[tuple[str, tuple[tuple[str, Any], ...], str], ...] = (
    ("RESULT_1X2", (), "HOME"),
    ("RESULT_1X2", (), "DRAW"),
    ("RESULT_1X2", (), "AWAY"),
    ("DOUBLE_CHANCE", (), "HOME_OR_DRAW"),
    ("DOUBLE_CHANCE", (), "AWAY_OR_DRAW"),
    ("DOUBLE_CHANCE", (), "HOME_OR_AWAY"),
    ("BTTS", (), "YES"),
    ("TOTAL_GOALS", (("line", 1.5),), "OVER"),
    ("TOTAL_GOALS", (("line", 2.5),), "OVER"),
    ("TOTAL_GOALS", (("line", 3.5),), "OVER"),
    ("CLEAN_SHEET", (("team", "HOME"),), "YES"),
    ("CLEAN_SHEET", (("team", "AWAY"),), "YES"),
)
RELIABILITY_BINS = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)
MINIMUM_RELIABILITY_SAMPLE = 50
SMALL_RELIABILITY_SAMPLE = 200


def _wanted_markets() -> list[Any]:
    keys = {(market_id, parameters) for market_id, parameters, _ in RELIABILITY_SELECTIONS}
    return [m for m in score_markets() if (m.market_id, m.parameters) in keys]


def market_reliability(
    competition_id: str, records: tuple[PerformanceObservation, ...]
) -> dict[str, Any]:
    """How often headline selections happened against what the forecasts said.

    Only selections with an exact probability are scored; a selection shown as
    a range is excluded and counted rather than replaced by a midpoint.
    """
    markets = _wanted_markets()
    wanted = {(m, p, k) for m, p, k in RELIABILITY_SELECTIONS}
    observations: dict[tuple[Any, ...], list[tuple[float, float]]] = {key: [] for key in wanted}
    excluded = dict.fromkeys(wanted, 0)
    inconsistent = 0
    for row in records:
        settled = ScoreGrid.from_buckets(((row.home_goals, "EXACT", row.away_goals, "EXACT", 1.0),))
        try:
            grid = ScoreGrid.from_buckets(
                (c.home_goals, c.home_kind, c.away_goals, c.away_kind, c.probability)
                for c in row.scores
            )
            projected = project_score_markets(grid, row.probabilities, markets)
        except ValueError:
            # A stored grid that does not sum to one or contradicts its published
            # probabilities is reported, never scored with a repaired value.
            inconsistent += 1
            continue
        outcomes = project_score_markets(settled, None, markets)
        for market, actual in zip(projected, outcomes, strict=True):
            parameters = tuple(market["parameters"].items())
            for selection, result in zip(market["selections"], actual["selections"], strict=True):
                key = (market["market_id"], parameters, selection["key"])
                if key not in wanted:
                    continue
                if not selection["exact"]:
                    excluded[key] += 1
                    continue
                observations[key].append((selection["probability"], result["probability"]))
    rows = []
    for market_id, parameters, selection_key in RELIABILITY_SELECTIONS:
        values = observations[(market_id, parameters, selection_key)]
        count = len(values)
        rows.append(
            {
                "market_id": market_id,
                "parameters": dict(parameters),
                "selection": selection_key,
                "matches": count,
                "excluded_ranges": excluded[(market_id, parameters, selection_key)],
                "sample": "INSUFFICIENT"
                if count < MINIMUM_RELIABILITY_SAMPLE
                else "SMALL"
                if count < SMALL_RELIABILITY_SAMPLE
                else "ADEQUATE",
                "mean_probability": math.fsum(p for p, _ in values) / count if count else None,
                "observed_rate": math.fsum(o for _, o in values) / count if count else None,
                "brier": math.fsum((p - o) ** 2 for p, o in values) / count if count else None,
                "bins": [
                    {
                        "lower": low,
                        "upper": high,
                        "matches": len(inside),
                        "mean_probability": math.fsum(p for p, _ in inside) / len(inside),
                        "observed_rate": math.fsum(o for _, o in inside) / len(inside),
                    }
                    for low, high in zip(RELIABILITY_BINS, RELIABILITY_BINS[1:], strict=False)
                    if (
                        inside := [
                            (p, o)
                            for p, o in values
                            if low <= p < high or (high == 1.0 and p == 1.0)
                        ]
                    )
                ],
            }
        )
    return {
        "competition_id": competition_id,
        "analytics_policy_version": POLICY_VERSION,
        "matches": len(records),
        "inconsistent_forecasts": inconsistent,
        "dependence": "Each settled match counts once in every row. Rows are correlated "
        "and are not independent evidence.",
        "selections": rows,
    }


_SELECTIONS = {
    "HOME_WIN": "home",
    "DRAW": "draw",
    "AWAY_WIN": "away",
    "BTTS_YES": "btts_yes",
    "TOTAL_OVER_1_5": "total_over_1_5",
    "TOTAL_OVER_2_5": "total_over_2_5",
    "TOTAL_UNDER_2_5": "total_under_2_5",
    "TOTAL_UNDER_3_5": "total_under_3_5",
}


def _lookup_total_goals_probability(selection: str, values: Mapping[str, float]) -> float | None:
    direct = values.get(selection.lower())
    if direct is not None:
        return direct
    if selection.startswith("TOTAL_OVER_"):
        opposite = values.get(f"total_under_{selection.removeprefix('TOTAL_OVER_').lower()}")
        return None if opposite is None else 1.0 - opposite
    if selection.startswith("TOTAL_UNDER_"):
        opposite = values.get(f"total_over_{selection.removeprefix('TOTAL_UNDER_').lower()}")
        return None if opposite is None else 1.0 - opposite
    return None


_CLEAN_SHEET_MAP: dict[tuple[str, str], tuple[str, bool]] = {
    ("CLEAN_SHEET", "HOME_YES"): ("home_clean_sheet", False),
    ("CLEAN_SHEET", "HOME_NO"): ("home_clean_sheet", True),
    ("CLEAN_SHEET", "AWAY_YES"): ("away_clean_sheet", False),
    ("CLEAN_SHEET", "AWAY_NO"): ("away_clean_sheet", True),
    ("TEAM_TO_SCORE", "HOME_YES"): ("away_clean_sheet", True),
    ("TEAM_TO_SCORE", "HOME_NO"): ("away_clean_sheet", False),
    ("TEAM_TO_SCORE", "AWAY_YES"): ("home_clean_sheet", True),
    ("TEAM_TO_SCORE", "AWAY_NO"): ("home_clean_sheet", False),
}


def _lookup_selection_probability(
    market: str, selection: str, values: Mapping[str, float]
) -> float | None:
    if selection in ("HOME_OR_DRAW", "DRAW_OR_AWAY", "HOME_OR_AWAY"):
        first, second = (
            ("home", "draw")
            if selection == "HOME_OR_DRAW"
            else ("draw", "away")
            if selection == "DRAW_OR_AWAY"
            else ("home", "away")
        )
        return values[first] + values[second] if first in values and second in values else None
    if selection == "BTTS_NO":
        btts_yes = values.get("btts_yes")
        return None if btts_yes is None else 1.0 - btts_yes
    if selection.startswith(("TOTAL_OVER_", "TOTAL_UNDER_")):
        return _lookup_total_goals_probability(selection, values)
    if cs_spec := _CLEAN_SHEET_MAP.get((market, selection)):
        key, invert = cs_spec
        prob = values.get(key)
        return None if prob is None else (1.0 - prob if invert else prob)
    if market == "DRAW_NO_BET" and selection in {"HOME", "AWAY"}:
        home_p, away_p = values.get("home"), values.get("away")
        if home_p is None or away_p is None or (home_p + away_p) <= 0:
            return None
        return (home_p if selection == "HOME" else away_p) / (home_p + away_p)
    return values.get(_SELECTIONS.get(selection, ""))


def selection_agreement(
    market: str, selection: str, values: Mapping[str, float]
) -> tuple[float | None, str]:
    # The public policy permits selection-only lookup even with a legacy market tag.
    # domain.agreement_for_selection has a different, market-specific contract.
    selection = selection.strip().upper()
    probability = _lookup_selection_probability(market, selection, values)
    if not _valid_probability(probability):
        return None, "UNABLE_TO_EVALUATE"
    assert probability is not None
    if probability >= 0.5 and (
        market != "RESULT_1X2" or probability >= values.get(_max_outcome(values), 0)
    ):
        return probability, "AGREES"
    return probability, "WEAK_SUPPORT" if probability >= 0.4 else "DISAGREES"


def summarize_form(matches: tuple[dict[str, Any], ...]) -> dict[str, Any] | None:
    if not matches:
        return None
    goals_for = sum(row["goals_for"] for row in matches)
    goals_against = sum(row["goals_against"] for row in matches)
    return {
        "recent_matches": len(matches),
        "goals_for": goals_for,
        "goals_against": goals_against,
        "average_goals_for": goals_for / len(matches),
        "average_goals_against": goals_against / len(matches),
    }


def summarize_h2h(matches: tuple[dict[str, Any], ...]) -> dict[str, int]:
    return {
        "meetings": len(matches),
        "home_wins": sum(row["home_goals"] > row["away_goals"] for row in matches),
        "draws": sum(row["home_goals"] == row["away_goals"] for row in matches),
        "away_wins": sum(row["home_goals"] < row["away_goals"] for row in matches),
        "home_goals": sum(row["home_goals"] for row in matches),
        "away_goals": sum(row["away_goals"] for row in matches),
    }
