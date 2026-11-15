"""Phase 2 feasibility study: do verified rivalry fixtures show different forecast error?

Read-only. It never changes forecasts or the registry, and its result never feeds
a model. Rivalry membership is a static registry fact, not outcome information.

Frozen before the first run (2026-11-15). An uncertainty indicator for rivalries
is supported only if ALL hold:

1. At least 300 qualified rivalry fixtures, with at least 100 in each
   chronological half (split at the median kickoff of all qualified fixtures).
2. The competition-stratified excess log loss of rivalry fixtures over
   non-rivalry fixtures has a 95% bootstrap interval above zero in both halves.
3. The same holds for the multiclass Brier score.

Otherwise the result is NOT_SUPPORTED (or INSUFFICIENT_EVIDENCE when rule 1
fails) and no indicator is published; DERBY never implies UNPREDICTABLE.

Qualified fixture: FINISHED with a REGULATION_90 score and a MatchForge 1X2
forecast created before kickoff with a knowledge cutoff no later than kickoff.
The latest such forecast is used, one per fixture.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
from football.rivalries.bindings import Club, load_candidate_teams, match_teams
from football.rivalries.registry import DEFAULT_REGISTRY_PATH, load_registry, normalized_aliases

MIN_RIVALRY = 300
MIN_PER_HALF = 100
BOOTSTRAP = 2000
SEED = 20261115
EPSILON = 1e-15


@dataclass(frozen=True)
class Row:
    kickoff: str
    competition: str
    rivalry: bool
    log_loss: float
    brier: float
    top_probability: float
    top_correct: bool


def _scores(probabilities: dict[str, float], outcome: str) -> tuple[float, float]:
    keys = ("home", "draw", "away")
    log_loss = -math.log(max(probabilities[outcome], EPSILON))
    brier = sum((probabilities[key] - (key == outcome)) ** 2 for key in keys)
    return log_loss, brier


def _rivalry_pairs(
    connection: psycopg.Connection[Any],
) -> tuple[dict[UUID, str], set[frozenset[str]]]:
    registry = load_registry(DEFAULT_REGISTRY_PATH)
    clubs = [
        Club(club["club_key"], club["country"], frozenset(normalized_aliases(club)))
        for club in registry.clubs
    ]
    aliases = frozenset().union(*(club.normalized_aliases for club in clubs))
    matches, _ = match_teams(clubs, load_candidate_teams(connection, aliases))
    team_club = {match.team_id: match.club_key for match in matches}
    pairs = {
        frozenset(item["club_keys"])
        for item in registry.rivalries
        if item["review_status"] == "VERIFIED"
    }
    return team_club, pairs


def load_rows(connection: psycopg.Connection[Any]) -> list[Row]:
    team_club, pairs = _rivalry_pairs(connection)
    query = """
        SELECT DISTINCT ON (pf.fixture_id)
               pf.kickoff_at::text, pf.competition_id::text, pf.home_team_id, pf.away_team_id,
               pf.home_score, pf.away_score, f.probabilities
        FROM football.product_fixtures pf
        JOIN football.product_competitions pc ON pc.competition_id = pf.competition_id
        JOIN football.product_prematch_forecasts f ON f.fixture_id = pf.fixture_id
        WHERE pf.status = 'FINISHED' AND pf.result_score_basis = 'REGULATION_90'
          AND pf.home_score IS NOT NULL AND pf.away_score IS NOT NULL
          AND f.created_at < pf.kickoff_at AND f.knowledge_cutoff <= pf.kickoff_at
          AND football.product_competition_scope(pc.competition_type, pc.name) IN ('LEAGUE','CUP')
        ORDER BY pf.fixture_id, f.created_at DESC, f.forecast_id DESC"""
    rows = []
    for (
        kickoff,
        competition,
        home,
        away,
        home_score,
        away_score,
        probabilities,
    ) in connection.execute(query):
        outcome = (
            "home" if home_score > away_score else "away" if away_score > home_score else "draw"
        )
        values = {key: float(probabilities[key]) for key in ("home", "draw", "away")}
        if abs(sum(values.values()) - 1) > 1e-6:
            continue
        home_club, away_club = team_club.get(home), team_club.get(away)
        rivalry = (
            home_club is not None
            and away_club is not None
            and frozenset((home_club, away_club)) in pairs
        )
        log_loss, brier = _scores(values, outcome)
        top = max(values, key=lambda key: values[key])
        rows.append(
            Row(kickoff, competition, rivalry, log_loss, brier, values[top], top == outcome)
        )
    return sorted(rows, key=lambda row: row.kickoff)


def stratified_excess(rows: Sequence[Row], metric: str) -> float | None:
    """Mean of (rivalry metric - non-rivalry mean in the same competition)."""
    baseline: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        if not row.rivalry:
            baseline[row.competition].append(getattr(row, metric))
    deltas = [
        getattr(row, metric) - statistics.fmean(baseline[row.competition])
        for row in rows
        if row.rivalry and len(baseline[row.competition]) >= 10
    ]
    return statistics.fmean(deltas) if deltas else None


def bootstrap(rows: Sequence[Row], metric: str, rng: random.Random) -> dict[str, Any]:
    point = stratified_excess(rows, metric)
    if point is None:
        return {"estimate": None, "interval": None}
    draws = []
    for _ in range(BOOTSTRAP):
        value = stratified_excess([rows[rng.randrange(len(rows))] for _ in rows], metric)
        if value is not None:
            draws.append(value)
    draws.sort()
    low, high = draws[int(0.025 * len(draws))], draws[int(0.975 * len(draws)) - 1]
    return {"estimate": round(point, 5), "interval": [round(low, 5), round(high, 5)]}


def calibration(rows: Sequence[Row]) -> list[dict[str, Any]]:
    bins: dict[int, list[Row]] = defaultdict(list)
    for row in rows:
        bins[min(int(row.top_probability * 10), 9)].append(row)
    return [
        {
            "bin": f"{index / 10:.1f}-{(index + 1) / 10:.1f}",
            "n": len(items),
            "mean_probability": round(statistics.fmean(r.top_probability for r in items), 4),
            "hit_rate": round(sum(r.top_correct for r in items) / len(items), 4),
        }
        for index, items in sorted(bins.items())
    ]


def summarize(rows: Sequence[Row]) -> dict[str, Any]:
    def group(selected: Sequence[Row]) -> dict[str, Any]:
        if not selected:
            return {"n": 0}
        return {
            "n": len(selected),
            "log_loss": round(statistics.fmean(r.log_loss for r in selected), 5),
            "brier": round(statistics.fmean(r.brier for r in selected), 5),
            "calibration": calibration(selected),
        }

    rng = random.Random(SEED)
    middle = rows[len(rows) // 2].kickoff if rows else ""
    halves = {
        "early": [r for r in rows if r.kickoff < middle],
        "late": [r for r in rows if r.kickoff >= middle],
    }
    result: dict[str, Any] = {
        "qualified_fixtures": len(rows),
        "first_kickoff": rows[0].kickoff if rows else None,
        "last_kickoff": rows[-1].kickoff if rows else None,
        "rivalry": group([r for r in rows if r.rivalry]),
        "non_rivalry": group([r for r in rows if not r.rivalry]),
        "halves": {},
    }
    for name, half in halves.items():
        result["halves"][name] = {
            "rivalry_n": sum(r.rivalry for r in half),
            "excess_log_loss": bootstrap(half, "log_loss", rng),
            "excess_brier": bootstrap(half, "brier", rng),
        }
    result["verdict"] = verdict(result)
    return result


def verdict(result: dict[str, Any]) -> str:
    halves = result["halves"].values()
    if result["rivalry"]["n"] < MIN_RIVALRY or any(h["rivalry_n"] < MIN_PER_HALF for h in halves):
        return "INSUFFICIENT_EVIDENCE"
    supported = all(
        h[metric]["interval"] is not None and h[metric]["interval"][0] > 0
        for h in halves
        for metric in ("excess_log_loss", "excess_brier")
    )
    return "SUPPORTED" if supported else "NOT_SUPPORTED"


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 2 rivalry forecast-error feasibility study")
    parser.add_argument("--database-url", required=True)
    args = parser.parse_args()
    with psycopg.connect(args.database_url) as connection:
        connection.read_only = True
        rows = load_rows(connection)
    print(
        json.dumps(
            {
                "study": "rivalry-uncertainty-v1",
                "rules": {
                    "min_rivalry_fixtures": MIN_RIVALRY,
                    "min_per_half": MIN_PER_HALF,
                    "bootstrap": BOOTSTRAP,
                    "seed": SEED,
                },
                **summarize(rows),
            },
            indent=1,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
