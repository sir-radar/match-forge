"""Rivalry forecast-error study (display labels only; never a model input).

Decision rule, frozen on 2026-11-15 before the first run and unchanged: an
uncertainty indicator for rivalries is supported only with at least 300
qualifying rivalry fixtures, at least 100 in each chronological half, and a
competition-stratified excess log loss and Brier score whose 95% bootstrap
intervals are above zero in both halves. Otherwise no indicator is published.

Qualifying fixture: FINISHED with a REGULATION_90 score and a MatchForge 1X2
forecast created before kickoff with a knowledge cutoff no later than kickoff
(the latest such forecast). Leakage rule (v2): a fixture counts as a rivalry only
when the rivalry was verified and both teams were linked before that forecast
was created. Rivalries recognised later are reported separately as hindsight and
are left out of both comparison groups.
"""

from __future__ import annotations

import math
import random
import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import Connection
from psycopg.types.json import Jsonb

STUDY = "rivalry-uncertainty-v2"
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
    hindsight: bool
    log_loss: float
    brier: float
    top_probability: float
    top_correct: bool


def _scores(probabilities: dict[str, float], outcome: str) -> tuple[float, float]:
    keys = ("home", "draw", "away")
    log_loss = -math.log(max(probabilities[outcome], EPSILON))
    brier = sum((probabilities[key] - (key == outcome)) ** 2 for key in keys)
    return log_loss, brier


QUALIFIED_FIXTURES = """
    SELECT DISTINCT ON (pf.fixture_id)
           pf.kickoff_at::text, pf.competition_id::text, pf.home_score, pf.away_score,
           f.probabilities, r.rivalry_id IS NOT NULL,
           COALESCE(d.reviewed_at < f.created_at AND links.known_at < f.created_at, false)
    FROM football.product_fixtures pf
    JOIN football.product_competitions pc ON pc.competition_id = pf.competition_id
    JOIN football.product_prematch_forecasts f ON f.fixture_id = pf.fixture_id
    LEFT JOIN LATERAL football.fixture_rivalry(
        pf.home_team_id, pf.away_team_id, pf.kickoff_at, pc.competition_type, pc.name) r ON true
    LEFT JOIN football.rivalry_definitions d ON d.rivalry_id = r.rivalry_id
    LEFT JOIN LATERAL (
        SELECT max(b.decided_at) AS known_at FROM football.rivalry_team_bindings b
        WHERE b.status = 'ACTIVE' AND b.team_id IN (pf.home_team_id, pf.away_team_id)
    ) links ON true
    WHERE pf.status = 'FINISHED' AND pf.result_score_basis = 'REGULATION_90'
      AND pf.home_score IS NOT NULL AND pf.away_score IS NOT NULL
      AND f.created_at < pf.kickoff_at AND f.knowledge_cutoff <= pf.kickoff_at
      AND football.product_competition_scope(pc.competition_type, pc.name) IN ('LEAGUE','CUP')
    ORDER BY pf.fixture_id, f.created_at DESC, f.forecast_id DESC"""


def load_rows(connection: Connection[Any]) -> list[Row]:
    rows = []
    for (
        kickoff,
        competition,
        home_score,
        away_score,
        probabilities,
        rivalry,
        known,
    ) in connection.execute(QUALIFIED_FIXTURES):
        outcome = (
            "home" if home_score > away_score else "away" if away_score > home_score else "draw"
        )
        values = {key: float(probabilities[key]) for key in ("home", "draw", "away")}
        if abs(sum(values.values()) - 1) > 1e-6:
            continue
        log_loss, brier = _scores(values, outcome)
        top = max(values, key=lambda key: values[key])
        rows.append(
            Row(
                kickoff,
                competition,
                bool(rivalry and known),
                bool(rivalry and not known),
                log_loss,
                brier,
                values[top],
                top == outcome,
            )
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


def summarize(all_rows: Sequence[Row]) -> dict[str, Any]:
    def group(selected: Sequence[Row]) -> dict[str, Any]:
        if not selected:
            return {"n": 0}
        return {
            "n": len(selected),
            "log_loss": round(statistics.fmean(r.log_loss for r in selected), 5),
            "brier": round(statistics.fmean(r.brier for r in selected), 5),
            "calibration": calibration(selected),
        }

    rows = [row for row in all_rows if not row.hindsight]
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
        "hindsight_rivalry": group([r for r in all_rows if r.hindsight]),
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


MIN_GROWTH = 25


def run_if_due(connection: Connection[Any], actor: str) -> dict[str, Any]:
    """Rerun the study only when qualifying rivalry evidence has grown meaningfully.

    The first run always records a baseline. Afterwards a rerun needs at least
    MIN_GROWTH more qualifying rivalry fixtures than the last recorded run.
    """
    rows = load_rows(connection)
    current = sum(row.rivalry for row in rows)
    last = connection.execute(
        "SELECT (after->>'rivalry_fixtures')::int FROM football.rivalry_events "
        "WHERE subject_type='STUDY' ORDER BY event_id DESC LIMIT 1"
    ).fetchone()
    if last is not None and current < last[0] + MIN_GROWTH:
        return {
            "status": "SKIPPED",
            "rivalry_fixtures": current,
            "next_run_at": last[0] + MIN_GROWTH,
        }
    result = summarize(rows)
    record = {
        "study": STUDY,
        "verdict": result["verdict"],
        "rivalry_fixtures": current,
        "hindsight_rivalry_fixtures": result["hindsight_rivalry"]["n"],
        "qualified_fixtures": result["qualified_fixtures"],
        "result": result,
    }
    connection.execute(
        "INSERT INTO football.rivalry_events (subject_type,subject_id,action,actor,after) "
        "VALUES ('STUDY',%s,%s,%s,%s)",
        (STUDY, result["verdict"], actor, Jsonb(record)),
    )
    return {"status": "RECORDED", "verdict": result["verdict"], "rivalry_fixtures": current}
