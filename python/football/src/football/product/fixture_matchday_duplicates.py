"""Resolve Duplicates for one local matchday (Fixtures page, #887).

One click settles every safely identifiable duplicate of the selected day across all
competitions, using the rules that already govern duplicates rather than a new engine:

1. ``fixture_same_day``: copies of one canonical pairing on one UTC day
   (ProductFixtureSameDayV1, kickoff settled through ``fixture_kickoff_authority``).
2. ``fixture_duplicate_reports.resolve_cross_kickoff``: copies of one pairing,
   competition root and season listed at different kickoffs across midnight.
3. Discovery of the remaining candidates the two rules cannot key on: the same
   competition root (or the same canonical pairing in another competition identity)
   where a side differs by identifier or alias, found by canonical team identity,
   stored aliases and normalized names. Every candidate is assessed exactly as Mark as
   Duplicate assesses an owner selection. One that is QUALIFIED, has no reversed
   decision and whose split team sides are all schedule-corroborated is consolidated
   automatically, its kickoff corrected and its corroborated names recorded as aliases;
   name similarity alone never merges anything. Every other candidate is reported with
   its blockers so the owner can settle it with Mark as Duplicate.

The scan covers the local day plus ``CROSS_KICKOFF_WINDOW`` on each side, so adjacent
day copies, time-zone slips and recent reschedules are found. Each cluster commits in
its own short transaction under the existing ordered identity locks; no lock is held
while reading, and no provider is called (kickoff authority reads stored evidence), so
one failing cluster never undoes another and Score Sync, live scores and synchronization
keep running.
"""

from __future__ import annotations

import argparse
import json
import os
import time as clock
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from itertools import combinations
from typing import Any
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

from football.product import fixture_duplicate_reports as reports
from football.product import fixture_same_day as same_day
from football.product.domain import normalize_team_name
from football.product.fixture_lineage import canonical_pairing
from football.product.fixture_same_day import SERVED
from football.product.fixture_same_event import clusters
from football.product.resolution_errors import ResolutionError
from football.product.score_refresh import matchday_window

POLICY = "FixtureMatchdayResolutionV1"
ACTOR = "system:matchday-duplicate-resolution"
# Differences the one-click resolution accepts beyond the sweep's own: a split team
# identity (only when every split side is schedule-corroborated) and another
# competition identity of the same competition root (different roots always block).
ACCEPTED_WARNINGS = reports.AUTOMATIC_WARNINGS | {"SPLIT_TEAM_IDENTITY", "DIFFERENT_COMPETITIONS"}
WINDOW = reports.CROSS_KICKOFF_WINDOW
# A day whose discovery finds more clusters than this is resolved in part and says so.
MAX_CLUSTERS = 400
MIN_NAME_TOKEN = 4

_FIXTURES = """
SELECT f.fixture_id,f.kickoff_at,f.competition_id,m.season_id,
       football.product_competition_root(f.competition_id) AS root,
       {home} AS home,{away} AS away,f.home_team_id,f.away_team_id,
       home.name AS home_name,away.name AS away_name,
       coalesce((SELECT array_agg(DISTINCT a.normalized_name) FROM football.product_team_aliases a
                 WHERE a.team_id IN (f.home_team_id,{home})),'{{}}') AS home_aliases,
       coalesce((SELECT array_agg(DISTINCT a.normalized_name) FROM football.product_team_aliases a
                 WHERE a.team_id IN (f.away_team_id,{away})),'{{}}') AS away_aliases
FROM football.product_fixtures f
JOIN football.matches m ON m.id=f.fixture_id
JOIN football.product_teams home ON home.team_id=f.home_team_id
JOIN football.product_teams away ON away.team_id=f.away_team_id
WHERE f.kickoff_at>=%(start)s AND f.kickoff_at<%(end)s AND {served}
""".format(
    home=canonical_pairing("f")[0], away=canonical_pairing("f")[1], served=SERVED.format(f="f")
)

_IN_DAY = """
SELECT f.fixture_id FROM football.product_fixtures f
WHERE f.kickoff_at>=%(start)s AND f.kickoff_at<%(end)s AND {served}
""".format(served=SERVED.format(f="f"))


def _names(name: str, aliases: Sequence[str]) -> set[str]:
    return {n for n in (normalize_team_name(name), *aliases) if n}


def _similar(left: set[str], right: set[str]) -> bool:
    """Equal normalized names or aliases, or one name's distinctive words inside the other's.

    Only a reason to investigate: the assessment decides whether the teams are one.
    """
    if left & right:
        return True
    for a in left:
        for b in right:
            words_a = {w for w in a.split() if len(w) >= MIN_NAME_TOKEN}
            words_b = {w for w in b.split() if len(w) >= MIN_NAME_TOKEN}
            if words_a and words_b and (words_a <= words_b or words_b <= words_a):
                return True
    return False


def _side(left: dict[str, Any], right: dict[str, Any], side: str) -> str:
    if left[side] == right[side]:
        return "SAME"
    names = (_names(left[side + "_name"], left[side + "_aliases"]),
             _names(right[side + "_name"], right[side + "_aliases"]))  # fmt: skip
    return "SIMILAR" if _similar(*names) else "DIFFERENT"


def candidate_pairs(rows: Sequence[dict[str, Any]], anchors: set[UUID]) -> list[tuple[UUID, UUID]]:
    """Pairs that may record one match: at least one copy on the selected day, kickoffs
    within the window, and either both sides the same or similar team, or one side the
    same team and the other similar, in one competition root; or the same canonical
    pairing in another competition identity. Reversed orientations are separate legs.

    Only rows sharing a competition root or a canonical home team are compared, so the
    work grows with the busiest competition, not with the whole window.
    """
    buckets: dict[tuple[str, Any], list[dict[str, Any]]] = {}
    for row in rows:
        buckets.setdefault(("root", row["root"]), []).append(row)
        buckets.setdefault(("home", row["home"]), []).append(row)
    found: set[tuple[UUID, UUID]] = set()
    for bucket in buckets.values():
        for left, right in combinations(sorted(bucket, key=lambda r: str(r["fixture_id"])), 2):
            key = (left["fixture_id"], right["fixture_id"])
            if key in found or not ({left["fixture_id"], right["fixture_id"]} & anchors):
                continue
            if abs(left["kickoff_at"] - right["kickoff_at"]) > WINDOW:
                continue
            sides = (_side(left, right, "home"), _side(left, right, "away"))
            if "DIFFERENT" in sides:
                continue
            if left["root"] == right["root"] or sides == ("SAME", "SAME"):
                found.add(key)
    return sorted(found, key=str)


# Outcomes that leave nothing for the owner.
SETTLED = frozenset({"RESOLVED", "ELIGIBLE", "ALREADY_RESOLVED", "ALREADY_APPLIED"})


def _summary_of(record: dict[str, Any]) -> str:
    """RESOLVED, ELIGIBLE (dry run) or the refusal code."""
    if record.get("status") == "CONSOLIDATED" or (
        record.get("written") and not record.get("refusal")
    ):
        return "RESOLVED"
    refusal = str(record.get("refusal") or "")
    return refusal.split(":")[0] if refusal else "ELIGIBLE"


def _remaining(connection: Connection[Any], ids: Sequence[UUID]) -> dict[str, Any]:
    """A cluster left to the owner, with what Mark as Duplicate needs to show it."""
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """SELECT f.fixture_id,f.kickoff_at,c.name AS competition,
                      home.name AS home,away.name AS away,f.status
               FROM football.product_fixtures f
               JOIN football.product_competitions c ON c.competition_id=f.competition_id
               JOIN football.product_teams home ON home.team_id=f.home_team_id
               JOIN football.product_teams away ON away.team_id=f.away_team_id
               WHERE f.fixture_id=ANY(%s::uuid[]) ORDER BY f.kickoff_at,f.fixture_id""",
            (list(ids),),
        ).fetchall()
    return {
        "fixtures": [
            {
                **row,
                "fixture_id": str(row["fixture_id"]),
                "kickoff_at": row["kickoff_at"].isoformat(),
            }
            for row in rows
        ]
    }


@dataclass
class _Tally:
    """What one matchday resolution did, accumulated across the three stages."""

    outcomes: dict[str, int] = field(default_factory=dict)
    corrections: list[dict[str, Any]] = field(default_factory=list)
    aliases: list[dict[str, Any]] = field(default_factory=list)
    remaining: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def add(self, key: str, record: dict[str, Any], rule: str) -> None:
        self.outcomes[key] = self.outcomes.get(key, 0) + 1
        if key == "RESOLVED":
            self.aliases += record.get("aliases", [])
            if record.get("kickoff_correction"):
                self.corrections.append({"rule": rule, **record["kickoff_correction"]})


def _idle(connection: Connection[Any]) -> None:
    """Each stage commits per cluster, so it must start outside a transaction."""
    if connection.info.transaction_status != TransactionStatus.IDLE:
        connection.commit()


def _candidates(connection: Connection[Any], tally: _Tally, ids: list[UUID], apply: bool) -> None:
    if len(ids) > reports.MAX_FIXTURES:
        tally.add("TOO_MANY_COPIES", {}, POLICY)
        tally.remaining.append(
            {"fixture_ids": [str(i) for i in ids], "blockers": ["TOO_MANY_COPIES"]}
            | _remaining(connection, ids)
        )
        return
    try:
        record = reports._automatic(connection, ids, apply, ACCEPTED_WARNINGS, ACTOR)
    except (ValueError, ResolutionError, psycopg.errors.OperationalError) as error:
        # Contained: the cluster's own transaction rolled back, the others continue.
        if connection.info.transaction_status != TransactionStatus.IDLE:
            connection.rollback()
        tally.errors.append(f"{','.join(map(str, ids))}: {error}")
        tally.add("ERROR", {}, POLICY)
        return
    key = _summary_of(record)
    tally.add(key, record, POLICY)
    if key not in SETTLED:
        tally.remaining.append(
            {
                "fixture_ids": record["fixture_ids"],
                "survivor_id": record.get("survivor_id"),
                "refusal": record.get("refusal"),
                "blockers": record.get("blockers", []),
                "warnings": record.get("warnings", []),
                "alias_candidates": record.get("alias_candidates", []),
                "kickoff": record.get("kickoff"),
            }
            | _remaining(connection, [UUID(i) for i in record["fixture_ids"]])
        )


def resolve_matchday(
    connection: Connection[Any],
    day: date,
    timezone: str = "UTC",
    *,
    apply: bool = True,
    progress: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Resolve every safely identifiable duplicate of the local ``day``.

    Returns counts, each correction and alias, and every remaining conflict with its
    blockers. Safe to repeat: applied clusters are skipped as already resolved.
    """
    started = clock.monotonic()
    start, end = matchday_window(day, timezone)
    scan = (start - WINDOW, end + WINDOW)
    report = progress or (lambda _stage, _detail: None)
    tally = _Tally()

    _idle(connection)  # 1. Same canonical pairing on one UTC day.
    for record in same_day.resolve_same_day(connection, start=scan[0], end=scan[1], apply=apply):
        tally.add(_summary_of(record), record, same_day.RESOLUTION_VERSION)
    report("same_day", dict(tally.outcomes))

    _idle(connection)  # 2. Same pairing, root and season across midnight.
    for record in reports.resolve_cross_kickoff(
        connection, start=scan[0], end=scan[1], apply=apply
    ):
        tally.add(_summary_of(record), record, reports.AUTOMATIC_POLICY)
    report("cross_kickoff", dict(tally.outcomes))

    _idle(connection)  # 3. Alias, identifier and competition-identity candidates.
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(_FIXTURES, {"start": scan[0], "end": scan[1]}).fetchall()
        anchors = {r[0] for r in connection.execute(_IN_DAY, {"start": start, "end": end})}
    groups = [sorted(g, key=str) for g in clusters(candidate_pairs(rows, anchors))]
    for ids in groups[:MAX_CLUSTERS]:
        _candidates(connection, tally, ids, apply)
    report("candidates", dict(tally.outcomes))
    moved = {
        str(c[k])[:10] for c in tally.corrections for k in ("prior_kickoff_at", "kickoff_at")
        if c.get(k)
    }  # fmt: skip
    return {
        # A failed cluster is contained and listed; the others' resolutions stand.
        "status": "COMPLETED",
        "policy_version": POLICY,
        "applied": apply,
        "date": day.isoformat(),
        "timezone": timezone,
        "window": [scan[0].isoformat(), scan[1].isoformat()],
        "resolved": tally.outcomes.get("RESOLVED", 0),
        "outcomes": dict(sorted(tally.outcomes.items())),
        "kickoff_corrections": tally.corrections,
        "aliases": tally.aliases,
        "remaining": tally.remaining,
        "unexamined_clusters": max(0, len(groups) - MAX_CLUSTERS),
        "cluster_errors": tally.errors[:20],
        "duration_ms": round((clock.monotonic() - started) * 1000),
        # Kickoff corrections can move fixtures to other days; the page refreshes these.
        "affected_dates": sorted({day.isoformat()} | moved),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=resolve_matchday.__doc__)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--matchday", type=date.fromisoformat, required=True)
    parser.add_argument("--timezone", default="UTC")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    with psycopg.connect(args.database_url, application_name="matchforge-matchday-duplicates") as c:
        result = resolve_matchday(c, args.matchday, args.timezone, apply=not args.dry_run)
    print(json.dumps(result, default=str, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
