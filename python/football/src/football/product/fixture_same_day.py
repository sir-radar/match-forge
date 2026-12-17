"""Same-day duplicates: the same home and away teams on one UTC day are one match.

Owner rule (2026-12-06). Providers disagree on kickoff times: a date-only source stores
``23:59:59.999999``, another is an hour out through a time-zone slip, and a competition
copy (``Bundesliga`` beside ``Bundesliga 2025/26``) lists the match again. Same-event
reconciliation needs the exact kickoff, so these copies stayed served side by side.

Served fixtures (no active hiding resolution, quarantine or open result quarantine) with
the same home and the same away team on the same UTC day form one cluster. Teams compare
by canonical identity (``fixture_lineage.CANONICAL_TEAM``): a team listed under the
absorbed identity of a current team merge is its survivor, so a split team identity
cannot hide a duplicate. A cluster is resolved under ``ProductFixtureSameDayV1`` unless
something contradicts it:

* more than ``MAX_MEMBERS`` copies, or either team has another served fixture that day
  (a reversed or third pairing is a data error left for review);
* final scores disagree, or a recorded result conflict or open result quarantine exists;
* the chosen fixture cannot serve every copy's dependents: a final must already be on it
  with the same score, and forecasts or matched predictions on a verified copy need a
  verified fixture (the database backstop refuses the rest anyway);
* a copy was hidden by a duplicate decision (this rule, the owner's Mark as Duplicate or
  the cross-kickoff sweep) that was later reversed: a reversal is never undone
  automatically.

The representative is the copy most likely right: a final, then VERIFIED, then an exact
kickoff time over a date-only one, then one holding forecasts, then the oldest ID. The
decision writes ``DUPLICATE_RESOLVED`` rows for the other copies; source rows, mappings,
forecasts, predictions and settlements stay where they are and follow the resolution
through fixture lineage (20261206120003). The representative's kickoff is then settled
by the kickoff authority (``fixture_kickoff_authority``, #887): never the copy holding
the final or the latest kickoff by assumption. A kickoff the evidence places on another
day, or cannot settle, is tracked in ``fixture_kickoff_corrections`` without a
fabricated time. ``reverse`` restores the superseded rows and the prior kickoff.
"""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time
from functools import partial
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg import Connection
from psycopg.errors import CheckViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from football.product import fixture_kickoff_authority as kickoff_authority
from football.product import pair_failures
from football.product.domain import sha256_json
from football.product.fixture_lineage import canonical_pairing as _canonical
from football.product.fixture_lineage import canonical_survivor_rank
from football.storage.locks import FIXTURE_CROSSWALK_LOCK, IDENTITY_ADMISSION_LOCK, acquire_locks

RESOLUTION_VERSION = "ProductFixtureSameDayV1"
RESOLUTION_REASON = "Same home and away teams on the same day"
ACTOR = "system:same-day-reconciliation"
MAX_MEMBERS = 4
FINAL = frozenset({"FINISHED", "AWARDED"})
DATE_ONLY = time(23, 59, 59, 999999)

# OFFSET 0 keeps each check a per-row index probe: as an anti-join the planner hashes
# every active resolution and quarantine (about 3 s on production) for a few hundred rows.
SERVED = """NOT EXISTS (
        SELECT 1 FROM football.fixture_identity_resolutions r
        WHERE r.member_fixture_id={f}.fixture_id AND r.active
          AND r.resolution_status<>'UNIQUE'
          AND NOT (r.resolution_status='DUPLICATE_RESOLVED'
                   AND r.representative_fixture_id={f}.fixture_id)
        OFFSET 0)
    AND NOT EXISTS (
        SELECT 1 FROM football.product_result_quarantines q
        WHERE q.fixture_id={f}.fixture_id AND q.released_at IS NULL
        OFFSET 0)"""

# An inactive duplicate decision was reversed, not only superseded by a newer one (a chain
# re-pointed at its final survivor). A recorded reversal names the decision's request;
# without one, a later active duplicate decision of the copy shows it was superseded, as
# does one that hides the old survivor behind the copy. A reversal that restores an
# earlier decision keeps that decision's creation time.
WITHDRAWN = """(NOT EXISTS (
                   SELECT 1 FROM football.fixture_identity_resolutions later
                   WHERE later.active AND later.resolution_status='DUPLICATE_RESOLVED'
                     AND later.representative_fixture_id<>later.member_fixture_id
                     AND ((later.member_fixture_id={d}.member_fixture_id
                           AND later.created_at>{d}.created_at)
                          OR (later.member_fixture_id={d}.representative_fixture_id
                              AND later.representative_fixture_id={d}.member_fixture_id)))
               OR EXISTS (
                   SELECT 1 FROM football.resolution_review_events undone
                   WHERE undone.action='CORRECT'
                     AND undone.detail->>'reverses_request_id'
                         =split_part({d}.resolution_version,':',2)))"""

# The fixture was hidden by a governed duplicate decision that was later reversed.
REVERSED = (
    """EXISTS (
        SELECT 1 FROM football.fixture_identity_resolutions reversed
        WHERE reversed.member_fixture_id={f} AND NOT reversed.active
          AND reversed.resolution_status='DUPLICATE_RESOLVED'
          AND reversed.representative_fixture_id<>reversed.member_fixture_id
          AND (reversed.resolution_version='ProductFixtureSameDayV1'
               OR reversed.resolution_version LIKE 'OwnerFixtureDuplicateV1:%%'
               OR reversed.resolution_version LIKE 'FixtureCrossKickoffV1:%%')
          AND """
    + WITHDRAWN.format(d="reversed")
    + ")"
)

# Served copies of one pairing on one UTC day with more than one kickoff. Grouping every
# fixture first is cheap (~1.5 s for 320k fixtures); served checks run only inside the
# candidate groups. The scope optionally names a kickoff window or fixtures.
_CLUSTERS = """
WITH groups AS MATERIALIZED (
    SELECT {fh} AS home,{fa} AS away,(f.kickoff_at AT TIME ZONE 'UTC')::date AS day,
           array_agg(f.fixture_id) AS ids
    FROM football.product_fixtures f
    WHERE (%(start)s::timestamptz IS NULL OR f.kickoff_at>=%(start)s)
      AND (%(end)s::timestamptz IS NULL OR f.kickoff_at<%(end)s)
    GROUP BY 1,2,3
    HAVING count(DISTINCT f.kickoff_at)>1
       AND (%(fixtures)s::uuid[] IS NULL OR bool_or(f.fixture_id=ANY(%(fixtures)s::uuid[])))
       AND (%(competition_root)s::uuid IS NULL
            OR bool_or(football.product_competition_root(f.competition_id)=%(competition_root)s))
)
SELECT array_agg(f.fixture_id ORDER BY f.fixture_id) AS members
FROM groups g
CROSS JOIN LATERAL unnest(g.ids) AS member(fixture_id)
JOIN football.product_fixtures f ON f.fixture_id=member.fixture_id
WHERE {served}
GROUP BY g.home,g.away,g.day
HAVING count(DISTINCT f.kickoff_at)>1
ORDER BY g.day,g.home
""".format(fh=_canonical("f")[0], fa=_canonical("f")[1], served=SERVED.format(f="f"))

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
       {reversed} AS reversed,
       (SELECT count(*) FROM football.product_fixtures o
        WHERE o.fixture_id<>f.fixture_id
          AND o.kickoff_at>=(((f.kickoff_at AT TIME ZONE 'UTC')::date)::timestamp
                             AT TIME ZONE 'UTC')
          AND o.kickoff_at<(((f.kickoff_at AT TIME ZONE 'UTC')::date+1)::timestamp
                            AT TIME ZONE 'UTC')
          AND (o.home_team_id=ANY(team.aliases) OR o.away_team_id=ANY(team.aliases))
          AND ({oh} IN (team.home,team.away) OR {oa} IN (team.home,team.away))
          AND ({oh},{oa})<>(team.home,team.away)
          AND {served}) AS elsewhere
FROM football.product_fixtures f
CROSS JOIN LATERAL (SELECT {fh} AS home,{fa} AS away) canonical
-- Every identity listed for either canonical team (a superset; the canonical pairing
-- decides), so the day's fixtures are found through the team indexes.
CROSS JOIN LATERAL (
    SELECT canonical.home,canonical.away,
           ARRAY[canonical.home,canonical.away]
           || ARRAY(SELECT d.absorbed_team_id FROM football.product_team_merge_decisions d
                    WHERE d.survivor_team_id IN (canonical.home,canonical.away)) AS aliases
) team
WHERE f.fixture_id=ANY(%s::uuid[]) AND {served_f}
ORDER BY f.fixture_id
""".format(
    served=SERVED.format(f="o"),
    served_f=SERVED.format(f="f"),
    reversed=REVERSED.format(f="f.fixture_id"),
    oh=_canonical("o")[0],
    oa=_canonical("o")[1],
    fh=_canonical("f")[0],
    fa=_canonical("f")[1],
)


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
    reversed: bool = False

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
        key=lambda c: canonical_survivor_rank(
            final=c.final,
            verified=c.verified,
            exact_kickoff=c.exact,
            provider_count=int(c.forecasts),
            fixture_id=c.fixture_id,
        ),
    )


def _refusal(copies: Sequence[Copy], chosen: Copy) -> str | None:
    if len(copies) > MAX_MEMBERS:
        return "TOO_MANY_COPIES"
    if any(c.elsewhere for c in copies):
        return "TEAM_PLAYS_ANOTHER_FIXTURE_THAT_DAY"
    if any(c.result_conflict for c in copies):
        return "RESULT_CONFLICT_RECORDED"
    if any(c.reversed for c in copies):
        return "PREVIOUSLY_REVERSED_DECISION"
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
            reversed=row["reversed"],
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
    competition_root: UUID | None = None,
) -> list[Decision]:
    clusters = connection.execute(
        _CLUSTERS,
        {
            "fixtures": list(fixture_ids) if fixture_ids else None,
            "start": start,
            "end": end,
            "competition_root": competition_root,
        },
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
    competition_root: UUID | None = None,
    apply: bool = True,
    failures: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Resolve eligible same-day clusters; returns one record per cluster.

    The scan runs without locks; each eligible cluster is re-assessed and written in its
    own transaction (a savepoint of a caller's) under the identity locks, with the
    dependents backstop checked at once, so a refusal is recorded for that cluster and
    the others still resolve. With ``failures``, any other containable failure of one
    cluster (a lock timeout, a provider permission refusal) is classified there instead
    of raised (``pair_failures``) and the cluster gets no record.
    """
    with connection.transaction():
        decisions = assess(
            connection,
            fixture_ids=fixture_ids,
            start=start,
            end=end,
            competition_root=competition_root,
        )
    records = []
    eligible = [d for d in decisions if d.representative is not None]
    for decision in decisions:
        if decision.representative is None:
            records.append(_record(decision, 0))
    if not apply:
        return records + [_record(d, 0) for d in eligible]
    # One cluster per locked transaction: a batch of 100 held the identity locks for
    # about 50 seconds and stalled ingestion and convergence behind it (#931).
    for item in eligible:
        if failures is None:
            records.append(_resolve_cluster(connection, item))
            continue
        done, record = pair_failures.contain(
            connection, failures, "same_day", item.members,
            partial(_resolve_cluster, connection, item),
        )  # fmt: skip
        if done and record is not None:
            records.append(record)
    return records


def _resolve_cluster(connection: Connection[Any], item: Decision) -> dict[str, Any]:
    with connection.transaction():
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        current = assess_cluster(connection, item.members)
        if current is None or current.representative is None:
            return _record(current or item, 0)
        return _apply(connection, current)


def _settle_kickoff(connection: Connection[Any], decision: Decision) -> dict[str, Any] | None:
    """Correct the representative's kickoff from the evidence, within the cluster's day."""
    assert decision.representative is not None
    members = kickoff_authority.members(connection, decision.members)
    survivor = next(m for m in members if m.fixture_id == decision.representative)
    ruling = kickoff_authority.decide(connection, members, survivor)
    recommended = ruling["recommended_kickoff_at"]
    if recommended is not None and (
        datetime.fromisoformat(recommended).astimezone(UTC).date().isoformat()
        != decision.evidence["day"]
    ):
        ruling = kickoff_authority.unresolved(ruling, "EVIDENCE_NAMES_ANOTHER_DAY")
    return kickoff_authority.apply(
        connection, ruling, decision.representative, str(uuid4()), RESOLUTION_VERSION, ACTOR
    )


def _apply(connection: Connection[Any], decision: Decision) -> dict[str, Any]:
    kickoff = None
    try:
        with connection.transaction():
            connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents IMMEDIATE")
            written = _write(connection, decision)
            if written:
                kickoff = _settle_kickoff(connection, decision)
            connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents DEFERRED")
    except (CheckViolation, ValueError) as error:
        connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents DEFERRED")
        record = _record(decision, 0)
        record["refusal"] = (
            f"BACKSTOP_REFUSED:{error.diag.message_primary}"
            if isinstance(error, CheckViolation)
            else f"KICKOFF_CHANGED:{error}"
        )
        return record
    return {**_record(decision, written), "kickoff_correction": kickoff}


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
    """Deactivate this rule's rows for the named members and restore their UNIQUE rows.

    A representative left with no member of this rule gets its prior kickoff back.
    """
    if not 1 <= len(fixture_ids) <= 500:
        raise ValueError("reversal names 1 to 500 member fixtures")
    with connection.transaction():
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        rows = connection.execute(
            """UPDATE football.fixture_identity_resolutions SET active=false
               WHERE active AND resolution_version=%s AND member_fixture_id=ANY(%s::uuid[])
               RETURNING member_fixture_id,representative_fixture_id""",
            (RESOLUTION_VERSION, list(fixture_ids)),
        ).fetchall()
        members = [row[0] for row in rows]
        for (request,) in connection.execute(
            """SELECT k.request_id FROM football.fixture_kickoff_corrections k
               WHERE k.fixture_id=ANY(%s::uuid[]) AND k.resolution_version=%s
                 AND k.reversed_at IS NULL
                 AND NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions r
                                 WHERE r.representative_fixture_id=k.fixture_id AND r.active
                                   AND r.resolution_version=%s)""",
            ([row[1] for row in rows], RESOLUTION_VERSION, RESOLUTION_VERSION),
        ).fetchall():
            kickoff_authority.reverse(connection, str(request), str(uuid4()))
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
