"""Same-event reconciliation for fixtures split by an unlinked team identity.

Two providers can describe one match while naming one of its teams differently
(OL Lyonnes / Lyon, SL Benfica / Benfica). When that team has no admitted mapping,
the second provider creates its own team and therefore its own fixture, and the
exact-identity matchers never pair them: they compare both team IDs.

This module pairs those fixtures by the team they do share. One team cannot play two
matches at once, so two fixtures of the same canonical competition at the same exact
kickoff, with the same effective team on the same side, describe one event unless
something contradicts it. A cluster is resolved automatically only when nothing does:

* every member has an exact kickoff, the cluster has one shared side and at most four
  members, and exactly one member is VERIFIED (the representative);
* the shared team is trusted for every provider registered on the members;
* the differing teams are not both mapped by one provider, have never met, and do not
  play anywhere else at that kickoff;
* their women's and youth markers agree, with the competition's markers included;
* a score both sides finished agrees, and a non-final score never exceeds the final one.

Names never admit a cluster; their markers can only block one. A cluster with more
than one VERIFIED member is left for a ProductTeamMergeV1 decision, because both teams
are independently trusted. Resolving writes DUPLICATE_RESOLVED rows for the other
members under ``ProductFixtureSameEventV1``. Source rows, provider mappings, forecasts
and history stay as they are; deactivating the rows reverses the decision.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import batched, groupby
from pathlib import Path
from typing import Any, TextIO
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from football.product.competition_identity import competition_markers
from football.product.domain import sha256_json
from football.product.external_match_context import name_form
from football.storage.locks import FIXTURE_CROSSWALK_LOCK, IDENTITY_ADMISSION_LOCK, acquire_locks

RESOLUTION_VERSION = "ProductFixtureSameEventV1"
RESOLUTION_REASON = "Shared trusted team at the same competition and exact kickoff"
MAX_MEMBERS = 4
# The sync's own pass looks at recent and upcoming fixtures; the backfill covers history.
SYNC_WINDOW_BEFORE = timedelta(days=21)
SYNC_WINDOW_AFTER = timedelta(days=60)
FINAL_STATUSES = frozenset({"FINISHED", "AWARDED"})
UNSETTLED_STATUSES = frozenset({"POSTPONED", "CANCELLED", "ABANDONED"})
QUARANTINES = frozenset({"AMBIGUOUS_QUARANTINED", "IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED"})

AUTO_ELIGIBLE = "AUTO_ELIGIBLE"
REVIEW_REQUIRED = "REVIEW_REQUIRED"
CONFLICT = "CONFLICT"
RESOLVED = "RESOLVED"

# Fixtures in competition kickoff slots holding more than one fixture. Members already
# resolved as duplicates of another fixture are not candidates.
_EDGES = """
WITH scope AS MATERIALIZED (
    SELECT DISTINCT f.competition_id,f.kickoff_at FROM football.product_fixtures f
    WHERE (%(fixtures)s::uuid[] IS NULL OR f.fixture_id=ANY(%(fixtures)s::uuid[]))
      AND (%(start)s::timestamptz IS NULL OR f.kickoff_at>=%(start)s)
      AND (%(end)s::timestamptz IS NULL OR f.kickoff_at<%(end)s)
), slots AS MATERIALIZED (
    SELECT f.competition_id,f.kickoff_at FROM scope s
    JOIN football.product_fixtures f USING (competition_id,kickoff_at)
    GROUP BY 1,2 HAVING count(*)>1
), adjusted AS MATERIALIZED (
    -- Only these teams can have an effective identity other than the stored one.
    SELECT tm.team_id FROM football.product_identity_admissions a
    JOIN football.team_provider_mappings tm ON tm.id=a.mapping_id
    WHERE a.entity_type='team' AND a.canonical_id<>tm.team_id
    UNION SELECT absorbed_team_id FROM football.product_team_merge_decisions
), members AS MATERIALIZED (
    SELECT f.fixture_id,f.competition_id,f.kickoff_at,
           CASE WHEN f.home_team_id IN (SELECT team_id FROM adjusted)
                THEN football.product_fixture_team_at(f.fixture_id,f.home_team_id,
                                                      statement_timestamp())
                ELSE f.home_team_id END AS home_team_id,
           CASE WHEN f.away_team_id IN (SELECT team_id FROM adjusted)
                THEN football.product_fixture_team_at(f.fixture_id,f.away_team_id,
                                                      statement_timestamp())
                ELSE f.away_team_id END AS away_team_id
    FROM slots s JOIN football.product_fixtures f USING (competition_id,kickoff_at)
    WHERE NOT EXISTS (
        SELECT 1 FROM football.fixture_identity_resolutions r
        WHERE r.member_fixture_id=f.fixture_id AND r.active
          AND r.resolution_status='DUPLICATE_RESOLVED'
          AND r.representative_fixture_id<>f.fixture_id)
)
SELECT competition_id,kickoff_at,fixture_id,home_team_id,away_team_id FROM members
ORDER BY competition_id,kickoff_at,fixture_id
"""

_MEMBERS = """
SELECT e.fixture_id,e.competition_id,c.name AS competition,e.kickoff_at,
       e.home_team_id,home.name AS home,e.away_team_id,away.name AS away,
       e.status,e.home_score,e.away_score,e.result_score_basis,e.identity_status,
       r.resolution_status,r.resolution_version,r.representative_fixture_id,
       h.fixture_id IS NOT NULL AS has_history,
       EXISTS (SELECT 1 FROM football.fixture_identity_resolutions old
               WHERE old.member_fixture_id=e.fixture_id AND NOT old.active
                 AND old.resolution_version=%s) AS reversed,
       coalesce(h.source_kickoff_precision,'EXACT') AS kickoff_precision,
       coalesce((SELECT array_agg(DISTINCT p.code ORDER BY p.code)
                 FROM football.match_provider_mappings mm
                 JOIN football.providers p ON p.id=mm.provider_id
                 WHERE mm.match_id=e.fixture_id AND mm.valid_to IS NULL),'{}') AS providers
FROM football.product_effective_fixtures e
JOIN football.product_competitions c ON c.competition_id=e.competition_id
JOIN football.product_teams home ON home.team_id=e.home_team_id
JOIN football.product_teams away ON away.team_id=e.away_team_id
LEFT JOIN football.fixture_identity_resolutions r ON r.member_fixture_id=e.fixture_id AND r.active
LEFT JOIN football.product_team_match_history h ON h.fixture_id=e.fixture_id
WHERE e.fixture_id=ANY(%s::uuid[])
"""

# Which providers map each team, and through which a mapping is trusted.
_TEAM_PROVIDERS = """
SELECT m.effective_team_id,p.code,
       bool_or(m.mapping_confidence=1 AND
               football.product_mapping_trusted('team',m.id,m.effective_team_id))
FROM football.product_effective_team_mappings m JOIN football.providers p ON p.id=m.provider_id
WHERE m.effective_team_id=ANY(%s::uuid[]) AND m.valid_to IS NULL
GROUP BY 1,2
"""

# Other fixtures a team plays at a given kickoff, outside the cluster being checked.
_ELSEWHERE = """
SELECT k.team_id,k.kickoff_at,f.fixture_id
FROM unnest(%s::uuid[],%s::timestamptz[]) k(team_id,kickoff_at)
JOIN football.product_fixtures f ON f.kickoff_at=k.kickoff_at
 AND k.team_id IN (f.home_team_id,f.away_team_id)
WHERE NOT EXISTS (
    SELECT 1 FROM football.fixture_identity_resolutions r
    WHERE r.member_fixture_id=f.fixture_id AND r.active
      AND r.resolution_status='DUPLICATE_RESOLVED' AND r.representative_fixture_id<>f.fixture_id)
"""

# Any fixture between two teams proves they are different teams.
_MET = """
SELECT k.left_id,k.right_id FROM unnest(%s::uuid[],%s::uuid[]) k(left_id,right_id)
WHERE EXISTS (SELECT 1 FROM football.product_fixtures f
              WHERE (f.home_team_id,f.away_team_id) IN ((k.left_id,k.right_id),
                                                       (k.right_id,k.left_id)))
"""


@dataclass(frozen=True, slots=True)
class Member:
    fixture_id: UUID
    competition_id: UUID
    competition: str
    kickoff_at: datetime
    home_team_id: UUID
    home: str
    away_team_id: UUID
    away: str
    status: str
    home_score: int | None
    away_score: int | None
    result_score_basis: str
    identity_status: str
    resolution_status: str | None
    resolution_version: str | None
    representative_fixture_id: UUID | None
    has_history: bool
    reversed: bool
    kickoff_precision: str
    providers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Facts:
    """Database facts about the teams of the clusters being classified."""

    providers: dict[UUID, dict[str, bool]]
    elsewhere: dict[tuple[UUID, datetime], set[UUID]]
    met: set[frozenset[UUID]]


def shared_side(members: Sequence[Member]) -> str | None:
    """The side every member has the same team on, while the other side differs."""
    for side, other in (("home", "away"), ("away", "home")):
        shared = {getattr(member, side + "_team_id") for member in members}
        differing = {getattr(member, other + "_team_id") for member in members}
        if len(shared) == 1 and len(differing) == len(members):
            return side
    return None


def differing_team(member: Member, side: str) -> tuple[UUID, str]:
    other = "away" if side == "home" else "home"
    return getattr(member, other + "_team_id"), getattr(member, other)


def markers(member: Member, side: str) -> frozenset[str]:
    """Women's, youth and reserve markers of the differing team, competition included."""
    _, name = differing_team(member, side)
    return name_form(name).markers | competition_markers(member.competition)


def scores_agree(left: Member, right: Member) -> bool:
    """A final score must match; a non-final score cannot exceed the final one."""
    scored = [m for m in (left, right) if m.home_score is not None and m.away_score is not None]
    finals = [m for m in scored if m.status in FINAL_STATUSES]
    if len({(m.home_score, m.away_score) for m in finals}) > 1:
        return False
    if len({m.result_score_basis for m in finals} - {"UNKNOWN"}) > 1:
        return False
    if not finals:
        return True
    final = finals[0]
    return all(
        m.home_score <= final.home_score and m.away_score <= final.away_score  # type: ignore[operator]
        for m in scored
    )


def classify(members: Sequence[Member], facts: Facts) -> dict[str, Any]:
    """Classify one cluster; the representative is chosen only when auto-eligible."""
    ordered = sorted(members, key=lambda member: str(member.fixture_id))
    result: dict[str, Any] = {
        "policy_version": RESOLUTION_VERSION,
        "fixtures": [str(member.fixture_id) for member in ordered],
        "representative_fixture_id": None,
        "reasons": [],
    }
    resolved = [
        member
        for member in ordered
        if member.resolution_status == "DUPLICATE_RESOLVED"
        and member.representative_fixture_id in {m.fixture_id for m in ordered}
    ]
    if resolved and len(resolved) == len(ordered) - 1:
        result["classification"] = RESOLVED
        result["representative_fixture_id"] = str(resolved[0].representative_fixture_id)
        return result
    conflicts, reviews = _conflicts(ordered, facts), _reviews(ordered, facts)
    if conflicts:
        result["classification"], result["reasons"] = CONFLICT, conflicts + reviews
        return result
    if reviews:
        result["classification"], result["reasons"] = REVIEW_REQUIRED, reviews
        return result
    representative = next(member for member in ordered if member.identity_status == "VERIFIED")
    result["classification"] = AUTO_ELIGIBLE
    result["representative_fixture_id"] = str(representative.fixture_id)
    return result


def _conflicts(members: Sequence[Member], facts: Facts) -> list[str]:
    side = shared_side(members)
    if side is None:
        return []
    reasons = []
    differing = [differing_team(member, side)[0] for member in members]
    if len({markers(member, side) for member in members}) > 1:
        reasons.append("TEAM_CATEGORY_MARKERS_DISAGREE")
    if any(
        not scores_agree(left, right)
        for index, left in enumerate(members)
        for right in members[index + 1 :]
    ):
        reasons.append("SCORE_CONFLICT")
    for index, left in enumerate(differing):
        for right in differing[index + 1 :]:
            shared = set(facts.providers.get(left, {})) & set(facts.providers.get(right, {}))
            if shared:
                reasons.append("ONE_PROVIDER_LISTS_BOTH_TEAMS")
            if frozenset((left, right)) in facts.met:
                reasons.append("DIFFERING_TEAMS_HAVE_MET")
    cluster = {member.fixture_id for member in members}
    if any(
        facts.elsewhere.get((team, member.kickoff_at), set()) - cluster
        for team, member in zip(differing, members, strict=True)
    ):
        reasons.append("DIFFERING_TEAM_PLAYS_ELSEWHERE_AT_KICKOFF")
    return sorted(set(reasons))


def _reviews(members: Sequence[Member], facts: Facts) -> list[str]:
    return sorted(
        set(_state_reviews(members) + _representative_reviews(members) + _trust(members, facts))
    )


def _state_reviews(members: Sequence[Member]) -> list[str]:
    checks = {
        "NO_SINGLE_SHARED_SIDE": shared_side(members) is None,
        "TOO_MANY_MEMBERS": len(members) > MAX_MEMBERS,
        "DATE_ONLY_KICKOFF": any(m.kickoff_precision != "EXACT" for m in members),
        "PREVIOUSLY_REVERSED": any(m.reversed for m in members),
        "UNSETTLED_FIXTURE_STATUS": any(m.status in UNSETTLED_STATUSES for m in members),
        "EXISTING_QUARANTINE": any(m.resolution_status in QUARANTINES for m in members),
        "EXISTING_RESOLUTION": any(
            m.resolution_status not in QUARANTINES | {None, "UNIQUE"} for m in members
        ),
    }
    return [reason for reason, failed in checks.items() if failed]


def _representative_reviews(members: Sequence[Member]) -> list[str]:
    verified = [member for member in members if member.identity_status == "VERIFIED"]
    if not verified:
        return ["NO_VERIFIED_MEMBER"]
    if len(verified) > 1:
        return ["TEAM_MERGE_REQUIRED"]
    reasons = []
    others = [member for member in members if member is not verified[0]]
    if any(member.resolution_status is not None for member in others):
        reasons.append("MEMBER_HAS_ACTIVE_RESOLUTION")
    # Serving the representative must not hide the only final result.
    if verified[0].status not in FINAL_STATUSES and any(
        member.status in FINAL_STATUSES for member in others
    ):
        reasons.append("REPRESENTATIVE_RESULT_NOT_FINAL")
    return reasons


def _trust(members: Sequence[Member], facts: Facts) -> list[str]:
    side = shared_side(members)
    if side is None:
        return []
    trusted = facts.providers.get(getattr(members[0], side + "_team_id"), {})
    registered = {provider for member in members for provider in member.providers}
    if not registered or any(not trusted.get(provider) for provider in registered):
        return ["SHARED_TEAM_NOT_TRUSTED_FOR_EVERY_PROVIDER"]
    return []


def clusters(edges: Iterable[tuple[UUID, UUID]]) -> list[list[UUID]]:
    parent: dict[UUID, UUID] = {}

    def find(item: UUID) -> UUID:
        parent.setdefault(item, item)
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    for left, right in edges:
        parent[find(left)] = find(right)
    groups: dict[UUID, list[UUID]] = defaultdict(list)
    for item in list(parent):
        groups[find(item)].append(item)
    return sorted((sorted(group, key=str) for group in groups.values()), key=lambda g: str(g[0]))


def same_event_edges(
    connection: Connection[Any],
    *,
    fixture_ids: Sequence[UUID] | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[tuple[UUID, UUID]]:
    """Fixture pairs with one team the same on the same side and the other different."""
    rows = connection.execute(
        _EDGES,
        {
            "fixtures": list(fixture_ids) if fixture_ids is not None else None,
            "start": start,
            "end": end,
        },
    ).fetchall()
    return slot_edges(rows)


def slot_edges(rows: Iterable[Sequence[Any]]) -> list[tuple[UUID, UUID]]:
    """Pairs within one (competition, kickoff) slot that share exactly one side's team.

    Rows are (competition, kickoff, fixture, home, away), ordered by slot.
    """
    edges = []
    for _, slot in groupby(rows, key=lambda row: (row[0], row[1])):
        fixtures = list(slot)
        for index, (_, _, left, left_home, left_away) in enumerate(fixtures):
            for _, _, right, right_home, right_away in fixtures[index + 1 :]:
                if (left_home == right_home) != (left_away == right_away):
                    edges.append((left, right))
    return edges


def _facts(connection: Connection[Any], groups: Sequence[Sequence[Member]]) -> Facts:
    teams = {member.home_team_id for group in groups for member in group} | {
        member.away_team_id for group in groups for member in group
    }
    providers: dict[UUID, dict[str, bool]] = defaultdict(dict)
    for team, provider, trusted in connection.execute(_TEAM_PROVIDERS, (list(teams),)):
        providers[team][provider] = bool(trusted)
    keys: list[tuple[UUID, datetime]] = []
    pairs: list[tuple[UUID, UUID]] = []
    for group in groups:
        side = shared_side(group)
        if side is None:
            continue
        differing = [differing_team(member, side)[0] for member in group]
        keys.extend(
            (team, member.kickoff_at) for team, member in zip(differing, group, strict=True)
        )
        pairs.extend(
            (left, right) for i, left in enumerate(differing) for right in differing[i + 1 :]
        )
    elsewhere: dict[tuple[UUID, datetime], set[UUID]] = defaultdict(set)
    if keys:
        for team, kickoff, fixture in connection.execute(
            _ELSEWHERE, ([key[0] for key in keys], [key[1] for key in keys])
        ):
            elsewhere[(team, kickoff)].add(fixture)
    met = (
        {
            frozenset(row)
            for row in connection.execute(
                _MET, ([pair[0] for pair in pairs], [pair[1] for pair in pairs])
            )
        }
        if pairs
        else set()
    )
    return Facts(dict(providers), dict(elsewhere), met)


def classify_clusters(
    connection: Connection[Any], groups: Sequence[Sequence[UUID]]
) -> Iterator[tuple[dict[str, Any], list[Member]]]:
    fixtures = [fixture for group in groups for fixture in group]
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(_MEMBERS, (RESOLUTION_VERSION, fixtures)).fetchall()
    by_id = {
        row["fixture_id"]: Member(**{**row, "providers": tuple(row["providers"])}) for row in rows
    }
    members = [[by_id[fixture] for fixture in group if fixture in by_id] for group in groups]
    facts = _facts(connection, members)
    for group in members:
        if len(group) > 1:
            yield classify(group, facts), group


def _evidence(decision: dict[str, Any], members: Sequence[Member]) -> dict[str, Any]:
    side = shared_side(members)
    assert side is not None
    return {
        "policy_version": RESOLUTION_VERSION,
        "representative_fixture_id": decision["representative_fixture_id"],
        "competition_id": str(members[0].competition_id),
        "kickoff_at": members[0].kickoff_at.isoformat(),
        "shared_side": side.upper(),
        "shared_team_id": str(getattr(members[0], side + "_team_id")),
        "members": member_records(members),
    }


def member_records(members: Sequence[Member]) -> list[dict[str, Any]]:
    return [
        {
            "fixture_id": str(member.fixture_id),
            "identity_status": member.identity_status,
            "providers": list(member.providers),
            "home_team_id": str(member.home_team_id),
            "home": member.home,
            "away_team_id": str(member.away_team_id),
            "away": member.away,
            "status": member.status,
            "score": (
                None if member.home_score is None else [member.home_score, member.away_score]
            ),
        }
        for member in members
    ]


def _write(connection: Connection[Any], decision: dict[str, Any], members: list[Member]) -> int:
    evidence = _evidence(decision, members)
    representative = UUID(decision["representative_fixture_id"])
    written = 0
    for member in members:
        if member.fixture_id == representative:
            continue
        row = connection.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                   canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                   resolution_status,selected_competition_id,resolution_reason,evidence_json,
                   evidence_sha256,resolution_version,active,created_at)
               SELECT %s,%s,%s,'DUPLICATE_RESOLVED',%s,%s,%s,%s,%s,true,%s
               WHERE NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions
                                 WHERE member_fixture_id=%s AND active)
               ON CONFLICT DO NOTHING RETURNING 1""",
            (
                representative,
                member.fixture_id,
                representative,
                member.competition_id,
                RESOLUTION_REASON,
                Jsonb(evidence),
                sha256_json(evidence),
                RESOLUTION_VERSION,
                datetime.now(UTC),
                member.fixture_id,
            ),
        ).fetchone()
        written += row is not None
    return written


def resolve_same_event_fixtures(
    connection: Connection[Any],
    *,
    fixture_ids: Sequence[UUID] | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> int:
    """Resolve the auto-eligible clusters in scope; the caller holds both identity locks.

    Returns the number of member rows written. Classification is repeated under the
    caller's locks, so concurrent mapping changes cannot slip between check and write.
    """
    groups = clusters(same_event_edges(connection, fixture_ids=fixture_ids, start=start, end=end))
    written = 0
    for decision, members in classify_clusters(connection, groups):
        if decision["classification"] == AUTO_ELIGIBLE:
            written += _write(connection, decision, members)
    return written


def sync_window(now: datetime) -> tuple[datetime, datetime]:
    return now - SYNC_WINDOW_BEFORE, now + SYNC_WINDOW_AFTER


# -- Backfill and census -------------------------------------------------------------------


def census(
    connection: Connection[Any],
    output: TextIO,
    *,
    start: datetime | None,
    end: datetime | None,
    apply: bool,
    batch_size: int,
) -> dict[str, Any]:
    """Classify every cluster in range; with ``apply``, resolve auto-eligible ones in batches.

    Each batch is its own transaction under the identity locks and is classified again
    there, so an interrupted run resumes by running again: resolved members leave the
    candidate pairs and are not written twice.
    """
    with connection.transaction():
        groups = clusters(same_event_edges(connection, start=start, end=end))
    counts: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    providers: Counter[str] = Counter()
    written = 0
    for page in batched(groups, batch_size, strict=False):
        with connection.transaction():
            if apply:
                acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
            for decision, members in classify_clusters(connection, page):
                if apply and decision["classification"] == AUTO_ELIGIBLE:
                    written += _write(connection, decision, members)
                    decision["applied"] = True
                counts[decision["classification"]] += 1
                reasons.update(decision["reasons"])
                providers["/".join(sorted({p for m in members for p in m.providers}))] += 1
                record = {**decision, "members": member_records(members)}
                print(json.dumps(record, default=str, sort_keys=True), file=output)
    summary = {
        "kind": "summary",
        "policy_version": RESOLUTION_VERSION,
        "mode": "APPLY" if apply else "DRY_RUN",
        "clusters": len(groups),
        "classifications": dict(counts),
        "reasons": dict(reasons),
        "providers": dict(providers.most_common(20)),
        "member_rows_written": written,
        "range": [start.isoformat() if start else None, end.isoformat() if end else None],
    }
    print(json.dumps(summary, sort_keys=True), file=output)
    return summary


def reverse(connection: Connection[Any], fixture_ids: Sequence[UUID]) -> int:
    """Deactivate this policy's rows for the named members (at most 500 per call)."""
    if not 1 <= len(fixture_ids) <= 500:
        raise ValueError("reversal names 1 to 500 member fixtures")
    with connection.transaction():
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        return connection.execute(
            """UPDATE football.fixture_identity_resolutions SET active=false
               WHERE active AND resolution_version=%s AND member_fixture_id=ANY(%s::uuid[])""",
            (RESOLUTION_VERSION, list(fixture_ids)),
        ).rowcount


def add_same_event_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--output", type=Path, required=True, help="JSON lines report to write")
    parser.add_argument("--start", type=datetime.fromisoformat, help="first kickoff (inclusive)")
    parser.add_argument("--end", type=datetime.fromisoformat, help="last kickoff (exclusive)")
    parser.add_argument("--apply", action="store_true", help="resolve AUTO_ELIGIBLE clusters")
    parser.add_argument("--batch-size", type=int, default=200)
    parser.add_argument(
        "--reverse",
        type=Path,
        help="file of member fixture UUIDs whose ProductFixtureSameEventV1 rows to deactivate",
    )


def run_same_event(args: argparse.Namespace) -> int:
    if not 1 <= args.batch_size <= 500:
        raise ValueError("--batch-size must be between 1 and 500")
    with psycopg.connect(args.database_url) as connection:
        if args.reverse:
            members = [UUID(item) for item in args.reverse.read_text().split()]
            print(json.dumps({"deactivated": reverse(connection, members)}))
            return 0
        if not args.apply:
            connection.read_only = True
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as output:
            summary = census(
                connection,
                output,
                start=args.start,
                end=args.end,
                apply=args.apply,
                batch_size=args.batch_size,
            )
    print(json.dumps(summary, sort_keys=True))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    add_same_event_arguments(parser)
    return run_same_event(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
