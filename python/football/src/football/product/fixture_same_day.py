"""Same-day duplicates: the same home and away teams on one UTC day are one match.

Owner rule (2026-12-06). Providers disagree on kickoff times: a date-only source stores
``23:59:59.999999``, another is an hour out through a time-zone slip, and a competition
copy (``Bundesliga`` beside ``Bundesliga 2025/26``) lists the match again. Same-event
reconciliation needs the exact kickoff, so these copies stayed served side by side.

Served fixtures (no active hiding resolution, quarantine or open result quarantine) with
the same home and the same away team ID on the same UTC day form one cluster. A cluster
is resolved under ``ProductFixtureSameDayV1`` unless something contradicts it:

* more than ``MAX_MEMBERS`` copies, or either team has another served fixture that day
  (a reversed or third pairing is a data error left for review);
* final scores disagree, or a recorded result conflict or open result quarantine exists;
* the chosen fixture cannot serve every copy's dependents: a final must already be on it
  with the same score, and forecasts or matched predictions on a verified copy need a
  verified fixture (the database backstop refuses the rest anyway).

The representative is the copy most likely right: a final, then VERIFIED, then an exact
kickoff time over a date-only one, then one holding forecasts, then the oldest ID. The
decision writes ``DUPLICATE_RESOLVED`` rows for the other copies; source rows, mappings,
forecasts, predictions and settlements stay where they are and follow the resolution
through fixture lineage (20261206120003). ``reverse`` restores the superseded rows.
"""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time
from itertools import batched
from typing import Any
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.errors import CheckViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from football.product.domain import sha256_json
from football.storage.locks import FIXTURE_CROSSWALK_LOCK, IDENTITY_ADMISSION_LOCK, acquire_locks

RESOLUTION_VERSION = "ProductFixtureSameDayV1"
RESOLUTION_REASON = "Same home and away teams on the same day"
MAX_MEMBERS = 4
BATCH = 100
FINAL = frozenset({"FINISHED", "AWARDED"})
DATE_ONLY = time(23, 59, 59, 999999)

_SERVED = """NOT EXISTS (
        SELECT 1 FROM football.fixture_identity_resolutions r
        WHERE r.member_fixture_id={f}.fixture_id AND r.active
          AND r.resolution_status<>'UNIQUE'
          AND NOT (r.resolution_status='DUPLICATE_RESOLVED'
                   AND r.representative_fixture_id={f}.fixture_id))
    AND NOT EXISTS (
        SELECT 1 FROM football.product_result_quarantines q
        WHERE q.fixture_id={f}.fixture_id AND q.released_at IS NULL)"""

# Served copies of one pairing on one UTC day with more than one kickoff. Grouping every
# fixture first is cheap (~0.5 s for 320k fixtures); served checks run only inside the
# candidate groups. The scope optionally names a kickoff window or fixtures.
_CLUSTERS = f"""
WITH groups AS MATERIALIZED (
    SELECT f.home_team_id,f.away_team_id,(f.kickoff_at AT TIME ZONE 'UTC')::date AS day
    FROM football.product_fixtures f
    WHERE (%(start)s::timestamptz IS NULL OR f.kickoff_at>=%(start)s)
      AND (%(end)s::timestamptz IS NULL OR f.kickoff_at<%(end)s)
    GROUP BY 1,2,3
    HAVING count(DISTINCT f.kickoff_at)>1
       AND (%(fixtures)s::uuid[] IS NULL OR bool_or(f.fixture_id=ANY(%(fixtures)s::uuid[])))
)
SELECT array_agg(f.fixture_id ORDER BY f.fixture_id) AS members
FROM groups g
JOIN football.product_fixtures f
  ON f.home_team_id=g.home_team_id AND f.away_team_id=g.away_team_id
 AND f.kickoff_at>=(g.day::timestamp AT TIME ZONE 'UTC')
 AND f.kickoff_at<((g.day+1)::timestamp AT TIME ZONE 'UTC')
WHERE {_SERVED.format(f="f")}
GROUP BY g.home_team_id,g.away_team_id,g.day
HAVING count(DISTINCT f.kickoff_at)>1
ORDER BY g.day,g.home_team_id
"""

_MEMBERS = """
SELECT f.fixture_id,f.competition_id,f.home_team_id,f.away_team_id,f.kickoff_at,f.status,
       f.home_score,f.away_score,f.identity_status,
       EXISTS (SELECT 1 FROM football.product_forecasts p
               WHERE p.fixture_id=f.fixture_id) AS forecasts,
       EXISTS (SELECT 1 FROM football.external_predictions p
               WHERE p.fixture_id=f.fixture_id AND p.match_status='MATCHED'
               UNION ALL
               SELECT 1 FROM football.external_prediction_bindings b
               WHERE b.fixture_id=f.fixture_id AND b.match_status='MATCHED') AS predictions,
       EXISTS (SELECT 1 FROM football.product_source_result_conflicts c
               WHERE c.canonical_match_id=f.fixture_id) AS result_conflict,
       (SELECT count(*) FROM football.product_fixtures o
        WHERE o.fixture_id<>f.fixture_id
          AND o.kickoff_at>=(((f.kickoff_at AT TIME ZONE 'UTC')::date)::timestamp
                             AT TIME ZONE 'UTC')
          AND o.kickoff_at<(((f.kickoff_at AT TIME ZONE 'UTC')::date+1)::timestamp
                            AT TIME ZONE 'UTC')
          AND (o.home_team_id IN (f.home_team_id,f.away_team_id)
               OR o.away_team_id IN (f.home_team_id,f.away_team_id))
          AND (o.home_team_id,o.away_team_id)<>(f.home_team_id,f.away_team_id)
          AND {served}) AS elsewhere
FROM football.product_fixtures f
WHERE f.fixture_id=ANY(%s::uuid[]) AND {served_f}
ORDER BY f.fixture_id
""".format(served=_SERVED.format(f="o"), served_f=_SERVED.format(f="f"))


@dataclass(frozen=True)
class Copy:
    fixture_id: UUID
    competition_id: UUID
    kickoff: datetime
    status: str
    score: tuple[int | None, int | None]
    verified: bool
    forecasts: bool
    predictions: bool
    result_conflict: bool
    elsewhere: int

    @property
    def final(self) -> bool:
        return self.status in FINAL and None not in self.score

    @property
    def exact(self) -> bool:
        return self.kickoff.astimezone(UTC).timetz().replace(tzinfo=None) != DATE_ONLY


@dataclass(frozen=True)
class Decision:
    members: tuple[UUID, ...]
    representative: UUID | None
    refusal: str | None
    evidence: dict[str, Any]


def representative(copies: Sequence[Copy]) -> Copy:
    return min(
        copies,
        key=lambda c: (not c.final, not c.verified, not c.exact, not c.forecasts, c.fixture_id),
    )


def _refusal(copies: Sequence[Copy], chosen: Copy) -> str | None:
    if len(copies) > MAX_MEMBERS:
        return "TOO_MANY_COPIES"
    if any(c.elsewhere for c in copies):
        return "TEAM_PLAYS_ANOTHER_FIXTURE_THAT_DAY"
    if any(c.result_conflict for c in copies):
        return "RESULT_CONFLICT_RECORDED"
    if len({c.score for c in copies if c.final}) > 1:
        return "FINAL_SCORES_DISAGREE"
    for copy in copies:
        if copy is chosen:
            continue
        if copy.final and not chosen.final:
            return "FINAL_NOT_ON_REPRESENTATIVE"
        if (copy.predictions or (copy.forecasts and copy.verified)) and not chosen.verified:
            return "VERIFIED_DEPENDENTS_ON_UNVERIFIED_REPRESENTATIVE"
    return None


def _copies(connection: Connection[Any], members: Sequence[UUID]) -> list[Copy]:
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(_MEMBERS, (list(members),)).fetchall()
    return [
        Copy(
            fixture_id=row["fixture_id"],
            competition_id=row["competition_id"],
            kickoff=row["kickoff_at"],
            status=row["status"],
            score=(row["home_score"], row["away_score"]),
            verified=row["identity_status"] == "VERIFIED",
            forecasts=row["forecasts"],
            predictions=row["predictions"],
            result_conflict=row["result_conflict"],
            elsewhere=row["elsewhere"],
        )
        for row in rows
    ]


def assess_cluster(connection: Connection[Any], members: Sequence[UUID]) -> Decision | None:
    copies = _copies(connection, members)
    if len({c.kickoff for c in copies}) < 2:
        return None
    chosen = representative(copies)
    refusal = _refusal(copies, chosen)
    evidence = {
        "rule": RESOLUTION_VERSION,
        "day": chosen.kickoff.astimezone(UTC).date().isoformat(),
        "representative_id": str(chosen.fixture_id),
        "competition_id": str(chosen.competition_id),
        "copies": [
            {
                "fixture_id": str(c.fixture_id),
                "competition_id": str(c.competition_id),
                "kickoff_at": c.kickoff.isoformat(),
                "exact_kickoff": c.exact,
                "status": c.status,
                "score": list(c.score),
                "verified": c.verified,
            }
            for c in copies
        ],
    }
    return Decision(
        members=tuple(c.fixture_id for c in copies),
        representative=None if refusal else chosen.fixture_id,
        refusal=refusal,
        evidence=evidence,
    )


def assess(
    connection: Connection[Any],
    *,
    fixture_ids: Sequence[UUID] | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[Decision]:
    clusters = connection.execute(
        _CLUSTERS,
        {"fixtures": list(fixture_ids) if fixture_ids else None, "start": start, "end": end},
    ).fetchall()
    return [d for (members,) in clusters if (d := assess_cluster(connection, members))]


def _write(connection: Connection[Any], decision: Decision) -> int:
    assert decision.representative is not None
    written = 0
    now = datetime.now(UTC)
    for member in decision.members:
        if member == decision.representative:
            continue
        evidence = {**decision.evidence, "member_id": str(member)}
        connection.execute(
            """UPDATE football.fixture_identity_resolutions SET active=false
               WHERE member_fixture_id=%s AND active AND resolution_status='UNIQUE'""",
            (member,),
        )
        written += connection.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                   canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                   resolution_status,selected_competition_id,resolution_reason,evidence_json,
                   evidence_sha256,resolution_version,active,created_at)
               SELECT %(rep)s,%(member)s,%(rep)s,'DUPLICATE_RESOLVED',%(competition)s,
                      %(reason)s,%(evidence)s,%(sha)s,%(version)s,true,%(now)s
               WHERE NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions
                                 WHERE member_fixture_id=%(member)s AND active)
               ON CONFLICT DO NOTHING""",
            {
                "rep": decision.representative,
                "member": member,
                "competition": UUID(decision.evidence["competition_id"]),
                "reason": RESOLUTION_REASON,
                "evidence": Jsonb(evidence),
                "sha": sha256_json(evidence),
                "version": RESOLUTION_VERSION,
                "now": now,
            },
        ).rowcount
    return written


def resolve_same_day(
    connection: Connection[Any],
    *,
    fixture_ids: Sequence[UUID] | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    apply: bool = True,
) -> list[dict[str, Any]]:
    """Resolve eligible same-day clusters; returns one record per cluster.

    The scan runs without locks; each eligible cluster is re-assessed and written in a
    savepoint under the identity locks with the dependents backstop checked at once, so
    a refusal is recorded for that cluster and the others still resolve.
    """
    with connection.transaction():
        decisions = assess(connection, fixture_ids=fixture_ids, start=start, end=end)
    records = []
    eligible = [d for d in decisions if d.representative is not None]
    for decision in decisions:
        if decision.representative is None:
            records.append(_record(decision, 0))
    if not apply:
        return records + [_record(d, 0) for d in eligible]
    for batch in batched(eligible, BATCH, strict=False):
        with connection.transaction():
            acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
            for item in batch:
                current = assess_cluster(connection, item.members)
                if current is None or current.representative is None:
                    records.append(_record(current or item, 0))
                    continue
                records.append(_apply(connection, current))
    return records


def _apply(connection: Connection[Any], decision: Decision) -> dict[str, Any]:
    try:
        with connection.transaction():
            connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents IMMEDIATE")
            written = _write(connection, decision)
            connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents DEFERRED")
    except CheckViolation as error:
        connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents DEFERRED")
        record = _record(decision, 0)
        record["refusal"] = f"BACKSTOP_REFUSED:{error.diag.message_primary}"
        return record
    return _record(decision, written)


def _record(decision: Decision, written: int) -> dict[str, Any]:
    return {
        "members": [str(m) for m in decision.members],
        "representative_id": decision.evidence["representative_id"],
        "refusal": decision.refusal,
        "written": written,
        "day": decision.evidence["day"],
    }


def settle_same_day(connection: Connection[Any]) -> int:
    """Every operational sync resolves all eligible clusters, so the backlog drains."""
    return sum(r["written"] for r in resolve_same_day(connection))


def reverse(connection: Connection[Any], fixture_ids: Sequence[UUID]) -> int:
    """Deactivate this rule's rows for the named members and restore their UNIQUE rows."""
    if not 1 <= len(fixture_ids) <= 500:
        raise ValueError("reversal names 1 to 500 member fixtures")
    with connection.transaction():
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        members = [
            row[0]
            for row in connection.execute(
                """UPDATE football.fixture_identity_resolutions SET active=false
                   WHERE active AND resolution_version=%s AND member_fixture_id=ANY(%s::uuid[])
                   RETURNING member_fixture_id""",
                (RESOLUTION_VERSION, list(fixture_ids)),
            )
        ]
        connection.execute(
            """UPDATE football.fixture_identity_resolutions r SET active=true
               FROM (SELECT DISTINCT ON (member_fixture_id) member_fixture_id,
                            canonical_real_fixture_id,resolution_version
                     FROM football.fixture_identity_resolutions
                     WHERE member_fixture_id=ANY(%s::uuid[]) AND NOT active
                       AND resolution_status='UNIQUE'
                     ORDER BY member_fixture_id,created_at DESC) latest
               WHERE (r.member_fixture_id,r.canonical_real_fixture_id,r.resolution_version)=
                     (latest.member_fixture_id,latest.canonical_real_fixture_id,
                      latest.resolution_version)
                 AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions a
                                 WHERE a.member_fixture_id=r.member_fixture_id AND a.active)""",
            (members,),
        )
        return len(members)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write the resolutions")
    args = parser.parse_args(argv)
    with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
        records = resolve_same_day(connection, apply=args.apply)
    refusals: dict[str, int] = {}
    for record in records:
        if record["refusal"]:
            key = record["refusal"].split(":")[0]
            refusals[key] = refusals.get(key, 0) + 1
    print(
        json.dumps(
            {
                "clusters": len(records),
                "eligible": sum(1 for r in records if not r["refusal"]),
                "written": sum(r["written"] for r in records),
                "refusals": refusals,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
