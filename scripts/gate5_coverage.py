"""Gate 5 phases 3-4: alternative provider coverage for served verified fixtures (read-only).

Two cohorts of verified, served (non-duplicate) fixtures:

* ``overdue``: past kickoff (3 h to ``--days`` days ago), still unfinished, mapped only
  to API-Football. Splits by the API-Football free-plan window
  (``MATCHFORGE_API_FOOTBALL_RECOVERY_WINDOW_DAYS``, default 1) and the reserve hold.
* ``in_play``: fixtures some provider observed LIVE or HALF_TIME in the last
  ``--live-days`` days. Measures FotMob and PitchAPI binding per fixture.

For each fixture it looks for FotMob and PitchAPI matches (latest observation per
provider match) within 30 minutes of the kickoff whose teams match by trusted mapping
or normalized name, and classifies the coverage gap:

* ``BOUND``: the provider match is already bound to this fixture.
* ``CANDIDATE_QUALIFIED``: one provider match; the Resolution Center's own
  ``preview_reviewed_mapping`` qualifies binding it. A ``RESOLVE_DUPLICATE`` request is
  emitted (still to be previewed and approved in the Resolution Center).
* ``CANDIDATE_REFUSED``: one provider match, but the reviewed-mapping rules refuse it.
* ``CANDIDATE_BOUND_ELSEWHERE``: the provider match is bound to another fixture.
* ``AMBIGUOUS``: several provider matches fit.
* ``ONE_SIDE_ONLY``: only one team matches (team identity gap).
* ``PROVIDER_ABSENT``: no provider match near the kickoff with either team.

Nothing is written to the database. Usage:
  uv run python -m scripts.gate5_coverage --data-root DIR --output-dir DIR
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
from football.product.domain import normalize_team_name
from football.product.operational_provider_sync import OperationalProviderSync

TOLERANCE = timedelta(minutes=30)
PROVIDERS = ("fotmob", "pitchapi")

_SERVED = """
NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
            WHERE r.member_fixture_id = f.fixture_id AND r.active
              AND r.representative_fixture_id <> r.member_fixture_id)
"""

_OVERDUE = f"""
SELECT f.fixture_id, f.kickoff_at, f.status, c.name, c.geographic_scope, ht.name, at.name,
       f.home_team_id, f.away_team_id,
       (SELECT s.outcome FROM football.product_result_recovery_state s
         WHERE s.fixture_id = f.fixture_id AND s.provider_code = 'api_football') AS recovery
FROM football.product_effective_fixtures f
JOIN football.product_competitions c ON c.competition_id = f.competition_id
JOIN football.product_teams ht ON ht.team_id = f.home_team_id
JOIN football.product_teams at ON at.team_id = f.away_team_id
WHERE f.kickoff_at < now() - interval '3 hours'
  AND f.kickoff_at > now() - make_interval(days => %(days)s)
  AND f.status IN ('SCHEDULED','LIVE','HALF_TIME','SUSPENDED','INTERRUPTED')
  AND f.identity_status = 'VERIFIED' AND {_SERVED}
  AND EXISTS (SELECT 1 FROM football.match_provider_mappings m
              JOIN football.providers p ON p.id = m.provider_id
              WHERE m.match_id = f.fixture_id AND m.valid_to IS NULL AND p.code = 'api_football')
  AND NOT EXISTS (SELECT 1 FROM football.match_provider_mappings m
              JOIN football.providers p ON p.id = m.provider_id
              WHERE m.match_id = f.fixture_id AND m.valid_to IS NULL AND p.code <> 'api_football')
"""

_IN_PLAY = f"""
SELECT f.fixture_id, f.kickoff_at, f.status, c.name, c.geographic_scope, ht.name, at.name,
       f.home_team_id, f.away_team_id, NULL
FROM football.product_effective_fixtures f
JOIN football.product_competitions c ON c.competition_id = f.competition_id
JOIN football.product_teams ht ON ht.team_id = f.home_team_id
JOIN football.product_teams at ON at.team_id = f.away_team_id
WHERE f.identity_status = 'VERIFIED' AND {_SERVED}
  AND f.fixture_id IN (
      SELECT canonical_fixture_id FROM football.product_provider_fixture_observations
      WHERE canonical_status IN ('LIVE','HALF_TIME')
        AND observed_at > now() - make_interval(days => %(live_days)s)
        AND canonical_fixture_id IS NOT NULL)
"""

_OBSERVATIONS = """
SELECT DISTINCT ON (o.provider_code, o.provider_match_id)
       o.provider_code, o.provider_match_id, o.kickoff_at, o.provider_home_team_id,
       o.provider_home_team_name, o.provider_away_team_id, o.provider_away_team_name,
       o.canonical_fixture_id, o.canonical_status, o.home_score, o.away_score,
       o.source_snapshot_id, o.provider_competition_name
FROM football.product_provider_fixture_observations o
WHERE o.provider_code = ANY(%(providers)s)
  AND o.kickoff_at BETWEEN %(earliest)s AND %(latest)s
ORDER BY o.provider_code, o.provider_match_id, o.observed_at DESC, o.observation_id DESC
"""

_MAPPED_TEAMS = """
SELECT p.code, tm.provider_team_id, tm.effective_team_id
FROM football.product_effective_team_mappings tm
JOIN football.providers p ON p.id = tm.provider_id
WHERE p.code = ANY(%s) AND tm.valid_to IS NULL
  AND football.product_mapping_trusted('team', tm.id, tm.effective_team_id)
"""

_BOUND = """
SELECT DISTINCT o.canonical_fixture_id, o.provider_code
FROM football.product_provider_fixture_observations o
WHERE o.canonical_fixture_id = ANY(%s::uuid[]) AND o.provider_code = ANY(%s)
"""


def _side(
    name: str | None, provider_team: str | None, mapped: Any, team: Any, team_name: str
) -> bool:
    if mapped is not None:
        return bool(mapped == team)
    return bool(name) and normalize_team_name(name or "") == normalize_team_name(team_name)


def _match(
    fixture: tuple[Any, ...],
    observations: list[tuple[Any, ...]],
    mapped: dict[tuple[str, str], Any],
) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    both, one = [], []
    for obs in observations:
        if abs(obs[2] - fixture[1]) > TOLERANCE:
            continue
        home = _side(obs[4], obs[3], mapped.get((obs[0], obs[3])), fixture[7], fixture[5])
        away = _side(obs[6], obs[5], mapped.get((obs[0], obs[5])), fixture[8], fixture[6])
        if home and away:
            both.append(obs)
        elif home or away:
            one.append(obs)
    return both, one


def _classify(
    connection: psycopg.Connection[Any],
    syncs: dict[str, OperationalProviderSync],
    fixture: tuple[Any, ...],
    provider: str,
    candidates: list[tuple[Any, ...]],
    one_side: list[tuple[Any, ...]],
    bound: set[tuple[Any, str]],
) -> dict[str, Any]:
    if (fixture[0], provider) in bound:
        return {"status": "BOUND"}
    if len(candidates) > 1:
        return {"status": "AMBIGUOUS", "matches": [c[1] for c in candidates]}
    if not candidates:
        return {"status": "ONE_SIDE_ONLY" if one_side else "PROVIDER_ABSENT"}
    obs = candidates[0]
    result: dict[str, Any] = {
        "provider_match_id": obs[1],
        "provider_text": f"{obs[4]} v {obs[6]} ({obs[12]}), {obs[2]:%Y-%m-%d %H:%M} UTC, "
        f"{obs[8]}" + ("" if obs[9] is None else f" {obs[9]}-{obs[10]}"),
        "provider_final": obs[8] == "FINISHED" and obs[9] is not None,
        "exact_kickoff": obs[2] == fixture[1],
        "source_snapshot_id": str(obs[11]),
    }
    if obs[7] is not None and obs[7] != fixture[0]:
        return {**result, "status": "CANDIDATE_BOUND_ELSEWHERE", "bound_to": str(obs[7])}
    try:
        with connection.transaction():
            syncs[provider].preview_reviewed_mapping(obs[1], fixture[0], source_snapshot_id=obs[11])
        return {**result, "status": "CANDIDATE_QUALIFIED"}
    except (psycopg.Error, ValueError, RuntimeError) as error:
        return {
            **result,
            "status": "CANDIDATE_REFUSED",
            "reason": str(error).splitlines()[0][:300],
        }


def _cohort(
    connection: psycopg.Connection[Any],
    syncs: dict[str, OperationalProviderSync],
    fixtures: list[tuple[Any, ...]],
    mapped: dict[tuple[str, str], Any],
) -> list[dict[str, Any]]:
    if not fixtures:
        return []
    observations = connection.execute(
        _OBSERVATIONS,
        {
            "providers": list(PROVIDERS),
            "earliest": min(f[1] for f in fixtures) - TOLERANCE,
            "latest": max(f[1] for f in fixtures) + TOLERANCE,
        },
    ).fetchall()
    by_provider_hour: dict[tuple[str, datetime], list[tuple[Any, ...]]] = defaultdict(list)
    for obs in observations:
        by_provider_hour[(obs[0], obs[2].replace(minute=0, second=0, microsecond=0))].append(obs)
    bound = set(connection.execute(_BOUND, ([f[0] for f in fixtures], list(PROVIDERS))).fetchall())
    rows = []
    for fixture in fixtures:
        hour = fixture[1].replace(minute=0, second=0, microsecond=0)
        entry: dict[str, Any] = {
            "fixture_id": str(fixture[0]),
            "fixture": f"{fixture[5]} v {fixture[6]} ({fixture[3]}, {fixture[4]}), "
            f"{fixture[1]:%Y-%m-%d %H:%M} UTC, {fixture[2]}",
            "kickoff_at": fixture[1].isoformat(),
            "competition": f"{fixture[3]} ({fixture[4]})",
            "api_football_recovery": fixture[9],
        }
        for provider in PROVIDERS:
            nearby = [
                obs
                for delta in (-1, 0, 1)
                for obs in by_provider_hour.get((provider, hour + timedelta(hours=delta)), [])
            ]
            both, one = _match(fixture, nearby, mapped)
            entry[provider] = _classify(connection, syncs, fixture, provider, both, one, bound)
        rows.append(entry)
    return rows


def _requests(rows: list[dict[str, Any]], purpose: str) -> list[dict[str, Any]]:
    requests = []
    for row in rows:
        for provider in PROVIDERS:
            item = row[provider]
            if item["status"] == "CANDIDATE_QUALIFIED" and item["exact_kickoff"]:
                requests.append(
                    {
                        "case_key": f"fixture:{provider}:{item['provider_match_id']}",
                        "action": "RESOLVE_DUPLICATE",
                        "purpose": purpose,
                        "candidate": {
                            "fixture_id": row["fixture_id"],
                            "source_snapshot_id": item["source_snapshot_id"],
                        },
                        "reason": f"{provider} match {item['provider_text']} is the verified "
                        f"fixture {row['fixture']} by trusted or exact-name teams at the exact "
                        "kickoff; the reviewed-mapping rules qualify it"
                        + ("; it carries a final result" if item["provider_final"] else ""),
                    }
                )
    return requests


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {"fixtures": len(rows)}
    for provider in PROVIDERS:
        result[provider] = dict(Counter(r[provider]["status"] for r in rows).most_common())
        result[f"{provider}_finals_qualified"] = sum(
            1
            for r in rows
            if r[provider]["status"] == "CANDIDATE_QUALIFIED" and r[provider]["provider_final"]
        )
    result["any_alternative_bound_or_qualified"] = sum(
        1
        for r in rows
        if any(r[p]["status"] in {"BOUND", "CANDIDATE_QUALIFIED"} for p in PROVIDERS)
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--live-days", type=int, default=3)
    parser.add_argument("--plan-window-days", type=int, default=1)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
        connection.execute("SET default_transaction_read_only = on")
        with connection.transaction(force_rollback=True):
            syncs = {
                p: OperationalProviderSync(connection, args.data_root, provider_code=p)
                for p in PROVIDERS
            }
            mapped = {
                (code, team): canonical
                for code, team, canonical in connection.execute(
                    _MAPPED_TEAMS, (list(PROVIDERS),)
                ).fetchall()
            }
            overdue = _cohort(
                connection,
                syncs,
                connection.execute(_OVERDUE, {"days": args.days}).fetchall(),
                mapped,
            )
            in_play = _cohort(
                connection,
                syncs,
                connection.execute(_IN_PLAY, {"live_days": args.live_days}).fetchall(),
                mapped,
            )
            clock = connection.execute("SELECT (now() AT TIME ZONE 'UTC')::date").fetchone()
            assert clock is not None
            today = clock[0]
    window_start = today - timedelta(days=args.plan_window_days)
    for row in overdue:
        row["inside_plan_window"] = datetime.fromisoformat(row["kickoff_at"]).date() >= window_start
    report: dict[str, Any] = {
        "overdue_api_football_only": {
            **_summary(overdue),
            "outside_plan_window": sum(1 for r in overdue if not r["inside_plan_window"]),
            "inside_plan_window": sum(1 for r in overdue if r["inside_plan_window"]),
            "reserve_hold": sum(
                1 for r in overdue if r["api_football_recovery"] == "PROVIDER_RATE_LIMITED"
            ),
            "by_competition_without_alternative": dict(
                Counter(
                    r["competition"]
                    for r in overdue
                    if all(r[p]["status"] == "PROVIDER_ABSENT" for p in PROVIDERS)
                ).most_common(25)
            ),
        },
        "in_play": _summary(in_play),
    }
    requests = _requests(overdue, "GATE5_OVERDUE_ALTERNATIVE") + _requests(
        in_play, "GATE5_LIVE_COVERAGE"
    )
    report["resolution_requests"] = len(requests)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "coverage.json").write_text(
        json.dumps({"report": report, "overdue": overdue, "in_play": in_play}, indent=1)
    )
    (args.output_dir / "coverage-requests.json").write_text(json.dumps(requests, indent=1))
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
