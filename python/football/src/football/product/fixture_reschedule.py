"""Reschedule twins: a postponed or stale fixture whose match was played on another date.

A provider can list a replayed or moved match as a new fixture and keep the original
as ``POSTPONED`` (PitchAPI issues a new native ID for a replay), or a free-plan
provider can stop updating a fixture once its date leaves the request window while
another provider records the result at the revised kickoff. MatchForge then serves an
unfinished copy beside the final one.

The unfinished copy resolves into the final under ``ProductFixtureRescheduleV1`` only
when nothing allows a second meeting:

* both fixtures are served, in one competition and season, with the same home and the
  same away team (merge roots), and neither has an open result quarantine;
* the copy is ``POSTPONED`` and the final follows it within ``POSTPONED_WINDOW`` or
  precedes its nominal date within ``SCHEDULED_WINDOW``, or the copy is ``SCHEDULED``,
  at least ``SETTLE`` past kickoff, and the final lies within ``SCHEDULED_WINDOW`` of it
  on either side (never the same kickoff: that is
  same-event reconciliation);
* no other served fixture of that orientation lies within ``SPAN`` of the copy;
* outside a ``LEAGUE``, or in a league that played one orientation twice in a season,
  positive proof is required: a provider native of the copy now sits at the final's
  kickoff, or both fixtures name the same structured round (a repeated-meeting format
  is never inferred from dates alone);
* no round evidence conflicts;
* no provider observed the copy live or finished, and a provider that binds both
  fixtures under different native IDs has declared the copy's native postponed,
  cancelled or abandoned.

The decision writes one ``DUPLICATE_RESOLVED`` row for the copy; source rows, provider
mappings, forecasts and history stay as they are, and ``reverse`` restores them.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import batched
from typing import Any
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from football.product import pair_failures
from football.product.competition_structure import normalize_round
from football.product.domain import sha256_json
from football.product.fixture_same_event import FINAL_STATUSES, round_number
from football.storage.locks import FIXTURE_CROSSWALK_LOCK, IDENTITY_ADMISSION_LOCK, acquire_locks

RESOLUTION_VERSION = "ProductFixtureRescheduleV1"
RESOLUTION_REASON = "Unfinished fixture played on another date in the same league"
FORECASTS_ON_COPY = "FORECASTS_ON_COPY_FINAL_UNVERIFIED"
SETTLE = timedelta(hours=24)
LOOKBACK = timedelta(days=400)
SPAN = timedelta(days=150)
POSTPONED_WINDOW = timedelta(days=30)
SCHEDULED_WINDOW = timedelta(days=7)
NATIVE_MOVE = timedelta(minutes=15)
PLAYED = frozenset({"LIVE", "HALF_TIME", "FINISHED", "AWARDED", "SUSPENDED", "INTERRUPTED"})
NOT_PLAYED = frozenset({"POSTPONED", "CANCELLED", "ABANDONED"})
BATCH = 200
SCAN_LIMIT = 5000

# Served: no active decision sends the fixture elsewhere or quarantines it, and no
# result quarantine is open.
_SERVED = """NOT EXISTS (
        SELECT 1 FROM football.fixture_identity_resolutions r
        WHERE r.member_fixture_id={f}.fixture_id AND r.active
          AND r.resolution_status<>'UNIQUE'
          AND NOT (r.resolution_status='DUPLICATE_RESOLVED'
                   AND r.representative_fixture_id={f}.fixture_id))
    AND NOT EXISTS (
        SELECT 1 FROM football.product_result_quarantines q
        WHERE q.fixture_id={f}.fixture_id AND q.released_at IS NULL)"""

_CANDIDATES = f"""
WITH stale AS MATERIALIZED (
    SELECT f.fixture_id,f.competition_id,f.kickoff_at,f.status,f.round_name,
           f.home_team_id,f.away_team_id,m.season_id,c.competition_type
    FROM football.product_fixtures f
    JOIN football.matches m ON m.id=f.fixture_id
    JOIN football.product_competitions c ON c.competition_id=f.competition_id
    WHERE f.status IN ('SCHEDULED','POSTPONED') AND f.home_score IS NULL
      AND f.kickoff_at BETWEEN statement_timestamp()-%(lookback)s
                           AND statement_timestamp()-%(settle)s
      AND (%(fixtures)s::uuid[] IS NULL OR f.fixture_id=ANY(%(fixtures)s::uuid[]))
      AND {_SERVED.format(f="f")}
    ORDER BY f.kickoff_at,f.fixture_id
    LIMIT %(limit)s
), nearby AS MATERIALIZED (
    SELECT s.fixture_id AS stale_id,f.fixture_id,f.kickoff_at,f.status,f.round_name,
           f.home_score,f.away_score,f.home_team_id,f.away_team_id,m.season_id
    FROM stale s
    JOIN football.product_fixtures f
      ON f.competition_id=s.competition_id AND f.fixture_id<>s.fixture_id
     AND f.kickoff_at BETWEEN s.kickoff_at-%(span)s AND s.kickoff_at+%(span)s
    JOIN football.matches m ON m.id=f.fixture_id
    WHERE {_SERVED.format(f="f")}
), roots AS MATERIALIZED (
    SELECT t.team_id,football.product_team_merge_at(t.team_id,statement_timestamp()) AS root
    FROM (SELECT home_team_id AS team_id FROM stale UNION SELECT away_team_id FROM stale
          UNION SELECT home_team_id FROM nearby UNION SELECT away_team_id FROM nearby) t
)
SELECT s.fixture_id,s.competition_id,s.competition_type,s.kickoff_at,s.status,s.round_name,
       coalesce(json_agg(json_build_object(
           'fixture_id',n.fixture_id,'kickoff_at',n.kickoff_at,'status',n.status,
           'round_name',n.round_name,'home_score',n.home_score,'away_score',n.away_score,
           'same_season',
           football.product_season_root(n.season_id)
           =football.product_season_root(s.season_id)) ORDER BY n.kickoff_at,n.fixture_id)
         FILTER (WHERE n.fixture_id IS NOT NULL),'[]') AS same_orientation
FROM stale s
JOIN roots sh ON sh.team_id=s.home_team_id
JOIN roots sa ON sa.team_id=s.away_team_id
LEFT JOIN (nearby n JOIN roots nh ON nh.team_id=n.home_team_id
                    JOIN roots na ON na.team_id=n.away_team_id)
  ON n.stale_id=s.fixture_id AND nh.root=sh.root AND na.root=sa.root
GROUP BY s.fixture_id,s.competition_id,s.competition_type,s.kickoff_at,s.status,s.round_name
ORDER BY s.kickoff_at,s.fixture_id
"""

# Competitions where one orientation was played twice in one season, more than
# SCHEDULED_WINDOW apart: a format that repeats meetings (or a duplicate on another
# date); either way no reschedule is inferred there.
_REPEATING = f"""
SELECT DISTINCT a.competition_id
FROM football.product_fixtures a
JOIN football.matches ma ON ma.id=a.fixture_id
JOIN football.product_fixtures b
  ON b.competition_id=a.competition_id AND b.fixture_id>a.fixture_id
 AND b.home_team_id=a.home_team_id AND b.away_team_id=a.away_team_id
 AND abs(extract(epoch FROM b.kickoff_at-a.kickoff_at))>%(scheduled)s
 AND b.status IN ('FINISHED','AWARDED')
JOIN football.matches mb ON mb.id=b.fixture_id
 AND football.product_season_root(mb.season_id)=football.product_season_root(ma.season_id)
WHERE a.competition_id=ANY(%(competitions)s::uuid[])
  AND a.status IN ('FINISHED','AWARDED')
  AND a.kickoff_at>statement_timestamp()-%(lookback)s-%(span)s
  AND {_SERVED.format(f="a")} AND {_SERVED.format(f="b")}
"""

_NATIVES = """
SELECT m.match_id,p.code,m.provider_match_id,
       o.canonical_status,o.kickoff_at,o.home_score,o.away_score
FROM football.match_provider_mappings m
JOIN football.providers p ON p.id=m.provider_id
LEFT JOIN LATERAL (
    SELECT o.canonical_status,o.kickoff_at,o.home_score,o.away_score
    FROM football.product_provider_fixture_observations o
    WHERE o.provider_code=p.code AND o.provider_match_id=m.provider_match_id
    ORDER BY o.observed_at DESC,o.observation_id DESC LIMIT 1) o ON true
WHERE m.match_id=ANY(%s::uuid[]) AND m.valid_to IS NULL
"""

# Copies holding published forecasts whose final twin is not VERIFIED. Forecasts follow
# a resolution to its served fixture (product_forecast_lineage), but are evaluated and
# settled only on a verified one; such a copy is kept and the twin's result consolidated
# onto it instead.
_FORECAST_HOLDERS = """
SELECT DISTINCT f.fixture_id FROM football.product_forecasts f
WHERE f.fixture_id=ANY(%(ids)s::uuid[])
"""
_VERIFIED = """
SELECT fixture_id FROM football.product_fixtures
WHERE fixture_id=ANY(%s::uuid[]) AND identity_status='VERIFIED'
"""

_PLAYED_OBSERVATIONS = """
SELECT DISTINCT canonical_fixture_id FROM football.product_provider_fixture_observations
WHERE canonical_fixture_id=ANY(%s::uuid[]) AND canonical_status=ANY(%s)
"""


@dataclass(frozen=True)
class Native:
    """One active provider binding and that provider's newest observation of it."""

    provider: str
    native: str
    status: str | None
    kickoff: datetime | None
    score: tuple[int | None, int | None]


@dataclass(frozen=True)
class Decision:
    member: UUID
    representative: UUID | None
    refusal: str | None
    evidence: dict[str, Any]


def _when(value: Any) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(value)


def _twin(stale: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """The one final that can be this copy's replay, or why there is none."""
    kickoff = stale["kickoff_at"]
    others = [
        {**item, "kickoff_at": _when(item["kickoff_at"])} for item in stale["same_orientation"]
    ]
    finals = [item for item in others if item["status"] in FINAL_STATUSES]
    if not finals:
        return None, "NO_FINAL_TWIN"
    final = finals[0]
    if len(others) != 1:
        return None, "OTHER_SAME_ORIENTATION_FIXTURES"
    # A provider can mark a round's undated placeholder POSTPONED while the match is
    # played a few days before that nominal date (PitchAPI in Argentina).
    if stale["status"] == "POSTPONED" and kickoff - final["kickoff_at"] > SCHEDULED_WINDOW:
        return None, "FINAL_BEFORE_POSTPONEMENT"
    if not final["same_season"]:
        return None, "OTHER_SEASON"
    gap = final["kickoff_at"] - kickoff
    if gap == timedelta(0):
        return None, "SAME_KICKOFF"
    if stale["status"] == "POSTPONED" and gap > timedelta(0):
        if gap > POSTPONED_WINDOW:
            return None, "OUTSIDE_POSTPONED_WINDOW"
    elif abs(gap) > SCHEDULED_WINDOW:
        return None, "OUTSIDE_SCHEDULED_WINDOW"
    if _round_relation(stale["round_name"], final["round_name"]) == "CONFLICT":
        return None, "ROUND_CONFLICT"
    return final, None


_ROUND_FIELDS = ("stage", "knockout_stage", "round_number", "group", "zone", "leg", "replay")


def _round_relation(left: str | None, right: str | None) -> str:
    """CONFLICT when any round evidence differs, EQUAL when both name one round."""
    numbers = {round_number(left), round_number(right)} - {None}
    if len(numbers) > 1:
        return "CONFLICT"
    a, b = normalize_round(left), normalize_round(right)
    if any(
        getattr(a, name) is not None
        and getattr(b, name) is not None
        and getattr(a, name) != getattr(b, name)
        for name in _ROUND_FIELDS
    ):
        return "CONFLICT"
    known = [getattr(a, name) for name in ("round_number", "knockout_stage")]
    if any(value is not None for value in known) and all(
        getattr(a, name) == getattr(b, name) for name in _ROUND_FIELDS
    ):
        return "EQUAL"
    return "UNKNOWN"


def _proof(
    stale: dict[str, Any], final: dict[str, Any], natives: dict[UUID, list[Native]]
) -> str | None:
    """Positive evidence that the copy is the final's match, not another meeting."""
    for item in natives.get(stale["fixture_id"], []):
        if item.kickoff is not None and abs(item.kickoff - final["kickoff_at"]) <= NATIVE_MOVE:
            return f"COPY_NATIVE_AT_FINAL_KICKOFF:{item.provider}"
    if _round_relation(stale["round_name"], final["round_name"]) == "EQUAL":
        return "EQUAL_ROUND"
    return None


def _native_refusal(
    stale: dict[str, Any],
    final: dict[str, Any],
    natives: dict[UUID, list[Native]],
    now: datetime,
) -> str | None:
    """Why a provider binding of the copy contradicts it being the final's match."""
    final_natives = {(item.provider, item.native) for item in natives.get(final["id"], [])}
    final_providers = {provider for provider, _ in final_natives}
    for item in natives.get(stale["fixture_id"], []):
        if (
            item.provider in final_providers
            and (item.provider, item.native) not in final_natives
            and item.status not in NOT_PLAYED
        ):
            return f"PROVIDER_LISTS_TWO_EVENTS:{item.provider}"
        if item.status in FINAL_STATUSES and item.score != (
            final["home_score"],
            final["away_score"],
        ):
            return f"COPY_FINAL_SCORE_DIFFERS:{item.provider}"
        if item.status in PLAYED - FINAL_STATUSES:
            return f"COPY_OBSERVED_PLAYED:{item.provider}"
        if item.status not in FINAL_STATUSES | NOT_PLAYED and (
            item.kickoff is not None and item.kickoff > now
        ):
            return f"COPY_STILL_UPCOMING:{item.provider}"
    return None


def _paired_refusal(
    row: dict[str, Any],
    twin: dict[str, Any],
    natives: dict[UUID, list[Native]],
    proof: str | None,
    now: datetime,
    played: set[UUID],
    holders: set[UUID],
    repeating: set[UUID],
) -> str | None:
    """Why a copy that has a final twin still stays served, or None when it resolves."""
    if row["fixture_id"] in played:
        return "COPY_OBSERVED_PLAYED"
    if row["fixture_id"] in holders:
        return FORECASTS_ON_COPY
    if refusal := _native_refusal(row, twin, natives, now):
        return refusal
    if row["competition_type"] != "LEAGUE" and proof is None:
        return "NO_POSITIVE_PROOF_OUTSIDE_LEAGUE"
    if row["competition_id"] in repeating and proof is None:
        return "COMPETITION_REPEATS_MEETINGS"
    return None


def assess(
    connection: Connection[Any],
    *,
    fixture_ids: Sequence[UUID] | None = None,
    limit: int = SCAN_LIMIT,
) -> list[Decision]:
    """Read-only: the decision for each unfinished served fixture in scope."""
    params = {
        "lookback": LOOKBACK,
        "settle": SETTLE,
        "span": SPAN,
        "limit": limit,
        "fixtures": list(fixture_ids) if fixture_ids is not None else None,
    }
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(_CANDIDATES, params).fetchall()
    if not rows:
        return []
    twins: dict[UUID, tuple[dict[str, Any] | None, str | None]] = {
        row["fixture_id"]: _twin(row) for row in rows
    }
    paired = [(row, twin) for row in rows if (twin := twins[row["fixture_id"]][0]) is not None]
    repeating: set[UUID] = set()
    natives: dict[UUID, list[Native]] = defaultdict(list)
    played: set[UUID] = set()
    holders: set[UUID] = set()
    if paired:
        repeating = {
            row[0]
            for row in connection.execute(
                _REPEATING,
                {
                    **params,
                    "scheduled": SCHEDULED_WINDOW.total_seconds(),
                    "competitions": sorted({row["competition_id"] for row, _ in paired}),
                },
            )
        }
        ids = [row["fixture_id"] for row, _ in paired]
        ids += [UUID(str(twin["fixture_id"])) for _, twin in paired]
        for fixture, code, native, status, kickoff, home, away in connection.execute(
            _NATIVES, (ids,)
        ):
            natives[fixture].append(Native(code, native, status, kickoff, (home, away)))
        played = {
            row[0]
            for row in connection.execute(
                _PLAYED_OBSERVATIONS, ([row["fixture_id"] for row, _ in paired], sorted(PLAYED))
            )
        }
        verified = {
            row[0]
            for row in connection.execute(
                _VERIFIED, ([UUID(str(twin["fixture_id"])) for _, twin in paired],)
            )
        }
        holders = {
            row[0]
            for row in connection.execute(
                _FORECAST_HOLDERS,
                {
                    "ids": [
                        row["fixture_id"]
                        for row, twin in paired
                        if UUID(str(twin["fixture_id"])) not in verified
                    ]
                },
            )
        }
    decisions = []
    now = datetime.now(UTC)
    for row in rows:
        twin, refusal = twins[row["fixture_id"]]
        proof: str | None = None
        final = UUID(str(twin["fixture_id"])) if twin is not None else None
        if twin is not None:
            twin["id"] = final
            proof = _proof(row, twin, natives)
            refusal = _paired_refusal(row, twin, natives, proof, now, played, holders, repeating)
        evidence = {
            "rule": RESOLUTION_VERSION,
            "member_fixture_id": str(row["fixture_id"]),
            "member_status": row["status"],
            "member_kickoff_at": row["kickoff_at"].isoformat(),
            "member_round": row["round_name"],
            "representative_fixture_id": str(final) if final else None,
            "representative_kickoff_at": twin["kickoff_at"].isoformat() if twin else None,
            "representative_status": twin["status"] if twin else None,
            "representative_round": twin["round_name"] if twin else None,
            "competition_id": str(row["competition_id"]),
            "competition_type": row["competition_type"],
            "proof": proof,
            "representative_score": [twin["home_score"], twin["away_score"]] if twin else None,
            "member_natives": sorted(
                (
                    {
                        "provider": item.provider,
                        "native": item.native,
                        "status": item.status,
                        "kickoff_at": item.kickoff.isoformat() if item.kickoff else None,
                        "score": list(item.score),
                    }
                    for item in natives.get(row["fixture_id"], [])
                ),
                key=lambda item: (item["provider"], item["native"]),
            ),
            "windows_days": {
                "span": SPAN.days,
                "postponed": POSTPONED_WINDOW.days,
                "scheduled": SCHEDULED_WINDOW.days,
            },
        }
        decisions.append(
            Decision(row["fixture_id"], final if refusal is None else None, refusal, evidence)
        )
    return decisions


def _write(connection: Connection[Any], decision: Decision) -> bool:
    assert decision.representative is not None
    connection.execute(
        """UPDATE football.fixture_identity_resolutions SET active=false
           WHERE member_fixture_id=%s AND active AND resolution_status='UNIQUE'""",
        (decision.member,),
    )
    row = connection.execute(
        """INSERT INTO football.fixture_identity_resolutions (
               canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
               resolution_status,selected_competition_id,resolution_reason,evidence_json,
               evidence_sha256,resolution_version,active,created_at)
           SELECT %(rep)s,%(member)s,%(rep)s,'DUPLICATE_RESOLVED',%(competition)s,%(reason)s,
                  %(evidence)s,%(sha)s,%(version)s,true,%(now)s
           WHERE NOT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions
                             WHERE member_fixture_id=%(member)s AND active)
           ON CONFLICT DO NOTHING RETURNING 1""",
        {
            "rep": decision.representative,
            "member": decision.member,
            "competition": UUID(decision.evidence["competition_id"]),
            "reason": RESOLUTION_REASON,
            "evidence": Jsonb(decision.evidence),
            "sha": sha256_json(decision.evidence),
            "version": RESOLUTION_VERSION,
            "now": datetime.now(UTC),
        },
    ).fetchone()
    return row is not None


def resolve_reschedules(
    connection: Connection[Any],
    *,
    fixture_ids: Sequence[UUID] | None = None,
    limit: int = SCAN_LIMIT,
    failures: list[dict[str, Any]] | None = None,
) -> int:
    """Resolve eligible reschedule twins; returns the number of rows written.

    The scan runs without locks; only its eligible copies are re-assessed and written
    in one short transaction under the identity locks, so a concurrent mapping or
    resolution change cannot slip between check and write. With ``failures``, a batch
    that fails is rolled back and its copies are written one by one, so only the copy
    that fails is held; its failure is classified there (``pair_failures``).
    """
    with connection.transaction():
        eligible = [
            item.member
            for item in assess(connection, fixture_ids=fixture_ids, limit=limit)
            if item.representative is not None
        ]
    written = 0
    for batch in batched(eligible, BATCH, strict=False):
        if failures is None:
            written += _write_batch(connection, batch)
            continue
        whole: list[dict[str, Any]] = []
        done, count = pair_failures.contain(
            connection,
            whole,
            "reschedule",
            batch,
            partial(_write_batch, connection, batch),
        )
        if done:
            written += count or 0
            continue
        # The batch rolled back as a whole: isolate the copy that fails.
        for member in batch:
            done, count = pair_failures.contain(
                connection, failures, "reschedule", (member,),
                partial(_write_batch, connection, (member,)),
            )  # fmt: skip
            written += count or 0
    return written


def _write_batch(connection: Connection[Any], batch: Sequence[UUID]) -> int:
    with connection.transaction():
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        return sum(
            _write(connection, decision)
            for decision in assess(connection, fixture_ids=list(batch), limit=len(batch))
            if decision.representative is not None
        )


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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--apply", action="store_true", help="write eligible resolutions")
    parser.add_argument("--limit", type=int, default=SCAN_LIMIT)
    args = parser.parse_args(argv)
    with psycopg.connect(args.database_url) as connection:
        if args.apply:
            written = resolve_reschedules(connection, limit=args.limit)
            print(json.dumps({"written": written}))
            return 0
        connection.read_only = True
        decisions = assess(connection, limit=args.limit)
    counts: dict[str, int] = defaultdict(int)
    for item in decisions:
        counts[item.refusal or "ELIGIBLE"] += 1
    print(json.dumps({"assessed": len(decisions), "outcomes": dict(sorted(counts.items()))}))
    for item in decisions:
        if item.representative is not None:
            print(json.dumps(item.evidence, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
