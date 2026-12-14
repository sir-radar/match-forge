"""The kickoff a consolidated real match was played at, and its correction on the survivor.

Copies of one match can carry different kickoffs: a provider's stale schedule, a time
zone applied twice, a date-only placeholder, a slot the match was moved away from. The
copy that survives a duplicate decision must show the real kickoff, chosen from
evidence, never from which copy is newest or holds the score.

Each active provider native of every member votes with its newest observation; a
native never observed votes with its fixture row. Placeholders (date-only rows,
``23:59:59.999`` stamps) and slots a provider declared postponed, cancelled or
abandoned are explained, not counted. A schedule read before another provider saw
the match played at a different kickoff is outdated, not counted (#910). A provider
whose natives disagree with each other is no evidence.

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
from typing import Any, cast
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import namedtuple_row
from psycopg.types.json import Jsonb

from football.product.fixture_attribution import correction_attribution

PRIMARY_AUTHORITY = "soccerway"
NOT_PLAYED = frozenset({"POSTPONED", "CANCELLED", "ABANDONED"})
PLAYED = frozenset({"LIVE", "HALF_TIME", "FINISHED", "AWARDED", "SUSPENDED", "INTERRUPTED"})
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
  -- A correction that withdrew an unreliable time leaves a date, not a kickoff.
  AND to_char(f.kickoff_at AT TIME ZONE 'UTC','HH24:MI:SS')<>'23:59:59'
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


def witnessed(vote: Vote) -> bool:
    """The provider reported the match under way or over after its kickoff had passed."""
    return (
        vote.source == "OBSERVATION"
        and vote.status in PLAYED
        and vote.observed_at is not None
        and vote.observed_at >= vote.kickoff_at
    )


def _supersede_schedules(found: Sequence[Vote]) -> list[Vote]:
    """A schedule nobody refreshed loses to a provider that watched the match played.

    A scheduled report read before another provider's in-play or final report of a
    different kickoff, and before that kickoff, is an outdated schedule: a provisional
    date (the Saturday 15:00 placeholder before broadcast picks) is not evidence
    against the match being played elsewhere. A fixture-row vote is never superseded:
    a provider that writes the row directly may have refreshed it. Witnessed reports
    that disagree with each other supersede nothing.
    """
    witnesses = [vote for vote in found if vote.exclusion is None and witnessed(vote)]
    if len({vote.kickoff_at for vote in witnesses}) != 1:
        return list(found)
    seen = witnesses[0].kickoff_at
    newest = max(vote.observed_at for vote in witnesses if vote.observed_at is not None)
    return [
        replace(vote, exclusion="OUTDATED_SCHEDULE")
        if vote.exclusion is None
        and vote.kickoff_at != seen
        and vote.status not in PLAYED
        and vote.observed_at is not None
        and vote.observed_at < newest
        and vote.observed_at < seen
        else vote
        for vote in found
    ]


def _denied_canonical_providers(connection: Connection[Any], providers: Sequence[str]) -> set[str]:
    """Providers the provider control ledger holds below CANONICAL FULL."""
    unique = sorted(set(providers))
    if not unique:
        return set()
    rows = connection.execute(
        """SELECT DISTINCT d.provider_code
           FROM football.provider_admission_decisions d
           WHERE d.provider_code = ANY(%s::text[])
             AND (SELECT p.level
                  FROM football.provider_permission(d.provider_code, 'CANONICAL', NULL, '{}') p)
                 <> 'FULL'""",
        (unique,),
    ).fetchall()
    return {str(row[0]) for row in rows}


def _build_votes(
    members: Sequence[Any],
    raw_rows: Sequence[tuple[Any, ...]],
    denied: set[str],
) -> list[Vote]:
    by_id = {member.fixture_id: member for member in members}
    found: list[Vote] = []
    for fixture, provider, native, kickoff, status, observed in raw_rows:
        member = by_id.get(fixture)
        if member is None:
            continue
        source = "OBSERVATION" if kickoff is not None else "FIXTURE_ROW"
        when = kickoff if kickoff is not None else member.kickoff_at
        state = status if kickoff is not None else member.status
        exclusion = None
        if provider in denied:
            exclusion = "PROVIDER_NOT_PERMITTED"
        elif placeholder(when) or (source == "FIXTURE_ROW" and member.kickoff_precision != "EXACT"):
            exclusion = "PLACEHOLDER_TIME"
        elif state in NOT_PLAYED:
            exclusion = "SLOT_NOT_PLAYED"
        found.append(Vote(fixture, provider, native, when, state, observed, source, exclusion))
    found = _supersede_schedules(found)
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


def votes(connection: Connection[Any], members: Sequence[Any]) -> list[Vote]:
    raw_rows = connection.execute(_VOTES, ([member.fixture_id for member in members],)).fetchall()
    denied = _denied_canonical_providers(connection, [str(row[1]) for row in raw_rows])
    return _build_votes(members, raw_rows, denied)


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


def _build_decision(
    members: Sequence[Any],
    survivor: Any,
    found: Sequence[Vote],
    governed: Sequence[tuple[UUID, datetime, str]],
) -> dict[str, Any]:
    kickoffs = sorted({member.kickoff_at for member in members})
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


def decide_batch(
    connection: Connection[Any],
    groups: Sequence[tuple[Sequence[Any], Any]],
) -> list[dict[str, Any]]:
    """Evaluate kickoff authority for many fixture groups in three batched SQL queries."""
    if not groups:
        return []
    all_ids = sorted({m.fixture_id for group, _ in groups for m in group}, key=str)
    raw_rows = connection.execute(_VOTES, (all_ids,)).fetchall()
    denied = _denied_canonical_providers(connection, [str(row[1]) for row in raw_rows])
    governed_rows = [
        (row[0], row[1], row[2])
        for row in connection.execute(
            _GOVERNED,
            {"ids": all_ids, "official": OFFICIAL_SCHEDULE_CORRECTION},
        )
    ]
    votes_by_fixture: dict[UUID, list[tuple[Any, ...]]] = defaultdict(list)
    for row in raw_rows:
        votes_by_fixture[row[0]].append(row)
    gov_by_fixture: dict[UUID, list[tuple[UUID, datetime, str]]] = defaultdict(list)
    for row in governed_rows:
        gov_by_fixture[row[0]].append(row)
    decisions: list[dict[str, Any]] = []
    for group_members, survivor in groups:
        group_raw = [r for m in group_members for r in votes_by_fixture.get(m.fixture_id, ())]
        group_gov = [r for m in group_members for r in gov_by_fixture.get(m.fixture_id, ())]
        found = _build_votes(group_members, group_raw, denied)
        decisions.append(_build_decision(group_members, survivor, found, group_gov))
    return decisions


def decide(connection: Connection[Any], members: Sequence[Any], survivor: Any) -> dict[str, Any]:
    """The kickoff decision shown in the preview and applied with the consolidation."""
    return decide_batch(connection, [(members, survivor)])[0]


def record_correction(
    connection: Connection[Any],
    decision: dict[str, Any],
    fixture: UUID,
    request_id: str,
    version: str,
    actor: str,
    status: str,
    prior: datetime,
    kickoff: datetime | None,
) -> UUID:
    """Add one ledger row; a fixture write then names it as its attribution."""
    row = connection.execute(
        """INSERT INTO football.fixture_kickoff_corrections
               (fixture_id,request_id,resolution_version,status,prior_kickoff_at,kickoff_at,
                rejected_kickoffs,authority,evidence,actor)
           VALUES (%s,%s,%s,%s,%s,%s,%s::timestamptz[],%s,%s,%s)
           RETURNING correction_id""",
        (
            fixture, request_id, version, status, prior, kickoff,
            decision["rejected_kickoffs"], decision["authority"], Jsonb(decision), actor,
        ),
    ).fetchone()  # fmt: skip
    assert row is not None
    return cast(UUID, row[0])


def apply(
    connection: Connection[Any],
    decision: dict[str, Any],
    survivor: UUID,
    request_id: str,
    version: str,
    actor: str,
    *,
    precision: str | None = None,
) -> dict[str, Any] | None:
    """Correct the survivor's kickoff, or record that it stays unresolved.

    Nothing is recorded when every copy already shows one kickoff and the evidence
    agrees with it. ``precision`` also sets the history row's kickoff precision, in the
    same write, so one history decision carries both.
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
    # Recorded first: the fixture write names this row.
    correction = record_correction(
        connection, decision, survivor, request_id, version, actor, status, prior, kickoff
    )
    if kickoff is not None and kickoff != prior:
        with correction_attribution(connection, correction):
            moved = connection.execute(
                """UPDATE football.product_fixtures SET kickoff_at=%s,updated_at=clock_timestamp()
                   WHERE fixture_id=%s AND kickoff_at=%s""",
                (kickoff, survivor, prior),
            ).rowcount
        if moved != 1:
            raise ValueError("the survivor's kickoff changed since the preview; preview again")
        connection.execute(
            """UPDATE football.product_team_match_history
                  SET kickoff_at=%s,source_kickoff_precision=COALESCE(%s,source_kickoff_precision)
               WHERE fixture_id=%s AND kickoff_at IS DISTINCT FROM %s""",
            (kickoff, precision, survivor, kickoff),
        )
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
        RETURNING fixture_id,status,prior_kickoff_at,kickoff_at,correction_id""",
        (reversal, request_id),
    ).fetchone()
    if row is None:
        return None
    fixture, status, prior, kickoff, correction = row
    restored = False
    if status == "APPLIED" and kickoff != prior:
        with correction_attribution(connection, correction):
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


def record_unresolved(
    connection: Connection[Any],
    decision: dict[str, Any],
    survivor: UUID,
    request_id: str,
    version: str,
    actor: str,
) -> bool:
    """Idempotently record an unresolved kickoff case for automatic re-evaluation.

    Returns True when a new UNRESOLVED ledger row was written, False when an identical
    active UNRESOLVED row already tracks this fixture.
    """
    prior = datetime.fromisoformat(decision["survivor_kickoff_at"])
    existing = connection.execute(
        """SELECT status,prior_kickoff_at,authority
           FROM football.fixture_kickoff_corrections
           WHERE fixture_id=%s AND reversed_at IS NULL
           ORDER BY created_at DESC,correction_id DESC LIMIT 1""",
        (survivor,),
    ).fetchone()
    if (
        existing is not None
        and existing[0] == "UNRESOLVED"
        and existing[1] == prior
        and existing[2] == decision["authority"]
    ):
        return False
    connection.execute(
        """INSERT INTO football.fixture_kickoff_corrections
               (fixture_id,request_id,resolution_version,status,prior_kickoff_at,kickoff_at,
                rejected_kickoffs,authority,evidence,actor)
           VALUES (%s,%s,%s,'UNRESOLVED',%s,NULL,%s::timestamptz[],%s,%s,%s)""",
        (
            survivor,
            request_id,
            version,
            prior,
            [],
            decision["authority"],
            Jsonb(decision),
            actor,
        ),
    )
    return True


def postpone_unresolved(connection: Connection[Any], fixture: UUID, kickoff: datetime) -> bool:
    """Postpone a scheduled fixture whose kickoff an open unresolved case tracks."""
    case = connection.execute(
        """SELECT correction_id FROM football.fixture_kickoff_corrections
           WHERE fixture_id=%s AND reversed_at IS NULL AND status='UNRESOLVED'
             AND prior_kickoff_at=%s
           ORDER BY created_at DESC,correction_id DESC LIMIT 1""",
        (fixture, kickoff),
    ).fetchone()
    if case is None:
        return False
    with correction_attribution(connection, case[0]):
        return bool(
            connection.execute(
                """UPDATE football.product_fixtures
                      SET status='POSTPONED',updated_at=clock_timestamp()
                    WHERE fixture_id=%s AND status='SCHEDULED' AND kickoff_at=%s""",
                (fixture, kickoff),
            ).rowcount
        )


_DESTINATION_TWINS = """
WITH subject AS (
    SELECT f.fixture_id,
           football.product_competition_root(f.competition_id) AS comp_root,
           football.product_team_merge_at(f.home_team_id, statement_timestamp()) AS home_root,
           football.product_team_merge_at(f.away_team_id, statement_timestamp()) AS away_root
    FROM football.product_fixtures f
    WHERE f.fixture_id = %(fixture)s
)
SELECT other.fixture_id
FROM subject s
JOIN football.product_serving_fixtures other
  ON other.fixture_id <> s.fixture_id
 AND other.kickoff_at BETWEEN %(target)s - %(window)s AND %(target)s + %(window)s
WHERE football.product_competition_root(other.competition_id) = s.comp_root
  AND football.product_team_merge_at(other.home_team_id, statement_timestamp()) = s.home_root
  AND football.product_team_merge_at(other.away_team_id, statement_timestamp()) = s.away_root
ORDER BY other.fixture_id
"""


def destination_twins(
    connection: Connection[Any],
    fixture_id: UUID,
    target_kickoff: datetime,
    *,
    window: timedelta = timedelta(hours=36),
) -> list[UUID]:
    """Other served fixtures for the same canonical pairing near ``target_kickoff``."""
    rows = connection.execute(
        _DESTINATION_TWINS,
        {"fixture": fixture_id, "target": target_kickoff, "window": window},
    ).fetchall()
    return [row[0] for row in rows]


REASSESSMENT_VERSION = "KickoffReassessmentV1"
REASSESSMENT_ACTOR = "system:kickoff-reassessment"
REASSESS_BATCH = 1000

# Fixtures to weigh again: a survivor whose newest live correction left the kickoff
# unresolved, a served fixture whose in-play or final reports (its own natives' or
# an absorbed copy's) name a kickoff other than the served one or disagree, and a
# served SCHEDULED/POSTPONED fixture whose latest non-placeholder Soccerway or
# corroborated provider observations disagree with the served kickoff.
_CANDIDATES = """
WITH unresolved AS (
    SELECT k.fixture_id
    FROM (SELECT DISTINCT ON (fixture_id) fixture_id,status
          FROM football.fixture_kickoff_corrections
          WHERE reversed_at IS NULL
            AND (%(fixtures)s::uuid[] IS NULL OR fixture_id=ANY(%(fixtures)s::uuid[]))
          ORDER BY fixture_id,created_at DESC,correction_id DESC) k
    WHERE k.status='UNRESOLVED'
), latest AS (
    SELECT DISTINCT ON (o.provider_code,o.provider_match_id)
           o.provider_code,o.canonical_fixture_id,o.kickoff_at,o.canonical_status,o.observed_at
    FROM football.product_provider_fixture_observations o
    WHERE o.canonical_fixture_id IS NOT NULL
      AND (%(start)s::timestamptz IS NULL OR o.kickoff_at>=%(start)s - interval '14 days')
      AND (%(end)s::timestamptz IS NULL OR o.kickoff_at<%(end)s + interval '14 days')
      AND (%(fixtures)s::uuid[] IS NULL OR o.canonical_fixture_id=ANY(%(fixtures)s::uuid[]))
    ORDER BY o.provider_code,o.provider_match_id,o.observed_at DESC,o.observation_id DESC
), witnessed AS (
    SELECT coalesce(r.representative_fixture_id,l.canonical_fixture_id) AS fixture_id,
           l.kickoff_at
    FROM latest l
    LEFT JOIN football.fixture_identity_resolutions r
      ON r.member_fixture_id=l.canonical_fixture_id AND r.active
     AND r.resolution_status='DUPLICATE_RESOLVED'
    WHERE l.canonical_status=ANY(%(played)s) AND l.observed_at>=l.kickoff_at
), conflicting AS (
    SELECT w.fixture_id
    FROM witnessed w
    JOIN football.product_serving_fixtures f ON f.fixture_id=w.fixture_id
    WHERE (%(start)s::timestamptz IS NULL OR f.kickoff_at>=%(start)s)
      AND (%(end)s::timestamptz IS NULL OR f.kickoff_at<%(end)s)
    GROUP BY w.fixture_id,f.kickoff_at
    HAVING count(DISTINCT w.kickoff_at)>1 OR min(w.kickoff_at)<>f.kickoff_at
), scheduled_disagreement AS (
    SELECT coalesce(r.representative_fixture_id,l.canonical_fixture_id) AS fixture_id
    FROM latest l
    LEFT JOIN football.fixture_identity_resolutions r
      ON r.member_fixture_id=l.canonical_fixture_id AND r.active
     AND r.resolution_status='DUPLICATE_RESOLVED'
    JOIN football.product_serving_fixtures f
      ON f.fixture_id=coalesce(r.representative_fixture_id,l.canonical_fixture_id)
    WHERE f.status IN ('SCHEDULED','POSTPONED')
      AND (%(start)s::timestamptz IS NULL OR f.kickoff_at>=%(start)s)
      AND (%(end)s::timestamptz IS NULL OR f.kickoff_at<%(end)s)
      AND l.kickoff_at<>f.kickoff_at
      AND l.canonical_status<>ALL(%(not_played)s)
      AND NOT (extract(hour FROM l.kickoff_at AT TIME ZONE 'UTC')=23
               AND extract(minute FROM l.kickoff_at AT TIME ZONE 'UTC')=59
               AND extract(second FROM l.kickoff_at AT TIME ZONE 'UTC')>=59)
    GROUP BY 1,l.kickoff_at
    HAVING bool_or(l.provider_code=%(primary)s) OR count(DISTINCT l.provider_code)>=2
)
SELECT c.fixture_id,
       ARRAY(SELECT r.member_fixture_id FROM football.fixture_identity_resolutions r
             WHERE r.representative_fixture_id=c.fixture_id AND r.active
               AND r.resolution_status='DUPLICATE_RESOLVED'
               AND r.member_fixture_id<>c.fixture_id
             ORDER BY r.member_fixture_id) AS absorbed
FROM (SELECT fixture_id FROM unresolved
      UNION SELECT fixture_id FROM conflicting
      UNION SELECT fixture_id FROM scheduled_disagreement) c
JOIN football.product_fixtures f ON f.fixture_id=c.fixture_id
WHERE (%(competition_root)s::uuid IS NULL
       OR football.product_competition_root(f.competition_id)=%(competition_root)s)
ORDER BY c.fixture_id
LIMIT %(limit)s
"""


def _consolidate_with_destination_twin(
    connection: Connection[Any],
    survivor_id: UUID,
    twins: Sequence[UUID],
    actor: str,
) -> tuple[bool, str | None]:
    """Consolidate a relocating fixture into its destination-day twin instead of duplicating it."""
    from football.product import fixture_duplicate_reports as reports
    from football.product.fixture_matchday_duplicates import ACCEPTED_WARNINGS, DISTINCT

    record = reports._automatic(
        connection,
        [survivor_id, *twins],
        True,
        ACCEPTED_WARNINGS,
        actor,
    )
    if record.get("status") == "CONSOLIDATED":
        return True, None
    codes = {str(item).split(":")[0] for item in record.get("blockers", [])}
    if codes & DISTINCT:
        return False, "DISTINCT_MATCH"
    return False, str(record.get("refusal") or ",".join(record.get("blockers", [])) or "TWIN_HELD")


def _apply_reassessment_candidate(
    connection: Connection[Any],
    survivor_id: UUID,
    absorbed: Sequence[UUID],
    apply_changes: bool,
) -> dict[str, Any]:
    from psycopg.errors import CheckViolation

    from football.storage.locks import (
        FIXTURE_CROSSWALK_LOCK,
        IDENTITY_ADMISSION_LOCK,
        acquire_locks,
    )

    found = members(connection, [survivor_id, *absorbed])
    survivor = next(m for m in found if m.fixture_id == survivor_id)
    ruling = decide(connection, found, survivor)
    outcome: dict[str, Any] = {
        "fixture_id": str(survivor_id),
        "status": ruling["status"],
        "authority": ruling["authority"],
        "prior_kickoff_at": ruling["survivor_kickoff_at"],
        "kickoff_at": ruling["recommended_kickoff_at"],
        "applied": False,
    }
    if ruling["status"] == ACCEPTED and _score_disagrees(
        connection, [survivor_id, *absorbed], ruling["recommended_kickoff_at"]
    ):
        outcome["refusal"] = "WITNESS_FINAL_SCORE_DISAGREES"
        return outcome
    if (
        ruling["status"] == INCONCLUSIVE
        or not apply_changes
        or not _needs_record(connection, survivor_id, ruling)
    ):
        return outcome
    if ruling["status"] == ACCEPTED and ruling["recommended_kickoff_at"]:
        target = datetime.fromisoformat(ruling["recommended_kickoff_at"])
        twins = destination_twins(connection, survivor_id, target)
        if twins:
            consolidated, twin_refusal = _consolidate_with_destination_twin(
                connection, survivor_id, twins, REASSESSMENT_ACTOR
            )
            if consolidated:
                outcome["applied"] = True
                outcome["consolidated"] = True
                return outcome
            if twin_refusal != "DISTINCT_MATCH":
                outcome["refusal"] = f"DESTINATION_TWIN:{twin_refusal}"
                return outcome
    try:
        with connection.transaction():
            acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
            connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents IMMEDIATE")
            apply(
                connection,
                {**ruling, "differs": True},
                survivor_id,
                str(uuid4()),
                REASSESSMENT_VERSION,
                REASSESSMENT_ACTOR,
            )
            connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents DEFERRED")
        outcome["applied"] = True
    except (CheckViolation, ValueError) as error:
        connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents DEFERRED")
        outcome["refusal"] = str(error).splitlines()[0][:300]
    return outcome


def reassess_kickoffs(
    connection: Connection[Any],
    *,
    fixture_ids: Sequence[UUID] | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    competition_root: UUID | None = None,
    apply_changes: bool = True,
    limit: int = REASSESS_BATCH,
) -> list[dict[str, Any]]:
    """Weigh doubtful kickoffs again; apply what the evidence now settles.

    A conflict recorded when a stale schedule stood level with the report of the match
    being played (#910) is settled once the evidence decides; a still-inconclusive
    kickoff records nothing new, and an applied correction leaves the fixture agreeing
    with its witnesses, so repeated runs stay idempotent. Each survivor is written in
    its own short transaction/savepoint so locks are never held across candidates.
    """
    with connection.transaction():
        rows = connection.execute(
            _CANDIDATES,
            {
                "fixtures": list(fixture_ids) if fixture_ids else None,
                "start": start,
                "end": end,
                "competition_root": competition_root,
                "played": sorted(PLAYED),
                "not_played": sorted(NOT_PLAYED),
                "primary": PRIMARY_AUTHORITY,
                "limit": limit,
            },
        ).fetchall()
    return [
        _apply_reassessment_candidate(connection, survivor_id, absorbed, apply_changes)
        for survivor_id, absorbed in rows
    ]


def _score_disagrees(connection: Connection[Any], ids: Sequence[UUID], kickoff: str) -> bool:
    """A final reported at the accepted kickoff that is not the survivor's final.

    The same pairing played at another time with another score is another match (a
    second meeting, a mapped native gone wrong), never a reason to move this one.
    """
    row = connection.execute(
        """SELECT EXISTS (
               SELECT 1 FROM football.product_fixtures f
               JOIN football.product_provider_fixture_observations o
                 ON o.canonical_fixture_id=ANY(%(ids)s::uuid[])
                AND o.kickoff_at=%(kickoff)s::timestamptz
                AND o.canonical_status IN ('FINISHED','AWARDED')
                AND o.home_score IS NOT NULL
               WHERE f.fixture_id=%(survivor)s AND f.status IN ('FINISHED','AWARDED')
                 AND (o.home_score,o.away_score)
                     IS DISTINCT FROM (f.home_score,f.away_score))""",
        {"ids": list(ids), "kickoff": kickoff, "survivor": ids[0]},
    ).fetchone()
    return bool(row and row[0])


def _needs_record(connection: Connection[Any], fixture: UUID, ruling: dict[str, Any]) -> bool:
    """A move, or a confirmation that closes an open unresolved correction."""
    if ruling["status"] == ACCEPTED:
        return True
    row = connection.execute(
        """SELECT status FROM football.fixture_kickoff_corrections
           WHERE fixture_id=%s AND reversed_at IS NULL
           ORDER BY created_at DESC,correction_id DESC LIMIT 1""",
        (fixture,),
    ).fetchone()
    return row is not None and row[0] == "UNRESOLVED"


SYNC_LOOKBACK = timedelta(days=3)
SYNC_LOOKAHEAD = timedelta(days=2)


def settle_doubtful_kickoffs(connection: Connection[Any], now: datetime) -> int:
    """Every operational sync settles what new evidence decides around today."""
    return sum(
        1
        for outcome in reassess_kickoffs(
            connection, start=now - SYNC_LOOKBACK, end=now + SYNC_LOOKAHEAD
        )
        if outcome["applied"]
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Census every served fixture's kickoff against its evidence; --apply corrects."""
    import argparse
    import json
    import os

    import psycopg

    parser = argparse.ArgumentParser(description=(main.__doc__ or "").splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write the corrections")
    parser.add_argument("--start", type=datetime.fromisoformat)
    parser.add_argument("--end", type=datetime.fromisoformat)
    parser.add_argument("--limit", type=int, default=100000)
    args = parser.parse_args(argv)
    with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
        outcomes = reassess_kickoffs(
            connection, start=args.start, end=args.end,
            apply_changes=args.apply, limit=args.limit,
        )  # fmt: skip
    summary: dict[str, Any] = {"candidates": len(outcomes), "applied": 0, "by_status": {}}
    for outcome in outcomes:
        key = f"{outcome['status']}:{outcome['authority']}"
        summary["by_status"][key] = summary["by_status"].get(key, 0) + 1
        summary["applied"] += outcome["applied"]
    summary["refusals"] = [o for o in outcomes if o.get("refusal")]
    summary["changed"] = [
        o for o in outcomes
        if o["kickoff_at"] is not None and o["kickoff_at"] != o["prior_kickoff_at"]
    ]  # fmt: skip
    print(json.dumps(summary, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
