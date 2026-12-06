"""The kickoff a consolidated real match was played at, and its correction on the survivor.

Copies of one match can carry different kickoffs: a provider's stale schedule, a time
zone applied twice, a date-only placeholder, a slot the match was moved away from. The
copy that survives a duplicate decision must show the real kickoff, chosen from
evidence, never from which copy is newest or holds the score.

Each active provider native of every member votes with its newest observation; a
native never observed votes with its fixture row. Placeholders (date-only rows,
``23:59:59.999`` stamps) and slots a provider declared postponed, cancelled or
abandoned are explained, not counted. A provider whose natives disagree with each
other is no evidence.

* An official schedule correction, or an earlier governed correction, on a member wins.
* Soccerway is the primary authority: its kickoff is accepted when another provider
  corroborates it, or when no two other providers agree on a different one.
* Without Soccerway, one kickoff all qualified providers agree on, or one that at
  least two providers support and more providers support than any other, is accepted.
* Anything else is inconclusive: the survivor keeps its kickoff and the unresolved
  kickoff is recorded, so no time is invented.

``apply`` moves the survivor (and its history row) to the accepted kickoff and records
the prior kickoff and the kickoffs the evidence rejected in
``football.fixture_kickoff_corrections``; a provider re-reporting a rejected kickoff
then cannot move the survivor back (``rejects_kickoff``). ``reverse`` restores the
prior kickoff while the survivor still shows the corrected one.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.rows import namedtuple_row
from psycopg.types.json import Jsonb

PRIMARY_AUTHORITY = "soccerway"
NOT_PLAYED = frozenset({"POSTPONED", "CANCELLED", "ABANDONED"})
ACCEPTED, CONFIRMED, INCONCLUSIVE = "ACCEPTED", "CONFIRMED", "INCONCLUSIVE"
OFFICIAL_SCHEDULE_CORRECTION = "official fixture schedule corrected"
# Offsets a wrong time zone produces: whole or half hours, at most 14 hours.
TIMEZONE_STEP = timedelta(minutes=30)
TIMEZONE_MAX = timedelta(hours=14)

# Every active native of the members with its newest observation (none if never observed).
_VOTES = """
SELECT m.match_id,p.code,m.provider_match_id,o.kickoff_at,o.canonical_status,o.observed_at
FROM football.match_provider_mappings m
JOIN football.providers p ON p.id=m.provider_id
LEFT JOIN LATERAL (
    SELECT o.kickoff_at,o.canonical_status,o.observed_at
    FROM football.product_provider_fixture_observations o
    WHERE o.provider_code=p.code AND o.provider_match_id=m.provider_match_id
    ORDER BY o.observed_at DESC,o.observation_id DESC LIMIT 1) o ON true
WHERE m.match_id=ANY(%s::uuid[]) AND m.valid_to IS NULL
ORDER BY m.match_id,p.code,m.provider_match_id
"""

# Members whose kickoff an official correction or an earlier governed correction set.
_GOVERNED = """
SELECT f.fixture_id,f.kickoff_at,'OFFICIAL_SCHEDULE'
FROM football.product_fixtures f
WHERE f.fixture_id=ANY(%(ids)s::uuid[]) AND EXISTS (
    SELECT 1 FROM football.product_provider_mapping_decisions d
    WHERE d.candidate_fixture_id=f.fixture_id AND d.disposition='MANUAL_ACCEPTED'
      AND d.reason=%(official)s)
UNION
SELECT f.fixture_id,f.kickoff_at,'GOVERNED_CORRECTION'
FROM football.product_fixtures f
JOIN football.fixture_kickoff_corrections k
  ON k.fixture_id=f.fixture_id AND k.reversed_at IS NULL AND k.status='APPLIED'
 AND k.kickoff_at=f.kickoff_at
WHERE f.fixture_id=ANY(%(ids)s::uuid[])
"""


@dataclass(frozen=True)
class Vote:
    fixture_id: UUID
    provider: str
    native: str
    kickoff_at: datetime
    status: str | None
    observed_at: datetime | None
    source: str  # OBSERVATION or FIXTURE_ROW
    exclusion: str | None = None

    def record(self) -> dict[str, Any]:
        return {
            "fixture_id": str(self.fixture_id),
            "provider": self.provider,
            "native": self.native,
            "kickoff_at": self.kickoff_at.isoformat(),
            "status": self.status,
            "observed_at": self.observed_at.isoformat() if self.observed_at else None,
            "source": self.source,
            "exclusion": self.exclusion,
        }


def placeholder(kickoff: datetime) -> bool:
    """A date-only stamp (end of day) stands for "time unknown", not a kickoff."""
    return kickoff.microsecond == 999999 or (kickoff.hour, kickoff.minute, kickoff.second) == (
        23,
        59,
        59,
    )


def votes(connection: Connection[Any], members: Sequence[Any]) -> list[Vote]:
    by_id = {member.fixture_id: member for member in members}
    found: list[Vote] = []
    for fixture, provider, native, kickoff, status, observed in connection.execute(
        _VOTES, ([member.fixture_id for member in members],)
    ):
        member = by_id[fixture]
        source = "OBSERVATION" if kickoff is not None else "FIXTURE_ROW"
        when = kickoff if kickoff is not None else member.kickoff_at
        state = status if kickoff is not None else member.status
        exclusion = None
        if placeholder(when) or (source == "FIXTURE_ROW" and member.kickoff_precision != "EXACT"):
            exclusion = "PLACEHOLDER_TIME"
        elif state in NOT_PLAYED:
            exclusion = "SLOT_NOT_PLAYED"
        found.append(Vote(fixture, provider, native, when, state, observed, source, exclusion))
    # A provider whose own natives disagree contradicts itself and proves nothing.
    kickoffs: dict[str, set[datetime]] = defaultdict(set)
    for vote in found:
        if vote.exclusion is None:
            kickoffs[vote.provider].add(vote.kickoff_at)
    return [
        replace(vote, exclusion="PROVIDER_CONTRADICTS_ITSELF")
        if vote.exclusion is None and len(kickoffs[vote.provider]) > 1
        else vote
        for vote in found
    ]


def _support(found: Sequence[Vote]) -> dict[datetime, set[str]]:
    support: dict[datetime, set[str]] = defaultdict(set)
    for vote in found:
        if vote.exclusion is None:
            support[vote.kickoff_at].add(vote.provider)
    return support


def _choose(
    found: Sequence[Vote], governed: Sequence[tuple[UUID, datetime, str]]
) -> tuple[datetime | None, str, list[str]]:
    """The accepted kickoff, its authority and the providers that support it."""
    governed_kickoffs = {row[1] for row in governed}
    if len(governed_kickoffs) == 1:
        return next(iter(governed_kickoffs)), governed[0][2], []
    if len(governed_kickoffs) > 1:
        return None, "CONFLICTING_GOVERNED_KICKOFFS", []
    support = _support(found)
    if not support:
        return None, "NO_QUALIFIED_EVIDENCE", []
    primary = [kickoff for kickoff, providers in support.items() if PRIMARY_AUTHORITY in providers]
    if len(primary) == 1:
        kickoff = primary[0]
        corroborating = sorted(support[kickoff] - {PRIMARY_AUTHORITY})
        rival = max((len(p) for k, p in support.items() if k != kickoff), default=0)
        if corroborating or rival < 2:
            return kickoff, "SOCCERWAY", corroborating
        return None, "CONFLICTING_EVIDENCE", []
    ranked = sorted(support.items(), key=lambda item: (-len(item[1]), item[0]))
    if len(ranked) == 1:
        return ranked[0][0], "UNCONTESTED", sorted(ranked[0][1])
    if len(ranked[0][1]) >= 2 and len(ranked[0][1]) > len(ranked[1][1]):
        return ranked[0][0], "PROVIDER_CONSENSUS", sorted(ranked[0][1])
    return None, "CONFLICTING_EVIDENCE", []


def classify(vote: Vote, accepted: datetime | None, newest: datetime | None) -> str:
    """Why a kickoff differs from the accepted one."""
    if vote.exclusion is not None:
        return vote.exclusion
    if accepted is None or vote.kickoff_at == accepted:
        return "UNDECIDED" if accepted is None else "SUPPORTS"
    if vote.source == "FIXTURE_ROW" or (
        newest is not None and vote.observed_at is not None and vote.observed_at < newest
    ):
        return "OUTDATED_SCHEDULE"
    gap = abs(vote.kickoff_at - accepted)
    if gap <= TIMEZONE_MAX and gap % TIMEZONE_STEP == timedelta(0):
        return "TIMEZONE_DISCREPANCY"
    return "INCORRECT_PROVIDER_OBSERVATION"


def members(connection: Connection[Any], fixture_ids: Sequence[UUID]) -> list[Any]:
    """The fields ``decide`` reads, for callers without their own fixture rows."""
    with connection.cursor(row_factory=namedtuple_row) as cursor:
        return cursor.execute(
            """SELECT f.fixture_id,f.kickoff_at,f.status,
                      coalesce((SELECT h.source_kickoff_precision
                                FROM football.product_team_match_history h
                                WHERE h.fixture_id=f.fixture_id LIMIT 1),
                               'EXACT') AS kickoff_precision
               FROM football.product_fixtures f WHERE f.fixture_id=ANY(%s::uuid[])
               ORDER BY f.fixture_id""",
            (list(fixture_ids),),
        ).fetchall()


def unresolved(decision: dict[str, Any], authority: str) -> dict[str, Any]:
    """The decision downgraded to tracking: the kickoff stays as it is."""
    return {
        **decision,
        "status": INCONCLUSIVE,
        "authority": authority,
        "recommended_kickoff_at": None,
        "rejected_kickoffs": [],
    }


def decide(connection: Connection[Any], members: Sequence[Any], survivor: Any) -> dict[str, Any]:
    """The kickoff decision shown in the preview and applied with the consolidation."""
    kickoffs = sorted({member.kickoff_at for member in members})
    found = votes(connection, members)
    governed = [
        (row[0], row[1], row[2])
        for row in connection.execute(
            _GOVERNED,
            {"ids": [m.fixture_id for m in members], "official": OFFICIAL_SCHEDULE_CORRECTION},
        )
    ]
    accepted, authority, supporters = _choose(found, governed)
    newest = max(
        (v.observed_at for v in found if v.observed_at and v.kickoff_at == accepted), default=None
    )
    status = (
        INCONCLUSIVE
        if accepted is None
        else CONFIRMED
        if accepted == survivor.kickoff_at
        else ACCEPTED
    )
    rejected = sorted(
        ({m.kickoff_at for m in members} | {v.kickoff_at for v in found}) - {accepted}
        if accepted is not None
        else set()
    )
    return {
        "status": status,
        "authority": authority,
        "survivor_kickoff_at": survivor.kickoff_at.isoformat(),
        "recommended_kickoff_at": accepted.isoformat() if accepted else None,
        "supported_by": supporters,
        "member_kickoffs": {str(m.fixture_id): m.kickoff_at.isoformat() for m in members},
        "differs": len(kickoffs) > 1 or (accepted is not None and accepted != survivor.kickoff_at),
        "rejected_kickoffs": [item.isoformat() for item in rejected],
        "governed": [
            {"fixture_id": str(row[0]), "kickoff_at": row[1].isoformat(), "kind": row[2]}
            for row in governed
        ],
        "evidence": [
            {**vote.record(), "assessment": classify(vote, accepted, newest)} for vote in found
        ],
    }


def apply(
    connection: Connection[Any],
    decision: dict[str, Any],
    survivor: UUID,
    request_id: str,
    version: str,
    actor: str,
) -> dict[str, Any] | None:
    """Correct the survivor's kickoff, or record that it stays unresolved.

    Nothing is recorded when every copy already shows one kickoff and the evidence
    agrees with it.
    """
    if not decision["differs"]:
        return None
    prior = datetime.fromisoformat(decision["survivor_kickoff_at"])
    if decision["status"] == INCONCLUSIVE:
        kickoff = None
        status = "UNRESOLVED"
    else:
        kickoff = datetime.fromisoformat(decision["recommended_kickoff_at"])
        status = "APPLIED"
    if kickoff is not None and kickoff != prior:
        moved = connection.execute(
            """UPDATE football.product_fixtures SET kickoff_at=%s,updated_at=clock_timestamp()
               WHERE fixture_id=%s AND kickoff_at=%s""",
            (kickoff, survivor, prior),
        ).rowcount
        if moved != 1:
            raise ValueError("the survivor's kickoff changed since the preview; preview again")
        connection.execute(
            """UPDATE football.product_team_match_history SET kickoff_at=%s
               WHERE fixture_id=%s AND kickoff_at=%s""",
            (kickoff, survivor, prior),
        )
    connection.execute(
        """INSERT INTO football.fixture_kickoff_corrections
               (fixture_id,request_id,resolution_version,status,prior_kickoff_at,kickoff_at,
                rejected_kickoffs,authority,evidence,actor)
           VALUES (%s,%s,%s,%s,%s,%s,%s::timestamptz[],%s,%s,%s)""",
        (
            survivor, request_id, version, status, prior, kickoff,
            decision["rejected_kickoffs"], decision["authority"], Jsonb(decision), actor,
        ),
    )  # fmt: skip
    return {
        "status": status,
        "prior_kickoff_at": prior.isoformat(),
        "kickoff_at": kickoff.isoformat() if kickoff else None,
        "authority": decision["authority"],
    }


def reverse(connection: Connection[Any], request_id: str, reversal: str) -> dict[str, Any] | None:
    """Restore the prior kickoff while the survivor still shows the corrected one."""
    row = connection.execute(
        """UPDATE football.fixture_kickoff_corrections
              SET reversed_at=clock_timestamp(),reversal_request_id=%s
            WHERE request_id=%s AND reversed_at IS NULL
        RETURNING fixture_id,status,prior_kickoff_at,kickoff_at""",
        (reversal, request_id),
    ).fetchone()
    if row is None:
        return None
    fixture, status, prior, kickoff = row
    restored = False
    if status == "APPLIED" and kickoff != prior:
        restored = bool(
            connection.execute(
                """UPDATE football.product_fixtures
                      SET kickoff_at=%s,updated_at=clock_timestamp()
                    WHERE fixture_id=%s AND kickoff_at=%s""",
                (prior, fixture, kickoff),
            ).rowcount
        )
        if restored:
            connection.execute(
                """UPDATE football.product_team_match_history SET kickoff_at=%s
                   WHERE fixture_id=%s AND kickoff_at=%s""",
                (prior, fixture, kickoff),
            )
    return {
        "fixture_id": str(fixture),
        "status": status,
        "restored_kickoff_at": prior.isoformat() if restored else None,
    }


REJECTED_KICKOFF = """EXISTS (
    SELECT 1 FROM football.fixture_kickoff_corrections k
    WHERE k.fixture_id={fixture} AND k.reversed_at IS NULL AND k.status='APPLIED'
      AND {kickoff}=ANY(k.rejected_kickoffs))"""


def rejects_kickoff(connection: Connection[Any], fixture: UUID, kickoff: datetime) -> bool:
    """A governed correction ruled this kickoff out for the fixture."""
    row = connection.execute(
        "SELECT " + REJECTED_KICKOFF.format(fixture="%s", kickoff="%s::timestamptz"),
        (fixture, kickoff),
    ).fetchone()
    return bool(row and row[0])
