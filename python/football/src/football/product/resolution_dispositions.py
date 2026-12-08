"""Terminal disposition of Resolution Center cases.

An open case is actionable quarantine: its category's reconciler reassesses it until the
evidence resolves it. A case leaves quarantine only through a registered rule
(``football.resolution_disposition_rules``) whose required evidence is present:

- ``TERMINAL_REJECTED``: the record is proven invalid; nothing is deleted.
- ``TERMINAL_IRRECOVERABLE``: reassessment and every recovery path are exhausted. Only
  these subjects may enter a deletion manifest.
- ``DELETED``: an owner-confirmed, rehearsed manifest removed the subject after a backup.
- ``REOPENED``: new evidence returns the case to quarantine.

Every terminal row carries a reconstruction receipt naming the subject rows and their
provenance. The database enforces the transitions and the evidence keys; this module
reads the current chain under the same per-case lock and appends to it. Owner
actions refuse terminal cases (``require_not_terminal``). Missing-data and migration
cases (``resource:``, ``dataset:``, ``parity:``, ``stage:``) have their own review
dispositions and are not accepted here.
"""

from __future__ import annotations

import json
import re
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.domain import sha256_json


def not_terminal(cases: str) -> str:
    """SQL predicate: the case in alias ``cases`` has no current terminal disposition.

    A terminal case is listed in History and counted separately, never as open or under
    the last status it had before its disposition.
    """
    return (
        "NOT EXISTS (SELECT 1 FROM football.resolution_terminal_cases terminal "
        f"WHERE terminal.case_key={cases}.case_key)"
    )


_NOT_TERMINAL = re.compile(
    r"NOT EXISTS \(SELECT 1 FROM football\.resolution_terminal_cases terminal "
    r"WHERE terminal\.case_key=\w+\.case_key\)"
)


def dispositions_ready(connection: Connection[Any]) -> bool:
    row = connection.execute("SELECT to_regclass('football.resolution_terminal_cases')").fetchone()
    return bool(row and row[0])


def with_dispositions(connection: Connection[Any], sql: str) -> str:
    """``sql`` unchanged once dispositions exist; before their migration, no case is terminal."""
    return sql if dispositions_ready(connection) else _NOT_TERMINAL.sub("true", sql)


def _lock_case(connection: Connection[Any], case_key: str, *, session_lock: bool = False) -> None:
    statement = (
        "SELECT pg_advisory_lock(hashtextextended(%s,0))"
        if session_lock
        else "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))"
    )
    connection.execute(statement, ("resolution-case:" + case_key,))


def locked_case_disposition(
    connection: Connection[Any], case_key: str, *, session_lock: bool = False
) -> str | None:
    """Hold the case lock and read its current chain head, or return no terminal disposition."""
    if not dispositions_ready(connection):
        return None
    _lock_case(connection, case_key, session_lock=session_lock)
    # The historical view's transaction cutoff can miss a disposition we waited for.
    row = connection.execute(
        """SELECT d.disposition FROM football.resolution_case_dispositions d
           WHERE d.case_key=%s AND d.disposition <> 'REOPENED'
             AND NOT EXISTS (
                 SELECT 1 FROM football.resolution_case_dispositions n
                 WHERE n.supersedes=d.disposition_id
             )""",
        (case_key,),
    ).fetchone()
    return str(row[0]) if row else None


def require_not_terminal(connection: Connection[Any], case_key: str) -> None:
    """Refuse a terminal case under the same transaction lock as the disposition writer."""
    if disposition := locked_case_disposition(connection, case_key):
        raise ValueError(
            f"case {case_key} is {disposition}; reopen it with NEW_EVIDENCE_REOPEN_V1 before acting"
        )


def record_disposition(
    connection: Connection[Any],
    *,
    case_key: str,
    rule: str,
    actor: str,
    reason: str,
    evidence: dict[str, Any],
    reconstruction: dict[str, Any] | None = None,
) -> UUID:
    """Append the next disposition to the case's chain and return its ID.

    The rule determines the disposition. ``reconstruction`` is required for terminal
    dispositions and omitted for ``REOPENED``; ``DELETED`` reuses the irrecoverable
    receipt it removes.
    """
    # Lock before the first read so a REPEATABLE READ snapshot also starts after any
    # concurrent writer of this case has committed.
    _lock_case(connection, case_key)
    rule_row = connection.execute(
        "SELECT disposition FROM football.resolution_disposition_rules WHERE rule=%s", (rule,)
    ).fetchone()
    if rule_row is None:
        raise ValueError(f"unknown disposition rule {rule}")
    latest = connection.execute(
        """SELECT d.disposition_id,d.reconstruction FROM football.resolution_case_dispositions d
           WHERE d.case_key=%s AND NOT EXISTS (
               SELECT 1 FROM football.resolution_case_dispositions n
               WHERE n.supersedes=d.disposition_id)""",
        (case_key,),
    ).fetchone()
    if rule_row[0] == "DELETED" and reconstruction is None and latest is not None:
        reconstruction = latest[1]
    row = connection.execute(
        """INSERT INTO football.resolution_case_dispositions (
               case_key,disposition,rule,actor,reason,evidence,evidence_sha256,
               reconstruction,supersedes)
           VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,%s::jsonb,%s) RETURNING disposition_id""",
        (
            case_key,
            rule_row[0],
            rule,
            actor,
            reason,
            json.dumps(evidence),
            sha256_json(evidence),
            json.dumps(reconstruction) if reconstruction is not None else None,
            latest[0] if latest is not None else None,
        ),
    ).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def fixture_reconstruction(connection: Connection[Any], fixture_id: UUID) -> dict[str, Any]:
    """A receipt for a fixture (or a bare match row): its rows, observations and resolutions."""
    row = connection.execute(
        """SELECT jsonb_build_object(
               'subjects',jsonb_build_array(jsonb_build_object(
                   'kind',CASE WHEN f.fixture_id IS NULL THEN 'match'
                       ELSE 'product_fixture' END,'fixture_id',m.id,
                   'competition_id',coalesce(f.competition_id,m.competition_id),
                   'season_id',m.season_id,
                   'home_team_id',f.home_team_id,'away_team_id',f.away_team_id,
                   'kickoff_at',f.kickoff_at,'status',f.status,
                   'home_score',f.home_score,'away_score',f.away_score,
                   'identity_status',f.identity_status)),
               'observations',coalesce((
                   SELECT jsonb_agg(jsonb_build_object(
                       'observation_id',o.observation_id,'provider_code',o.provider_code,
                       'provider_match_id',o.provider_match_id,
                       'source_snapshot_id',o.source_snapshot_id,'observed_at',o.observed_at)
                       ORDER BY o.observed_at,o.observation_id)
                   FROM football.product_provider_fixture_observations o
                   WHERE o.canonical_fixture_id=m.id),'[]'),
               'resolutions',coalesce((
                   SELECT jsonb_agg(jsonb_build_object(
                       'resolution_status',r.resolution_status,
                       'resolution_version',r.resolution_version,'active',r.active,
                       'representative_fixture_id',r.representative_fixture_id,
                       'evidence_sha256',r.evidence_sha256)
                       ORDER BY r.created_at,r.resolution_version)
                   FROM football.fixture_identity_resolutions r
                   WHERE r.member_fixture_id=m.id),'[]'))
           FROM football.matches m LEFT JOIN football.product_fixtures f ON f.fixture_id=m.id
           WHERE m.id=%s""",
        (fixture_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"fixture {fixture_id} not found")
    return dict(row[0])


def terminal_counts(connection: Connection[Any]) -> dict[str, int]:
    """Current terminal cases per disposition, for the overview."""
    if not dispositions_ready(connection):
        return {}
    rows = connection.execute(
        "SELECT disposition,count(*) FROM football.resolution_terminal_cases GROUP BY disposition"
    ).fetchall()
    return {disposition: count for disposition, count in rows}


# History rows for every disposition, in the History view's column order.
DISPOSITION_HISTORY = """ UNION ALL SELECT case_key,disposition_id::text,'',
    split_part(case_key,':',1),disposition,disposition,rule||': '||reason,recorded_at,
    'resolution_case_dispositions'
    FROM football.resolution_case_dispositions WHERE recorded_at<=transaction_timestamp()
"""
