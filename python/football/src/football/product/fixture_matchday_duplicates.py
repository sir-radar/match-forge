"""Resolve Duplicates for one local matchday (Fixtures page, #887).

One click settles every safely identifiable duplicate of the selected day across all
competitions, using the rules that already govern duplicates rather than a new engine:

1. ``fixture_same_day``: copies of one canonical pairing on one UTC day
   (ProductFixtureSameDayV1, kickoff settled through ``fixture_kickoff_authority``).
2. ``fixture_duplicate_reports.resolve_cross_kickoff``: copies of one pairing,
   competition root and season listed at different kickoffs across midnight.
3. Discovery of the remaining candidates the two rules cannot key on: the same competition
   root (or, in another competition identity, the same canonical pairing or one shared
   team at the same exact kickoff) where a side differs by identifier or alias, found by
   canonical team identity, stored aliases and normalized names. Every candidate is
   assessed exactly as Mark as Duplicate assesses an owner selection. One that is
   QUALIFIED, has no reversed decision and whose split team sides are all
   schedule-corroborated is consolidated automatically, its kickoff corrected and its
   corroborated names recorded as aliases; name similarity alone never merges anything.
   Occurrence evidence that does not rest on the team IDs (a provider moving the match,
   one team on one day) consolidates a candidate whose split side is not yet corroborated;
   the alias is not written.
4. Prerequisites (AUTONOMOUS_DUPLICATE_PREREQUISITES_V1): the split team identities
   behind the remaining clusters go to R08 (``team_identity_reconciliation.targeted_plan``
   and ``run_batch``: its gates, joint closures and after-merge checks), and every
   remaining cluster is assessed again, once. A candidate the evidence proves to be two
   matches is dismissed; what is left is classified as awaiting evidence or, only when
   no automatic rule may settle it, as an owner decision.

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
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from itertools import combinations
from typing import Any
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

from football.identity.names import normalize_team_name, similar_names
from football.identity.resolver import IdentityResolver
from football.product import (
    competition_redirects,
    fixture_reschedule,
    matchday_integrity,
    pair_failures,
)
from football.product import fixture_duplicate_reports as reports
from football.product import fixture_same_day as same_day
from football.product import team_identity_reconciliation as team_identity
from football.product.fixture_lineage import canonical_pairing
from football.product.fixture_same_day import SERVED
from football.product.fixture_same_event import clusters
from football.product.resolution_errors import ResolutionError
from football.product.score_refresh import matchday_window, resolve_competition_root

POLICY = "FixtureMatchdayResolutionV1"
ACTOR = "system:matchday-duplicate-resolution"
# Differences the one-click resolution accepts beyond the sweep's own: a split team
# identity (only when every split side is schedule-corroborated) and another
# competition identity of the same competition root (different roots always block).
# Copies with no verified member are accepted only with occurrence proof and a settled
# kickoff (``reports._automatic_refusal``).
ACCEPTED_WARNINGS = reports.AUTOMATIC_WARNINGS | {
    "SPLIT_TEAM_IDENTITY", "DIFFERENT_COMPETITIONS", "NO_VERIFIED_MEMBER"}  # fmt: skip
# Blockers that prove the candidates are two matches: the candidate is dismissed.
DISTINCT = frozenset({"DIFFERING_TEAMS_HAVE_MET", "REVERSED_PAIRING_IS_ANOTHER_MEETING",
                      "PROVIDER_LISTS_SEPARATE_MATCHES"})  # fmt: skip
# Left for the owner: a decision the owner reversed, or two results that contradict.
OWNER = frozenset({"PREVIOUSLY_REVERSED_DECISION", "SCORE_CONFLICT"})
MAX_TEAM_MERGES = 64
WINDOW = reports.CROSS_KICKOFF_WINDOW
# A day whose discovery finds more clusters than this is resolved in part and says so.
MAX_CLUSTERS = 400

_FIXTURES = """
SELECT f.fixture_id,f.kickoff_at,f.competition_id,m.season_id,
       f.status,f.identity_status,f.home_score,f.away_score,
       football.product_competition_root(f.competition_id) AS root,
       comp.country AS competition_country,
       {home} AS home,{away} AS away,f.home_team_id,f.away_team_id,
       home.name AS home_name,away.name AS away_name
FROM football.product_fixtures f
JOIN football.matches m ON m.id=f.fixture_id
JOIN football.product_competitions comp
  ON comp.competition_id=football.product_competition_root(f.competition_id)
JOIN football.product_teams home ON home.team_id=f.home_team_id
JOIN football.product_teams away ON away.team_id=f.away_team_id
WHERE f.kickoff_at>=%(start)s AND f.kickoff_at<%(end)s AND {served}
  AND (%(competition_root)s::uuid IS NULL
       OR football.product_competition_root(f.competition_id)=%(competition_root)s
       OR {home}=ANY(%(anchor_teams)s::uuid[])
       OR {away}=ANY(%(anchor_teams)s::uuid[]))
""".format(
    home=canonical_pairing("f")[0], away=canonical_pairing("f")[1], served=SERVED.format(f="f")
)


def _name_key(column: str) -> str:
    """SQL for the first word of four or more letters of a team name, lower case,
    without the common Latin accents, transliterated as ``domain.fold`` does and with
    spelled-out umlauts contracted ("koeln" = "koln"): a cheap key for candidate
    discovery only."""
    folded = (
        "regexp_replace(normalize(translate(replace(replace(replace(replace(lower("
        f"{column}),'æ','ae'),'œ','oe'),'ß','ss'),'þ','th'),'øłđðıħŧŋĸſ','olddihtnks'),NFKD),"
        "'[\\u0300-\\u036f]','','g')"
    )
    return (
        f"substring(regexp_replace({folded},'([a-z])([aou])e','\\1\\2','g') FROM '[a-z0-9]{{4,}}')"
    )


_IN_DAY = """
SELECT f.fixture_id, f.kickoff_at, f.status, f.identity_status, f.home_score, f.away_score,
       {home} AS home, {away} AS away
FROM football.product_fixtures f
WHERE f.kickoff_at>=%(start)s AND f.kickoff_at<%(end)s AND {served}
  AND (%(competition_root)s::uuid IS NULL
       OR football.product_competition_root(f.competition_id)=%(competition_root)s)
""".format(
    home=canonical_pairing("f")[0], away=canonical_pairing("f")[1], served=SERVED.format(f="f")
)


# The named fixtures still served, as the anchors of a targeted resolution.
_ANCHORS = """
SELECT f.fixture_id,f.kickoff_at,football.product_competition_root(f.competition_id) AS root,
       {home} AS home,{away} AS away
FROM football.product_fixtures f
WHERE f.fixture_id=ANY(%(fixtures)s::uuid[]) AND {served}
ORDER BY f.fixture_id
""".format(
    home=canonical_pairing("f")[0], away=canonical_pairing("f")[1], served=SERVED.format(f="f")
)


def _names(name: str, aliases: AbstractSet[str]) -> set[str]:
    """The side's printed name with every name its team is known by (``team_names``)."""
    return {n for n in (normalize_team_name(name), *aliases) if n}


_similar = similar_names


def _side(left: dict[str, Any], right: dict[str, Any], side: str) -> str:
    if left[side] == right[side]:
        return "SAME"
    names = (_names(left[side + "_name"], left[side + "_aliases"]),
             _names(right[side + "_name"], right[side + "_aliases"]))  # fmt: skip
    return "SIMILAR" if _similar(*names) else "DIFFERENT"


def candidate_pairs(rows: Sequence[dict[str, Any]], anchors: set[UUID]) -> list[tuple[UUID, UUID]]:
    """Pairs that may record one match: at least one copy on the selected day, kickoffs
    within the window, and either both sides the same or similar team, or one side the
    same team and the other similar, in one competition root; or, in another competition
    identity, the same canonical pairing or, at one exact kickoff, one side the same team
    and the other similar (a team plays one match at a time). Reversed orientations are
    separate legs.

    Only rows sharing a competition root or a canonical team on one side are compared, so
    the work grows with the busiest competition, not with the whole window.
    """
    buckets: dict[tuple[str, Any], list[dict[str, Any]]] = {}
    for row in rows:
        buckets.setdefault(("root", row["root"]), []).append(row)
        buckets.setdefault(("home", row["home"]), []).append(row)
        buckets.setdefault(("away", row["away"]), []).append(row)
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
            if (
                left["root"] == right["root"]
                or sides == ("SAME", "SAME")
                or ("SAME" in sides and left["kickoff_at"] == right["kickoff_at"])
            ):
                found.add(key)
    return sorted(found, key=str)


# Outcomes that leave nothing for the owner.
SETTLED = frozenset({"RESOLVED", "ELIGIBLE", "ALREADY_RESOLVED", "ALREADY_APPLIED"})


def disposition(record: dict[str, Any]) -> str:
    """DISMISSED (proven two matches), OWNER_DECISION or AWAITING_EVIDENCE."""
    codes = {str(item).split(":")[0] for item in record.get("blockers", [])}
    refusal = str(record.get("refusal") or "")
    if codes & DISTINCT:
        return "DISMISSED"
    if codes & OWNER or refusal.split(":")[0] in OWNER:
        return "OWNER_DECISION"
    # A qualified cluster held only by a warning the owner may accept in Mark as Duplicate.
    # An uncorroborated alias instead waits for team identity reconciliation.
    if refusal.startswith("NEEDS_OWNER:") and refusal != "NEEDS_OWNER:UNCORROBORATED_TEAM_ALIAS":
        return "OWNER_DECISION"
    return "AWAITING_EVIDENCE"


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
                      home.name AS home,away.name AS away,f.status,
                      f.home_team_id,f.away_team_id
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
                "home_team_id": str(row["home_team_id"]),
                "away_team_id": str(row["away_team_id"]),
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
    dismissed: list[dict[str, Any]] = field(default_factory=list)
    # Classified failures (``pair_failures``): one pair's, or a whole stage's when its
    # fixture IDs are empty. Each was rolled back alone; the rest of the day went on.
    failures: list[dict[str, Any]] = field(default_factory=list)

    def failed_sets(self) -> set[frozenset[str]]:
        return {frozenset(item["fixture_ids"]) for item in self.failures if item["fixture_ids"]}

    def add(self, key: str, record: dict[str, Any], rule: str) -> None:
        self.outcomes[key] = self.outcomes.get(key, 0) + 1
        if key == "RESOLVED":
            self.aliases += record.get("aliases", [])
            if record.get("kickoff_correction"):
                self.corrections.append({"rule": rule, **record["kickoff_correction"]})


def _settled(tally: _Tally, unsettled: list[list[UUID]], record: dict[str, Any], rule: str) -> None:
    """Count a stage 1-2 record that settled; keep the others for stage 3."""
    key = _summary_of(record)
    if key in SETTLED:
        tally.add(key, record, rule)
    elif record.get("fixture_ids"):
        unsettled.append(sorted((UUID(str(i)) for i in record["fixture_ids"]), key=str))


def _idle(connection: Connection[Any]) -> None:
    """Each stage commits per cluster, so it must start outside a transaction."""
    if connection.info.transaction_status != TransactionStatus.IDLE:
        connection.commit()


def _stage[T](
    connection: Connection[Any],
    tally: _Tally,
    name: str,
    work: Callable[[], T],
    *,
    keep_transaction: bool = False,
) -> T | None:
    """Run one stage; a failure outside any one pair (its scan) is recorded and the
    day's other stages still run. Each stage is idempotent, so a later run redoes it."""
    if not keep_transaction:
        _idle(connection)
    return pair_failures.contain(connection, tally.failures, name, (), work)[1]


def _candidates(connection: Connection[Any], tally: _Tally, ids: list[UUID], apply: bool) -> None:
    if len(ids) > reports.MAX_FIXTURES:
        tally.add("TOO_MANY_COPIES", {}, POLICY)
        tally.remaining.append(
            {"fixture_ids": [str(i) for i in ids], "blockers": ["TOO_MANY_COPIES"]}
            | _remaining(connection, ids)
        )
        return
    # Contained: the cluster's own transaction rolled back, the others continue. A
    # database guard (dependents, provider permission) refuses with CheckViolation.
    done, record = pair_failures.contain(
        connection, tally.failures, "candidates", ids,
        lambda: reports._automatic(connection, ids, apply, ACCEPTED_WARNINGS, ACTOR),
    )  # fmt: skip
    if not done or record is None:
        tally.add("ERROR", {}, POLICY)
        return
    key = _summary_of(record)
    entry = {"blockers": record.get("blockers", []), "refusal": record.get("refusal")}
    if key not in SETTLED and disposition(entry) == "DISMISSED":
        key = "DISMISSED"
    tally.add(key, record, POLICY)
    if key == "DISMISSED":
        tally.dismissed.append(
            {"fixture_ids": record["fixture_ids"], "blockers": record.get("blockers", [])}
            | _remaining(connection, [UUID(i) for i in record["fixture_ids"]])
        )
    elif key not in SETTLED:
        tally.remaining.append(
            {
                "disposition": disposition(entry),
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


def _split_pairs(remaining: Sequence[dict[str, Any]]) -> set[tuple[UUID, UUID]]:
    pairs: set[tuple[UUID, UUID]] = set()
    for cluster in remaining:
        for side in ("home_team_id", "away_team_id"):
            teams = sorted({UUID(f[side]) for f in cluster.get("fixtures", [])}, key=str)
            pairs.update(combinations(teams, 2))
    return pairs


def _team_prerequisites(connection: Connection[Any], tally: _Tally, apply: bool) -> dict[str, Any]:
    """Settle the split team identities behind the remaining clusters through R08, then
    assess every remaining cluster again (once: no merge-reassess loop)."""
    seeds = _split_pairs(tally.remaining)
    if not seeds:
        return {"seeds": 0, "evaluated": 0, "eligible": 0, "merged": 0}
    started = clock.monotonic()
    plan = team_identity.targeted_plan(connection, seeds)
    connection.commit()
    held = Counter(
        reason.split(":")[0]
        for item in plan["evaluations"] if not item.eligible for reason in set(item.reasons)
    )  # fmt: skip
    summary: dict[str, Any] = {
        "seeds": len(seeds), "evaluated": plan["pairs"], "eligible": plan["eligible"],
        "merged": 0, "held_reasons": dict(held.most_common(8)),
    }  # fmt: skip
    if apply and plan["eligible"]:
        batch = team_identity.run_batch(connection, plan["evaluations"], MAX_TEAM_MERGES)
        connection.commit()
        merged = [
            item for item in batch["applied"]
            if item.get("apply", {}).get("status") == "APPLIED" and not item.get("reversed")
        ]  # fmt: skip
        summary.update(merged=len(merged), stopped=batch["stopped"],
                       lock_waits=batch["lock_waits"])  # fmt: skip
    summary["duration_ms"] = round((clock.monotonic() - started) * 1000)
    if summary["merged"]:
        again, tally.remaining = tally.remaining, []
        for cluster in again:
            tally.outcomes[_bucket(cluster)] -= 1
            _candidates(connection, tally, [UUID(i) for i in cluster["fixture_ids"]], apply)
    return summary


def _bucket(cluster: dict[str, Any]) -> str:
    refusal = str(cluster.get("refusal") or "")
    return refusal.split(":")[0] if refusal else "TOO_MANY_COPIES"


def _dispositions(tally: _Tally) -> dict[str, int]:
    counts = Counter(item["disposition"] for item in tally.remaining if "disposition" in item)
    counts["RESOLVED"] = tally.outcomes.get("RESOLVED", 0)
    counts["DISMISSED"] = len(tally.dismissed)
    return dict(sorted(counts.items()))


def _resolve_matchday_orphans(
    connection: Connection[Any],
    anchors: set[UUID],
    tally: _Tally,
    apply: bool,
) -> tuple[int, set[UUID], set[str]]:
    orphan_entries = matchday_integrity.consolidate_reassigned_orphans(
        connection, fixture_ids=sorted(anchors, key=str), apply=apply, actor=ACTOR,
        failures=tally.failures,
    )  # fmt: skip
    moved_dates: set[str] = set()
    remediated: set[UUID] = set()
    count = 0
    for entry in orphan_entries:
        if entry["applied"]:
            count += 1
            remediated.add(entry["member_fixture_id"])
            tally.add("RESOLVED", {}, matchday_integrity.ORPHAN_RESOLUTION_VERSION)
            moved_dates.add(entry["old_kickoff_at"].date().isoformat())
            moved_dates.add(entry["new_kickoff_at"].date().isoformat())
    return count, remediated, moved_dates


def _resolve_awaiting_reschedules(
    connection: Connection[Any],
    remaining_awaiting: Sequence[UUID],
    tally: _Tally,
    apply: bool,
) -> tuple[int, set[UUID]]:
    if not remaining_awaiting:
        return 0, set()
    _idle(connection)
    with connection.transaction():
        decisions = fixture_reschedule.assess(
            connection, fixture_ids=list(remaining_awaiting), limit=len(remaining_awaiting)
        )
    eligible = [d for d in decisions if d.representative is not None]
    if not eligible:
        return 0, set()
    if apply:
        _idle(connection)
        first_new = len(tally.failures)
        written = fixture_reschedule.resolve_reschedules(
            connection, fixture_ids=[d.member for d in eligible], limit=len(eligible),
            failures=tally.failures,
        )  # fmt: skip
        held = {UUID(i) for item in tally.failures[first_new:] for i in item["fixture_ids"]}
        eligible = [d for d in eligible if d.member not in held]
    else:
        written = len(eligible)
    remediated: set[UUID] = set()
    for decision in eligible:
        remediated.add(decision.member)
        tally.add("RESOLVED", {}, fixture_reschedule.RESOLUTION_VERSION)
    return written, remediated


def _group_priority_key(
    group: Sequence[UUID], priority_by_id: dict[UUID, int]
) -> tuple[int, list[str]]:
    best = min(priority_by_id.get(fid, matchday_integrity.PRIORITY_REMAINING) for fid in group)
    return best, [str(fid) for fid in group]


def _candidate_rows(
    connection: Connection[Any],
    scan: tuple[datetime, datetime],
    competition_root: UUID | None,
    anchor_teams: list[UUID],
) -> list[dict[str, Any]]:
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            _FIXTURES,
            {
                "start": scan[0],
                "end": scan[1],
                "competition_root": competition_root,
                "anchor_teams": anchor_teams,
            },
        ).fetchall()
        team_ids = {row[side] for row in rows for side in ("home_team_id", "away_team_id")}
        resolver = IdentityResolver(connection)
        names = resolver.team_names(team_ids)
        resolver.canonical_team_aliases(team_ids)
    for row in rows:
        for side in ("home", "away"):
            team_id = row[f"{side}_team_id"]
            scoped = resolver.canonical_team_aliases(
                (team_id,),
                country=row["competition_country"],
                competition_id=row["root"],
            )[team_id]
            row[f"{side}_aliases"] = names[team_id] | scoped
    return rows


def resolve_matchday(
    connection: Connection[Any],
    day: date,
    timezone: str = "UTC",
    *,
    competition_id: UUID | None = None,
    apply: bool = True,
    progress: Callable[[str, dict[str, Any]], None] | None = None,
    prerequisites: bool = True,
) -> dict[str, Any]:
    """Resolve every safely identifiable duplicate of the local ``day``.

    Returns counts, each correction and alias, and every remaining conflict with its
    blockers. Safe to repeat: applied clusters are skipped as already resolved.
    ``prerequisites=False`` leaves the team identity stage to the caller (the R08
    worker, which merges teams only in its backup-gated batches).
    """
    started = clock.monotonic()
    now = datetime.now(UTC)
    start, end = matchday_window(day, timezone)
    scan = (start - WINDOW, end + WINDOW)
    competition_root = resolve_competition_root(connection, competition_id)
    report = progress or (lambda _stage, _detail: None)
    tally = _Tally()

    _idle(connection)  # 0. Load matchday anchors and classify Awaiting Results first.
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        anchor_rows = cursor.execute(
            _IN_DAY, {"start": start, "end": end, "competition_root": competition_root}
        ).fetchall()
    anchors = {row["fixture_id"] for row in anchor_rows}
    anchor_teams = sorted(
        {t for row in anchor_rows for t in (row["home"], row["away"]) if t is not None},
        key=str,
    )
    awaiting_ids = {
        row["fixture_id"]
        for row in anchor_rows
        if matchday_integrity.is_awaiting_result(row["status"], row["kickoff_at"], now)
    }
    priority_by_id = {
        row["fixture_id"]: matchday_integrity.classify_priority(
            row["status"],
            row["kickoff_at"],
            row["identity_status"],
            now,
            home_score=row["home_score"],
            away_score=row["away_score"],
        )
        for row in anchor_rows
    }

    orphans_consolidated, remediated_ids, orphan_moved_dates = _stage(
        connection, tally, "orphans",
        lambda: _resolve_matchday_orphans(connection, anchors, tally, apply),
    ) or (0, set[UUID](), set[str]())  # fmt: skip
    report("orphans", {"consolidated": orphans_consolidated})

    # 1. Same canonical pairing on one UTC day.
    unsettled: list[list[UUID]] = []
    for record in _stage(
        connection, tally, "same_day",
        lambda: same_day.resolve_same_day(
            connection, start=scan[0], end=scan[1], competition_root=competition_root,
            apply=apply, failures=tally.failures,
        ),
    ) or []:  # fmt: skip
        _settled(tally, unsettled, record, same_day.RESOLUTION_VERSION)
        if _summary_of(record) in SETTLED:
            remediated_ids.update(UUID(str(i)) for i in record.get("fixture_ids", []))
    report("same_day", dict(tally.outcomes))

    # 2. Same pairing, root and season across midnight.
    for record in _stage(
        connection, tally, "cross_kickoff",
        lambda: reports.resolve_cross_kickoff(
            connection, start=scan[0], end=scan[1], competition_root=competition_root,
            apply=apply, failures=tally.failures,
        ),
    ) or []:  # fmt: skip
        _settled(tally, unsettled, record, reports.AUTOMATIC_POLICY)
        if _summary_of(record) in SETTLED:
            remediated_ids.update(UUID(str(i)) for i in record.get("fixture_ids", []))
    report("cross_kickoff", dict(tally.outcomes))

    # 3. Alias, identifier & competition candidates (Awaiting Results first).
    rows = _stage(
        connection, tally, "candidates",
        lambda: _candidate_rows(connection, scan, competition_root, anchor_teams),
    ) or []  # fmt: skip
    groups = sorted(
        (sorted(g, key=str) for g in clusters(candidate_pairs(rows, anchors))),
        key=lambda g: _group_priority_key(g, priority_by_id),
    )
    covered = {fixture for group in groups[:MAX_CLUSTERS] for fixture in group}
    carried = sorted(
        (ids for ids in unsettled if not set(ids) <= covered),
        key=lambda g: _group_priority_key(g, priority_by_id),
    )
    # A pair that failed in an earlier stage is not attempted again in this run: its
    # failure is recorded once, and a later run retries it.
    failed = tally.failed_sets()
    for ids in groups[:MAX_CLUSTERS] + carried:
        if frozenset(map(str, ids)) in failed:
            continue
        before_resolved = tally.outcomes.get("RESOLVED", 0)
        _candidates(connection, tally, ids, apply)
        if tally.outcomes.get("RESOLVED", 0) > before_resolved:
            remediated_ids.update(ids)
    report("candidates", dict(tally.outcomes))

    # 4. Team identity prerequisites, then one more assessment.
    identity = (
        _stage(connection, tally, "identity",
               lambda: _team_prerequisites(connection, tally, apply)) or {"failed": True}
        if prerequisites
        else {"seeds": len(_split_pairs(tally.remaining)), "skipped": "R08_BATCHES"}
    )  # fmt: skip
    report("identity", identity)

    # 5. Consolidate remaining Awaiting Results reschedule twins and recover retained scores.
    reschedule_resolved, resched_ids = _stage(
        connection, tally, "reschedule",
        lambda: _resolve_awaiting_reschedules(
            connection, sorted(awaiting_ids - remediated_ids, key=str), tally, apply
        ),
    ) or (0, set[UUID]())  # fmt: skip
    remediated_ids.update(resched_ids)
    retained = _stage(
        connection, tally, "retained_scores",
        lambda: matchday_integrity.recover_retained_observations(
            connection, sorted(anchors, key=str), now=datetime.now(UTC), apply=apply,
            failures=tally.failures,
        ),
    ) or {"scores_recovered": 0, "statuses_corrected": 0, "fixture_ids": []}  # fmt: skip
    remediated_ids.update(UUID(fid) for fid in retained["fixture_ids"])

    moved = {
        str(c[k])[:10] for c in tally.corrections for k in ("prior_kickoff_at", "kickoff_at")
        if c.get(k)
    } | orphan_moved_dates  # fmt: skip
    return {
        # A failed cluster is contained and listed; the others' resolutions stand.
        "status": "COMPLETED",
        "policy_version": POLICY,
        "applied": apply,
        "date": day.isoformat(),
        "timezone": timezone,
        "window": [scan[0].isoformat(), scan[1].isoformat()],
        "fixtures_examined": len(anchors),
        "awaiting_results_examined": len(awaiting_ids),
        "awaiting_results_resolved": len(awaiting_ids & remediated_ids),
        "reassigned_orphans_consolidated": orphans_consolidated,
        "reschedule_twins_consolidated": reschedule_resolved,
        "scores_recovered": retained["scores_recovered"],
        "statuses_corrected": retained["statuses_corrected"],
        "unique_fixtures_remediated": len(remediated_ids & anchors),
        "resolved": tally.outcomes.get("RESOLVED", 0),
        "outcomes": dict(sorted(tally.outcomes.items())),
        "kickoff_corrections": tally.corrections,
        "aliases": tally.aliases,
        "remaining": tally.remaining,
        "dismissed": tally.dismissed,
        "dispositions": _dispositions(tally),
        "team_identity": identity,
        "unexamined_clusters": max(0, len(groups) - MAX_CLUSTERS),
        # Failed pairs (and stages) by class; each is retried by a later run. Permission
        # refusals name the provider so a run after its access returns can retry them.
        "failures": tally.failures[:200],
        "failure_counts": pair_failures.counts(tally.failures),
        "permission_refusals": pair_failures.permission_refusals(tally.failures)[:200],
        "cluster_errors": [
            f"{','.join(item['fixture_ids']) or item['stage']}: {item['class']}: {item['reason']}"
            for item in tally.failures[:20]
        ],
        "duration_ms": round((clock.monotonic() - started) * 1000),
        # Kickoff corrections can move fixtures to other days; the page refreshes these.
        "affected_dates": sorted({day.isoformat()} | moved),
        **({"competition_id": str(competition_root)} if competition_root is not None else {}),
    }


def _served_anchors(
    connection: Connection[Any], fixture_ids: Sequence[UUID]
) -> list[dict[str, Any]]:
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(_ANCHORS, {"fixtures": list(fixture_ids)}).fetchall()


def _anchored_groups(
    connection: Connection[Any], anchors: Sequence[dict[str, Any]]
) -> list[list[UUID]]:
    """The candidate clusters around ``anchors``, plus the anchors together when no
    cluster already holds them all: the caller saw them as one match, so the assessment
    says what keeps them apart."""
    kickoffs = [row["kickoff_at"] for row in anchors]
    scan = (min(kickoffs) - WINDOW, max(kickoffs) + WINDOW + timedelta(microseconds=1))
    teams = sorted({row[side] for row in anchors for side in ("home", "away")}, key=str)
    rows: dict[UUID, dict[str, Any]] = {}
    for root in sorted({row["root"] for row in anchors}, key=str):
        rows |= {r["fixture_id"]: r for r in _candidate_rows(connection, scan, root, teams)}
    ids = {row["fixture_id"] for row in anchors}
    groups = [sorted(g, key=str) for g in clusters(candidate_pairs(list(rows.values()), ids))]
    if len(ids) > 1 and not any(ids <= set(group) for group in groups):
        groups.append(sorted(ids, key=str))
    return sorted(groups, key=lambda group: [str(item) for item in group])


def _competition_prerequisites(
    connection: Connection[Any],
    tally: _Tally,
    roots: set[UUID],
    apply: bool,
    *,
    keep_transaction: bool = False,
) -> int:
    """Join the competition copies that keep the remaining clusters apart, where the
    reviewed competition rules prove them one competition. Returns the redirects."""
    if not any(
        str(code).split(":")[0] == "DIFFERENT_COMPETITION_ROOTS"
        for cluster in tally.remaining for code in cluster["blockers"]
    ):  # fmt: skip
        return 0
    redirects = competition_redirects.provisional_canonical_candidates(connection, roots)
    joined = {item.competition: item.root for item in redirects}
    if not keep_transaction:
        _idle(connection)
    if len({joined.get(root, root) for root in roots}) == len(roots):
        return 0
    return competition_redirects.record(connection, redirects) if apply else len(redirects)


def _run_resolve_fixtures(
    connection: Connection[Any],
    fixture_ids: Sequence[UUID],
    *,
    apply: bool,
    keep_transaction: bool,
) -> dict[str, Any]:
    tally = _Tally()
    if not keep_transaction:
        _idle(connection)
    anchors = _served_anchors(connection, fixture_ids)
    redirected = 0
    if len(anchors) > 1:
        ids = [row["fixture_id"] for row in anchors]
        _stage(
            connection,
            tally,
            "orphans",
            lambda: _resolve_matchday_orphans(connection, set(ids), tally, apply),
            keep_transaction=keep_transaction,
        )
        for record in (
            _stage(
                connection,
                tally,
                "same_day",
                lambda: same_day.resolve_same_day(
                    connection, fixture_ids=ids, apply=apply, failures=tally.failures
                ),
                keep_transaction=keep_transaction,
            )
            or []
        ):
            _settled(tally, [], record, same_day.RESOLUTION_VERSION)
        anchors = _served_anchors(connection, fixture_ids) if apply else anchors
    if len(anchors) > 1:
        _assess_groups(connection, tally, anchors, apply, keep_transaction=keep_transaction)
        roots = {row["root"] for row in anchors}
        redirected = (
            _stage(
                connection,
                tally,
                "competition",
                lambda: _competition_prerequisites(
                    connection, tally, roots, apply, keep_transaction=keep_transaction
                ),
                keep_transaction=keep_transaction,
            )
            or 0
        )
        if redirected and apply:
            tally.remaining.clear()
            tally.dismissed.clear()
            anchors = _served_anchors(connection, fixture_ids)
            _assess_groups(connection, tally, anchors, apply, keep_transaction=keep_transaction)
    return {
        "policy_version": POLICY,
        "applied": apply,
        "served": len(_served_anchors(connection, fixture_ids)),
        "resolved": tally.outcomes.get("RESOLVED", 0),
        "competition_redirects": redirected,
        "remaining": tally.remaining,
        "dismissed": tally.dismissed,
        "failures": tally.failures,
    }


def resolve_fixtures(
    connection: Connection[Any],
    fixture_ids: Sequence[UUID],
    *,
    apply: bool = True,
    authorize_worker_publication: bool = False,
) -> dict[str, Any]:
    """Resolve Duplicates for the named fixtures only, by the matchday's own rules.

    For a caller that found several fixtures for one match (an external prediction with
    multiple candidates): only the clusters around those fixtures are assessed, never the
    day. A competition copy that keeps a cluster apart is redirected first when the
    competition rules prove it, then the clusters are assessed once more. Split team
    identities stay with R08's backup-gated batches. Safe to repeat.

    When ``authorize_worker_publication`` is true, the cluster resolution runs inside one
    transaction guarded by ``football.authorize_worker_publication()`` so the worker
    publication lock stays held across every write for that cluster.
    """
    if authorize_worker_publication:
        with connection.transaction():
            connection.execute("SELECT football.authorize_worker_publication()")
            return _run_resolve_fixtures(
                connection, fixture_ids, apply=apply, keep_transaction=True
            )
    return _run_resolve_fixtures(connection, fixture_ids, apply=apply, keep_transaction=False)


def _assess_groups(
    connection: Connection[Any],
    tally: _Tally,
    anchors: Sequence[dict[str, Any]],
    apply: bool,
    *,
    keep_transaction: bool = False,
) -> None:
    for group in (
        _stage(
            connection,
            tally,
            "candidates",
            lambda: _anchored_groups(connection, anchors),
            keep_transaction=keep_transaction,
        )
        or []
    ):
        if frozenset(map(str, group)) not in tally.failed_sets():
            _candidates(connection, tally, group, apply)


# UTC days where one served team ID plays twice within the window (any competition),
# or where two served fixtures of one competition root within the window differ in
# both team IDs but share each side's first distinctive name word (both clubs split,
# as Sevilla v Malaga on 6 and 7 December 2026). Only a reason to look: the matchday
# rules decide each candidate.
_CANDIDATE_DAYS = """
WITH served AS MATERIALIZED (
    SELECT f.fixture_id,f.kickoff_at,f.home_team_id,f.away_team_id,
           football.product_competition_root(f.competition_id) AS root,
           {home_key} AS home_key,{away_key} AS away_key
    FROM football.product_fixtures f
    JOIN football.product_teams home ON home.team_id=f.home_team_id
    JOIN football.product_teams away ON away.team_id=f.away_team_id
    WHERE f.kickoff_at>=%(start)s AND f.kickoff_at<%(end)s AND {served}
), sides AS MATERIALIZED (
    SELECT fixture_id,kickoff_at,home_team_id AS team FROM served
    UNION ALL SELECT fixture_id,kickoff_at,away_team_id FROM served
)
SELECT (a.kickoff_at AT TIME ZONE 'UTC')::date
FROM sides a
JOIN sides b
  ON b.team=a.team AND b.fixture_id<>a.fixture_id
 AND b.kickoff_at BETWEEN a.kickoff_at-%(window)s AND a.kickoff_at+%(window)s
UNION
SELECT (a.kickoff_at AT TIME ZONE 'UTC')::date
FROM served a
JOIN served b
  ON b.root=a.root AND b.fixture_id<>a.fixture_id
 AND b.kickoff_at BETWEEN a.kickoff_at-%(window)s AND a.kickoff_at+%(window)s
 AND b.home_team_id<>a.home_team_id AND b.away_team_id<>a.away_team_id
 AND b.home_key=a.home_key AND b.away_key=a.away_key
ORDER BY 1
""".format(
    served=SERVED.format(f="f"), home_key=_name_key("home.name"), away_key=_name_key("away.name")
)


def candidate_days(connection: Connection[Any], first: date, last: date) -> list[date]:
    start, _ = matchday_window(first, "UTC")
    _, end = matchday_window(last, "UTC")
    rows = connection.execute(_CANDIDATE_DAYS, {"start": start, "end": end, "window": WINDOW})
    days = [row[0] for row in rows]
    _idle(connection)
    return days


_TEAM_DAYS = """
SELECT DISTINCT (f.kickoff_at AT TIME ZONE 'UTC')::date FROM football.product_fixtures f
WHERE f.home_team_id=ANY(%(teams)s::uuid[]) OR f.away_team_id=ANY(%(teams)s::uuid[])
"""


def days_for_teams(connection: Connection[Any], teams: Iterable[UUID]) -> list[date]:
    """Candidate days on which one of ``teams`` plays: what a team merge can settle."""
    played = {row[0] for row in connection.execute(_TEAM_DAYS, {"teams": sorted(set(teams))})}
    _idle(connection)
    if not played:
        return []
    return [day for day in candidate_days(connection, min(played), max(played)) if day in played]


def history_candidate_days(connection: Connection[Any]) -> list[date]:
    """Every candidate day from the first stored fixture to the last."""
    bounds = connection.execute(
        "SELECT min(kickoff_at)::date,max(kickoff_at)::date FROM football.product_fixtures"
    ).fetchone()
    _idle(connection)
    if not bounds or bounds[0] is None:
        return []
    return candidate_days(connection, bounds[0], bounds[1])


def sweep_order(days: Iterable[date], today: date) -> list[date]:
    """Current and upcoming days first, then history from the most recent back."""
    recent = today - timedelta(days=2)
    unique = set(days)
    return sorted(d for d in unique if d >= recent) + sorted(
        (d for d in unique if d < recent), reverse=True
    )


def resolve_range(
    connection: Connection[Any], first: date, last: date, *, apply: bool = True
) -> dict[str, Any]:
    """The historical sweep: every candidate UTC day in ``[first, last]``, each committed
    on its own, so an interrupted sweep loses at most one day and a rerun skips what is
    already settled. One day's failure is recorded and the sweep goes on."""
    started = clock.monotonic()
    days = candidate_days(connection, first, last)
    totals: Counter[str] = Counter()
    failed: list[dict[str, str]] = []
    for day in days:
        try:
            result = resolve_matchday(connection, day, "UTC", apply=apply)
        except (psycopg.Error, ValueError, ResolutionError) as error:
            if connection.info.transaction_status != TransactionStatus.IDLE:
                connection.rollback()
            failed.append({"date": day.isoformat(), "error": str(error)[:300]})
            continue
        totals.update(result["dispositions"])
        totals["TEAM_MERGES"] += int(result["team_identity"].get("merged", 0))
        print(json.dumps({"date": day.isoformat(), "dispositions": result["dispositions"],
                          "ms": result["duration_ms"]}), flush=True)  # fmt: skip
    return {
        "status": "COMPLETED" if not failed else "COMPLETED_WITH_FAILURES",
        "policy_version": POLICY,
        "from": first.isoformat(),
        "to": last.isoformat(),
        "candidate_days": len(days),
        "totals": dict(sorted(totals.items())),
        "failed_days": failed,
        "duration_ms": round((clock.monotonic() - started) * 1000),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=resolve_matchday.__doc__)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--matchday", type=date.fromisoformat, required=True)
    parser.add_argument("--timezone", default="UTC")
    parser.add_argument("--competition-id", type=UUID)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    with psycopg.connect(args.database_url, application_name="matchforge-matchday-duplicates") as c:
        result = resolve_matchday(
            c,
            args.matchday,
            args.timezone,
            competition_id=args.competition_id,
            apply=not args.dry_run,
        )
    print(json.dumps(result, default=str, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
