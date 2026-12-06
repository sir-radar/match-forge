"""The fixture-dependents backstop must not become a global processing bottleneck.

Concurrent forecast publication, live-score ingestion, duplicate reconciliation and
kickoff/identity corrections run against one database with and without the backstop
(20261206120001). Publishers share the commit lock, live scores never take it, and only
graph changes serialize. Measurements are written to
``.local/logs/fixture-dependents-contention.json``; set ``CONTENTION_SECONDS`` for a
longer run.
"""

from __future__ import annotations

import json
import os
import random
import statistics
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261206120000"
VERSION = "20261206120001"
SECONDS = float(os.environ.get("CONTENTION_SECONDS", "12"))
ROUNDS = int(os.environ.get("CONTENTION_ROUNDS", "2"))
PAIRS = 1500
BACKSTOP_ERRORS = {"CheckViolation", "LockNotAvailable", "QueryCanceled"}
COMPETITION, SEASON = UUID(int=7100), UUID(int=7101)
KICKOFF = datetime(2027, 3, 6, 15, tzinfo=UTC)


def _seed(url: str) -> list[tuple[UUID, UUID]]:
    """Pairs of same-event copies (same kickoff, season and teams), all VERIFIED."""
    teams = [UUID(int=7200 + n) for n in range(40)]
    pairs = []
    with psycopg.connect(url) as c:
        c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (COMPETITION,))
        c.execute(
            "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)",
            (SEASON, COMPETITION),
        )
        c.execute(
            """INSERT INTO football.product_competitions (competition_id,name,country,
                   continent,competition_type,season_label,availability_status,source_roles,
                   updated_at)
               VALUES (%s,'Bench League','Test','Other','LEAGUE','2026','NOT_ENOUGH_HISTORY',
                       '{}'::jsonb,now())""",
            (COMPETITION,),
        )
        for team in teams:
            c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
            c.execute(
                "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,%s,now())",
                (team, f"Bench {team.int}"),
            )
        rows = []
        for n in range(PAIRS):
            home, away = random.sample(teams, 2)
            kickoff = KICKOFF + timedelta(hours=n)
            pair = (uuid4(), uuid4())
            pairs.append(pair)
            rows += [(fixture, home, away, kickoff) for fixture in pair]
        with c.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
                [(row[0], COMPETITION, SEASON) for row in rows],
            )
            cursor.executemany(
                """INSERT INTO football.product_fixtures (fixture_id,competition_id,
                       home_team_id,away_team_id,kickoff_at,status,forecast_availability,
                       updated_at,identity_status)
                   VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',now(),'VERIFIED')""",
                [(row[0], COMPETITION, row[1], row[2], row[3]) for row in rows],
            )
    return pairs


def _publish(c: psycopg.Connection[Any], fixtures: list[UUID]) -> None:
    with c.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO football.product_forecasts
               (forecast_id,semantic_sha256,fixture_id,model_label,model_algorithm_version,
                model_artifact_sha256,created_at,football_cutoff,knowledge_cutoff,knowledge_mode,
                expected_home_goals,expected_away_goals,probabilities,score_matrix,payload_sha256,
                publication_mode,forecast_horizon,predictive_input_snapshot_sha256,
                context_snapshot_sha256,revision_reason_codes,new_information_ids)
               SELECT f.id,md5(f.id::text)||md5(p.kickoff_at::text),p.fixture_id,'MVP_FORECAST',
                      'bench',repeat('f',64),now(),now(),now(),'bitemporal',1.2,1.1,'{}','[]',
                      repeat('1',64),'MVP_OWNER_AUTHORIZED','24H',md5(f.id::text)||md5(f.id::text),repeat('3',64),
                      '["INITIAL_FORECAST"]','[]'
               FROM (SELECT %s::uuid AS id) f
               JOIN football.product_fixtures p ON p.fixture_id=%s""",
            [(uuid4(), fixture) for fixture in fixtures],
        )


Step = Callable[[psycopg.Connection[Any], random.Random], None]


def _worker(url: str, name: str, step: Step, stop: float, results: dict[str, Any]) -> None:
    latencies, commits, errors, samples = [], [], [], []
    rng = random.Random(name)
    with psycopg.connect(url) as c:
        while time.monotonic() < stop:
            started = time.perf_counter()
            try:
                step(c, rng)
                before_commit = time.perf_counter()
                c.commit()
            except psycopg.Error as error:
                c.rollback()
                errors.append(type(error).__name__)
                if len(samples) < 2:
                    samples.append(f"{error} | {error.diag.context}")
                continue
            done = time.perf_counter()
            latencies.append(done - started)
            commits.append(done - before_commit)
    results[name] = {
        "transactions": len(latencies),
        "per_second": round(len(latencies) / SECONDS, 1),
        "p50_ms": round(1000 * statistics.median(latencies), 2) if latencies else None,
        "p95_ms": round(1000 * _p95(latencies), 2) if latencies else None,
        "commit_p95_ms": round(1000 * _p95(commits), 2) if commits else None,
        "commit_max_ms": round(1000 * max(commits), 2) if commits else None,
        "errors": sorted(set(errors)),
        "error_count": len(errors),
        "error_samples": samples,
    }


def _steps(pairs: list[tuple[UUID, UUID]]) -> dict[str, Step]:
    fixtures = [fixture for pair in pairs for fixture in pair]
    slots = iter(range(0, PAIRS, 25))

    def publisher(c: psycopg.Connection[Any], rng: random.Random) -> None:
        _publish(c, rng.sample(fixtures, 10))

    def live(c: psycopg.Connection[Any], rng: random.Random) -> None:
        c.execute(
            """UPDATE football.product_fixtures SET status='LIVE',home_score=%s,away_score=%s,
                   updated_at=now() WHERE fixture_id=%s""",
            (rng.randrange(4), rng.randrange(4), rng.choice(fixtures)),
        )

    def reconcile(c: psycopg.Connection[Any], _rng: random.Random) -> None:
        start = next(slots, None)
        if start is None:
            time.sleep(0.05)
            return
        with c.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO football.fixture_identity_resolutions (
                       canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                       resolution_status,resolution_reason,evidence_json,evidence_sha256,
                       resolution_version,active,created_at)
                   VALUES (%s,%s,%s,'DUPLICATE_RESOLVED','bench','{}',repeat('a',64),
                           'bench',true,now())""",
                [(rep, member, rep) for member, rep in pairs[start : start + 25]],
            )

    def correct(c: psycopg.Connection[Any], rng: random.Random) -> None:
        # A provider kickoff correction: a graph change that takes the lock exclusively.
        c.execute(
            """UPDATE football.product_fixtures
               SET kickoff_at=kickoff_at + CASE WHEN extract(second FROM kickoff_at)=0
                                            THEN interval '1 second'
                                            ELSE interval '-1 second' END
               WHERE fixture_id=%s""",
            (rng.choice(fixtures),),
        )
        time.sleep(0.02)

    return {
        **{f"publisher-{n}": publisher for n in range(4)},
        **{f"live-{n}": live for n in range(2)},
        "reconcile-0": reconcile,
        "reconcile-1": reconcile,
        "correct": correct,
    }


def _run(url: str, pairs: list[tuple[UUID, UUID]]) -> dict[str, Any]:
    stop = time.monotonic() + SECONDS
    results: dict[str, Any] = {}
    threads = [
        threading.Thread(target=_worker, args=(url, name, step, stop, results))
        for name, step in _steps(pairs).items()
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]


def _total(results: dict[str, Any], prefix: str) -> float:
    return float(sum(r["per_second"] for name, r in results.items() if name.startswith(prefix)))


def test_the_backstop_adds_no_global_bottleneck() -> None:
    random.seed(7)
    report: dict[str, Any] = {"seconds": SECONDS, "pairs": PAIRS, "runs": []}
    # Alternate the modes twice so host load drifts affect both alike.
    for mode, version in (("without", PREVIOUS), ("with", VERSION)) * ROUNDS:
        with isolated_database(PREVIOUS) as url:
            if version == VERSION:
                _migrate(url, "up-to", VERSION)
            report["runs"].append({"mode": mode, "workers": _run(url, _seed(url))})
    retention = {
        kind: _sum(report, "with", kind) / max(_sum(report, "without", kind), 1e-9)
        for kind in ("publisher", "live", "reconcile", "correct")
    }
    report["throughput_retention"] = {kind: round(value, 3) for kind, value in retention.items()}
    # Per-round retention (each "with" run against the "without" run before it) shows
    # whether a difference exceeds run-to-run noise.
    report["round_retention"] = {
        kind: [
            round(_total(w["workers"], kind) / max(_total(o["workers"], kind), 1e-9), 3)
            for o, w in zip(report["runs"][::2], report["runs"][1::2], strict=True)
        ]
        for kind in ("publisher", "live", "reconcile", "correct")
    }
    path = Path(__file__).resolve().parents[2] / ".local/logs/fixture-dependents-contention.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    baseline_errors = {
        error
        for run in report["runs"]
        if run["mode"] == "without"
        for result in run["workers"].values()
        for error in result["errors"]
    }
    report["deadlocks"] = {
        mode: sum(
            r["error_count"]
            for run in report["runs"]
            if run["mode"] == mode
            for r in run["workers"].values()
            if "DeadlockDetected" in r["errors"]
        )
        for mode in ("without", "with")
    }
    path.write_text(json.dumps(report, indent=2) + "\n")
    for run in report["runs"]:
        for name, result in run["workers"].items():
            # The backstop adds no failure of its own: no refusal, lock timeout or
            # cancelled wait, and no error kind the workload does not already show.
            # (Unordered single-row live and kickoff updates deadlock in the existing
            # fixture triggers without the backstop too; production writers retry.)
            assert set(result["errors"]) <= baseline_errors - BACKSTOP_ERRORS, (
                run["mode"],
                name,
                result,
            )
            # Bounded waiting: no commit waits on the lock for long, writers included.
            assert result["commit_max_ms"] is None or result["commit_max_ms"] < 5000, (
                run["mode"],
                name,
                result,
            )
    # The 90% production target needs at least six rounds to rise above run-to-run noise
    # (CONTENTION_ROUNDS=6 CONTENTION_SECONDS=30; evidence in #876). A short CI run guards
    # only the emergency floor of 50%.
    floor = 0.9 if ROUNDS >= 6 else 0.5
    assert retention["publisher"] >= floor, report["throughput_retention"]
    assert retention["live"] >= floor, report["throughput_retention"]


def _sum(report: dict[str, Any], mode: str, kind: str) -> float:
    return sum(_total(run["workers"], kind) for run in report["runs"] if run["mode"] == mode)
