"""Shared matchday integrity prioritization, orphan consolidation, and retained-evidence recovery.

Reused by all three Fixtures page actions (Scores, Resolve Duplicates, Correct Fixture Dates)
so they share one authoritative Awaiting Results classification, one priority ordering,
one reassigned-mapping orphan consolidation rule, and one batched retained-observation
result/status recovery helper.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.errors import CheckViolation
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from football.product import fixture_kickoff_authority as kickoff_authority
from football.product import pair_failures
from football.product.domain import sha256_json
from football.product.fixture_attribution import fixture_attribution
from football.product.fixture_same_day import REVERSED, SERVED
from football.storage.locks import (
    FIXTURE_CROSSWALK_LOCK,
    IDENTITY_ADMISSION_LOCK,
    bounded_critical_section,
)

# Authoritative backend play-window threshold matching go/api/internal/app/product.go
# and shared 6-tier priority matching fixture_requalification.py (#972 / #973).
RESULT_OVERDUE_AFTER = timedelta(hours=4)
LIVE_WINDOW_FUTURE = timedelta(minutes=15)
IMMINENT_WINDOW = timedelta(hours=48)
SETTLE_GRACE = timedelta(hours=3)
OBSERVATION_TOLERANCE = timedelta(minutes=30)

TERMINAL_OR_NOT_PLAYED = frozenset({"FINISHED", "AWARDED", "POSTPONED", "CANCELLED", "ABANDONED"})
LIVE_STATUSES = frozenset({"LIVE", "HALF_TIME"})
LIVE_BLOCKER_STATUSES = frozenset({"LIVE", "HALF_TIME", "SUSPENDED", "INTERRUPTED"})
VALID_SCORE_BASES = frozenset({"REGULATION_90", "EXTRA_TIME", "PENALTY_SHOOTOUT"})
NON_PLAYED_STATUSES = frozenset({"POSTPONED", "CANCELLED", "ABANDONED"})

# Reconciled 6-tier priority ordering across live reconciliation, Scores,
# Resolve Duplicates, and Correct Fixture Dates (1 = highest):
# 1. Live in-play fixtures with identity or score blockers
# 2. Awaiting Results (overdue / past-kickoff without final)
# 3. Upcoming imminent (<48h) with unconfirmed identity
# 4. Remaining unconfirmed / provisional records
# 5. Known duplicate/kickoff/result conflicts or suspicious/stale fixtures
# 6. Remaining eligible fixtures
PRIORITY_LIVE_BLOCKED = 1
PRIORITY_AWAITING_RESULTS = 2
PRIORITY_IMMINENT_UNCONFIRMED = 3
PRIORITY_UNCONFIRMED = 4
PRIORITY_KNOWN_CONFLICT = 5
PRIORITY_REMAINING = 6

PRIORITY_TIER_SQL = """CASE
    WHEN {f}.status IN ('LIVE','HALF_TIME','SUSPENDED','INTERRUPTED')
     AND {f}.kickoff_at BETWEEN statement_timestamp()-interval '4 hours'
                            AND statement_timestamp()+interval '15 minutes'
     AND ({f}.identity_status<>'VERIFIED' OR {f}.home_score IS NULL OR {f}.away_score IS NULL)
    THEN 1
    WHEN {f}.status NOT IN ('FINISHED','AWARDED','POSTPONED','CANCELLED','ABANDONED')
     AND {f}.kickoff_at<=statement_timestamp()
     AND NOT ({f}.status IN ('LIVE','HALF_TIME')
              AND {f}.kickoff_at>=statement_timestamp()-interval '4 hours')
    THEN 2
    WHEN {f}.status='SCHEDULED'
     AND {f}.kickoff_at BETWEEN statement_timestamp()-interval '4 hours'
                            AND statement_timestamp()+interval '48 hours'
     AND {f}.identity_status<>'VERIFIED'
    THEN 3
    WHEN {f}.identity_status<>'VERIFIED'
    THEN 4
    ELSE 6
END"""

ORPHAN_RESOLUTION_VERSION = "ReassignedMappingOrphanV1"
ORPHAN_RESOLUTION_REASON = (
    "Served fixture has zero active provider mappings and its historical mapping "
    "was reassigned to the surviving canonical fixture"
)

_REASSIGNED_ORPHANS = f"""
WITH candidates AS MATERIALIZED (
    SELECT f.fixture_id AS member_id,
           f.kickoff_at AS member_kickoff,
           f.status AS member_status,
           f.home_score AS member_home_score,
           f.away_score AS member_away_score,
           f.identity_status AS member_identity_status,
           f.competition_id AS member_competition_id,
           c.name AS member_competition_name,
           ht.name AS member_home_name,
           at.name AS member_away_name,
           EXISTS (SELECT 1 FROM football.product_forecasts pf
                   WHERE pf.fixture_id = f.fixture_id) AS has_forecasts,
           EXISTS (SELECT 1 FROM football.external_predictions ep
                   WHERE ep.fixture_id = f.fixture_id AND ep.match_status = 'MATCHED'
                   UNION ALL
                   SELECT 1 FROM football.external_prediction_bindings eb
                   WHERE eb.fixture_id = f.fixture_id
                     AND eb.match_status = 'MATCHED') AS has_predictions,
           {REVERSED.format(f="f.fixture_id")} AS previously_reversed
    FROM football.product_fixtures f
    JOIN football.product_competitions c ON c.competition_id = f.competition_id
    JOIN football.product_teams ht ON ht.team_id = f.home_team_id
    JOIN football.product_teams at ON at.team_id = f.away_team_id
    WHERE (%(fixture_ids)s::uuid[] IS NULL OR f.fixture_id = ANY(%(fixture_ids)s::uuid[]))
      AND {SERVED.format(f="f")}
      AND NOT EXISTS (
          SELECT 1 FROM football.match_provider_mappings active_mp
          WHERE active_mp.match_id = f.fixture_id AND active_mp.valid_to IS NULL
      )
      AND EXISTS (
          SELECT 1 FROM football.match_provider_mappings closed_mp
          WHERE closed_mp.match_id = f.fixture_id AND closed_mp.valid_to IS NOT NULL
      )
    ORDER BY
      CASE WHEN f.status NOT IN ('FINISHED','AWARDED','POSTPONED','CANCELLED','ABANDONED')
                AND f.kickoff_at <= statement_timestamp() THEN 0 ELSE 1 END,
      f.kickoff_at DESC, f.fixture_id
    LIMIT %(limit)s
)
SELECT c.*,
       p.code AS provider_code,
       mp_old.provider_match_id,
       mp_old.valid_to AS reassigned_at,
       rep.fixture_id AS rep_id,
       rep.kickoff_at AS rep_kickoff,
       rep.status AS rep_status,
       rep.home_score AS rep_home_score,
       rep.away_score AS rep_away_score,
       rep.identity_status AS rep_identity_status,
       rep.competition_id AS rep_competition_id
FROM candidates c
JOIN football.match_provider_mappings mp_old
  ON mp_old.match_id = c.member_id AND mp_old.valid_to IS NOT NULL
JOIN football.providers p ON p.id = mp_old.provider_id
JOIN football.match_provider_mappings mp_new
  ON mp_new.provider_id = mp_old.provider_id
 AND mp_new.provider_match_id = mp_old.provider_match_id
 AND mp_new.valid_to IS NULL
 AND mp_new.match_id <> c.member_id
JOIN football.product_fixtures rep ON rep.fixture_id = mp_new.match_id
WHERE {SERVED.format(f="rep")}
ORDER BY c.member_id, mp_old.valid_to DESC
"""

_BATCH_UNFINISHED = f"""
SELECT f.fixture_id, f.kickoff_at, f.status, f.home_score, f.away_score,
       EXISTS (SELECT 1 FROM football.product_result_quarantines q
               WHERE q.fixture_id = f.fixture_id AND q.released_at IS NULL) AS quarantined,
       EXISTS (SELECT 1 FROM football.official_result_in_force(f.fixture_id)) AS official_in_force,
       ARRAY(SELECT r.member_fixture_id FROM football.fixture_identity_resolutions r
             WHERE r.representative_fixture_id = f.fixture_id AND r.active
               AND r.resolution_status = 'DUPLICATE_RESOLVED'
               AND r.member_fixture_id <> f.fixture_id
             ORDER BY r.member_fixture_id) AS absorbed
FROM football.product_fixtures f
WHERE f.fixture_id = ANY(%s::uuid[])
  AND {SERVED.format(f="f")}
  AND NOT (f.status IN ('FINISHED', 'AWARDED')
           AND f.home_score IS NOT NULL AND f.away_score IS NOT NULL)
"""

_BATCH_LATEST_OBS = """
SELECT DISTINCT ON (mp.match_id, o.provider_code, o.provider_match_id)
       mp.match_id, o.provider_code, o.provider_match_id, o.kickoff_at,
       o.canonical_status, o.home_score, o.away_score, o.result_score_basis,
       o.observed_at, o.source_snapshot_id
FROM football.match_provider_mappings mp
JOIN football.providers p ON p.id = mp.provider_id
JOIN football.product_provider_fixture_observations o
  ON o.provider_code = p.code AND o.provider_match_id = mp.provider_match_id
WHERE mp.match_id = ANY(%s::uuid[]) AND mp.valid_to IS NULL
ORDER BY mp.match_id, o.provider_code, o.provider_match_id,
         o.observed_at DESC, o.observation_id DESC
"""

_BATCH_FEED_ORIGIN_OBS = """
SELECT DISTINCT ON (mp.match_id, o.provider_code, o.provider_match_id)
       mp.match_id, o.provider_code, o.provider_match_id, o.kickoff_at,
       o.canonical_status, o.home_score, o.away_score, o.result_score_basis,
       o.observed_at, o.source_snapshot_id,
       o.provider_home_team_name, o.provider_away_team_name,
       ao.provider_home_team_name, ao.provider_away_team_name, ao.kickoff_at
FROM football.match_provider_mappings mp
JOIN football.providers p ON p.id = mp.provider_id AND p.code = %(origin)s
JOIN football.product_fixtures f ON f.fixture_id = mp.match_id
  AND f.identity_status = 'VERIFIED'
JOIN football.product_provider_fixture_observations o
  ON o.provider_code = %(provider)s AND o.provider_match_id = mp.provider_match_id
JOIN LATERAL (
    SELECT provider_home_team_name, provider_away_team_name, kickoff_at
    FROM football.product_provider_fixture_observations
    WHERE provider_code = %(origin)s AND provider_match_id = mp.provider_match_id
    ORDER BY observed_at DESC, observation_id DESC LIMIT 1
) ao ON true
WHERE mp.match_id = ANY(%(match_ids)s::uuid[])
  AND mp.valid_to IS NULL AND mp.mapping_confidence = 1
  AND mp.mapping_method IN ('explicit_crosswalk', 'manual', 'deterministic', 'provider_native')
ORDER BY mp.match_id, o.provider_code, o.provider_match_id,
         o.observed_at DESC, o.observation_id DESC
"""


def _idle(connection: Connection[Any]) -> None:
    if connection.info.transaction_status != TransactionStatus.IDLE:
        connection.commit()


def is_awaiting_result(
    status: str, kickoff_at: datetime, now: datetime, *, score_missing: bool = False
) -> bool:
    """Authoritative backend Awaiting Results classification matching product.go."""
    if kickoff_at > now:
        return False
    if status in {"FINISHED", "AWARDED"}:
        return score_missing
    if status in NON_PLAYED_STATUSES:
        return False
    return not (status in LIVE_STATUSES and (now - kickoff_at) <= RESULT_OVERDUE_AFTER)


def classify_priority(
    status: str,
    kickoff_at: datetime,
    identity_status: str,
    now: datetime,
    *,
    home_score: int | None = None,
    away_score: int | None = None,
    has_conflict: bool = False,
    has_suspicious: bool = False,
) -> int:
    """Return reconciled 6-tier priority (1 = live blocker, 2 = Awaiting Results, ..., 6 = rest)."""
    in_play = status in LIVE_BLOCKER_STATUSES and (
        now - RESULT_OVERDUE_AFTER <= kickoff_at <= now + LIVE_WINDOW_FUTURE
    )
    if in_play and (identity_status != "VERIFIED" or home_score is None or away_score is None):
        return PRIORITY_LIVE_BLOCKED
    if is_awaiting_result(status, kickoff_at, now):
        return PRIORITY_AWAITING_RESULTS
    if (
        status == "SCHEDULED"
        and identity_status != "VERIFIED"
        and kickoff_at <= now + IMMINENT_WINDOW
    ):
        return PRIORITY_IMMINENT_UNCONFIRMED
    if identity_status != "VERIFIED":
        return PRIORITY_UNCONFIRMED
    if has_conflict or has_suspicious:
        return PRIORITY_KNOWN_CONFLICT
    return PRIORITY_REMAINING


def consolidate_awaiting_same_day_twins(
    connection: Connection[Any],
    awaiting_ids: Sequence[UUID],
    *,
    competition_root: UUID | None = None,
    apply: bool = True,
    actor: str = "system:matchday-integrity",
) -> list[dict[str, Any]]:
    """Consolidate same-day/cross-kickoff twins for Awaiting Results via duplicate rules."""
    if not awaiting_ids:
        return []
    from football.product import fixture_duplicate_reports as reports
    from football.product import fixture_matchday_duplicates as matchday_dups
    from football.product.fixture_lineage import canonical_pairing
    from football.product.fixture_same_event import clusters
    from football.product.resolution_errors import ResolutionError

    _idle(connection)
    home_expr, away_expr = canonical_pairing("f")
    with connection.transaction():
        bounds = connection.execute(
            "SELECT min(kickoff_at), max(kickoff_at) FROM football.product_fixtures "
            "WHERE fixture_id = ANY(%s::uuid[])",
            (list(awaiting_ids),),
        ).fetchone()
        team_rows = connection.execute(
            f"SELECT {home_expr}, {away_expr} FROM football.product_fixtures f "
            "WHERE f.fixture_id = ANY(%s::uuid[])",
            (list(awaiting_ids),),
        ).fetchall()
    if not bounds or bounds[0] is None or bounds[1] is None:
        return []
    anchor_teams = sorted({t for row in team_rows for t in row if t is not None}, key=str)
    scan_start = bounds[0] - matchday_dups.WINDOW
    scan_end = bounds[1] + matchday_dups.WINDOW
    _idle(connection)
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            matchday_dups._FIXTURES,
            {
                "start": scan_start,
                "end": scan_end,
                "competition_root": competition_root,
                "anchor_teams": anchor_teams,
            },
        ).fetchall()
    anchors = set(awaiting_ids)
    groups = [sorted(g, key=str) for g in clusters(matchday_dups.candidate_pairs(rows, anchors))]
    consolidated: list[dict[str, Any]] = []
    for ids in groups:
        if len(ids) > reports.MAX_FIXTURES:
            continue
        try:
            record = reports._automatic(
                connection, ids, apply, matchday_dups.ACCEPTED_WARNINGS, actor
            )
        except (ValueError, ResolutionError, CheckViolation):
            if connection.info.transaction_status != TransactionStatus.IDLE:
                connection.rollback()
            continue
        if record.get("status") == "CONSOLIDATED" or (
            record.get("written") and not record.get("refusal")
        ):
            consolidated.append(
                {
                    "fixture_ids": [UUID(str(i)) for i in record.get("fixture_ids", ids)],
                    "survivor_id": record.get("survivor_id"),
                }
            )
    return consolidated


def sweep_system_wide(
    connection: Connection[Any],
    *,
    limit: int = 500,
    apply: bool = True,
    actor: str = "system:matchday-integrity-sweep",
) -> dict[str, Any]:
    """Bounded system-wide remediation of reassigned-mapping orphans and retained observations."""
    now = datetime.now(UTC)
    orphans = consolidate_reassigned_orphans(
        connection, fixture_ids=None, limit=limit, apply=apply, actor=actor
    )
    orphans_consolidated = [o for o in orphans if o["applied"]]
    orphans_refused = [o for o in orphans if not o["applied"]]

    _idle(connection)
    with connection.transaction():
        awaiting_ids = [
            row[0]
            for row in connection.execute(
                f"""SELECT f.fixture_id
                    FROM football.product_fixtures f
                    WHERE f.status IN ('SCHEDULED','LIVE','HALF_TIME','SUSPENDED','INTERRUPTED')
                      AND f.kickoff_at <= statement_timestamp() - interval '3 hours'
                      AND {SERVED.format(f="f")}
                    ORDER BY f.kickoff_at DESC, f.fixture_id
                    LIMIT %s""",
                (limit,),
            ).fetchall()
        ]
    retained = recover_retained_observations(connection, awaiting_ids, now=now, apply=apply)
    unique_ids = {str(o["member_fixture_id"]) for o in orphans_consolidated} | set(
        retained["fixture_ids"]
    )
    return {
        "status": "COMPLETED",
        "applied": apply,
        "orphans_examined": len(orphans),
        "orphans_consolidated": len(orphans_consolidated),
        "orphans_refused": len(orphans_refused),
        "awaiting_examined_for_retained": len(awaiting_ids),
        "scores_recovered": retained["scores_recovered"],
        "statuses_corrected": retained["statuses_corrected"],
        "unique_fixtures_remediated": len(unique_ids),
    }


def _orphan_refusal(rows: Sequence[dict[str, Any]]) -> str | None:
    rep_ids = {r["rep_id"] for r in rows}
    if len(rep_ids) != 1:
        return "AMBIGUOUS_REASSIGNMENT"
    first = rows[0]
    if first["previously_reversed"]:
        return "PREVIOUSLY_REVERSED_DECISION"
    if (
        first["member_status"] in {"FINISHED", "AWARDED"}
        and first["member_home_score"] is not None
        and (
            first["rep_status"] not in {"FINISHED", "AWARDED"}
            or first["rep_home_score"] != first["member_home_score"]
            or first["rep_away_score"] != first["member_away_score"]
        )
    ):
        return "SCORE_CONFLICT"
    if (
        first["member_identity_status"] == "VERIFIED"
        and (first["has_forecasts"] or first["has_predictions"])
        and first["rep_identity_status"] != "VERIFIED"
    ):
        return "DEPENDENTS_REQUIRE_VERIFIED_SURVIVOR"
    return None


def _write_orphan_resolution(
    connection: Connection[Any],
    member_id: UUID,
    rep_id: UUID,
    competition_id: UUID,
    evidence: dict[str, Any],
) -> bool:
    connection.execute(
        """UPDATE football.fixture_identity_resolutions SET active = false
           WHERE member_fixture_id = %s AND active AND resolution_status = 'UNIQUE'""",
        (member_id,),
    )
    row = connection.execute(
        """INSERT INTO football.fixture_identity_resolutions (
               canonical_real_fixture_id, member_fixture_id, representative_fixture_id,
               resolution_status, selected_competition_id, resolution_reason, evidence_json,
               evidence_sha256, resolution_version, active, created_at)
           SELECT %(rep)s, %(member)s, %(rep)s, 'DUPLICATE_RESOLVED', %(competition)s, %(reason)s,
                  %(evidence)s, %(sha)s, %(version)s, true, %(now)s
           WHERE NOT EXISTS (
               SELECT 1 FROM football.fixture_identity_resolutions
               WHERE member_fixture_id = %(member)s AND active
           )
           ON CONFLICT DO NOTHING RETURNING 1""",
        {
            "rep": rep_id,
            "member": member_id,
            "competition": competition_id,
            "reason": ORPHAN_RESOLUTION_REASON,
            "evidence": Jsonb(evidence),
            "sha": sha256_json(evidence),
            "version": ORPHAN_RESOLUTION_VERSION,
            "now": datetime.now(UTC),
        },
    ).fetchone()
    return row is not None


def consolidate_reassigned_orphans(
    connection: Connection[Any],
    *,
    fixture_ids: Sequence[UUID] | None = None,
    limit: int = 500,
    apply: bool = True,
    actor: str = "system:matchday-integrity",
    failures: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Consolidate served fixtures with 0 active mappings whose historical mapping moved.

    Each member is written in its own transaction. A dependents backstop refusal is
    recorded on its entry; with ``failures``, any other containable failure of one
    member is classified there too (``pair_failures``) and the others still go on.
    """
    if fixture_ids is not None and len(fixture_ids) == 0:
        return []
    _idle(connection)
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        raw = cursor.execute(
            _REASSIGNED_ORPHANS,
            {
                "fixture_ids": list(fixture_ids) if fixture_ids is not None else None,
                "limit": limit,
            },
        ).fetchall()
    by_member: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
    for row in raw:
        by_member[row["member_id"]].append(row)

    results: list[dict[str, Any]] = []
    for member_id, group in by_member.items():
        first = group[0]
        refusal = _orphan_refusal(group)
        rep_id: UUID = first["rep_id"]
        evidence = {
            "actor": actor,
            "member_fixture_id": str(member_id),
            "representative_fixture_id": str(rep_id),
            "member_kickoff_at": first["member_kickoff"].isoformat(),
            "representative_kickoff_at": first["rep_kickoff"].isoformat(),
            "reassigned_mappings": [
                {
                    "provider": r["provider_code"],
                    "provider_match_id": r["provider_match_id"],
                    "reassigned_at": r["reassigned_at"].isoformat(),
                }
                for r in group
            ],
        }
        entry: dict[str, Any] = {
            "member_fixture_id": member_id,
            "representative_fixture_id": rep_id,
            "home": first["member_home_name"],
            "away": first["member_away_name"],
            "competition": first["member_competition_name"],
            "old_kickoff_at": first["member_kickoff"],
            "new_kickoff_at": first["rep_kickoff"],
            "identity_status": first["member_identity_status"],
            "status": first["member_status"],
            "applied": False,
            "refusal": refusal,
        }
        if refusal is not None:
            results.append(entry)
            continue
        if not apply:
            entry["applied"] = True
            results.append(entry)
            continue
        if failures is None:
            try:
                entry["applied"] = _consolidate_orphan(
                    connection, member_id, rep_id, first, evidence
                )
            except CheckViolation:
                if connection.info.transaction_status != TransactionStatus.IDLE:
                    connection.rollback()
                entry["refusal"] = "BACKSTOP_REFUSED"
        else:
            _idle(connection)
            done, written = pair_failures.contain(
                connection, failures, "orphans", (member_id, rep_id),
                partial(_consolidate_orphan, connection, member_id, rep_id, first, evidence),
            )  # fmt: skip
            entry["applied"] = bool(written)
            if not done:
                entry["refusal"] = failures[-1]["class"]
        results.append(entry)
    return results


def _consolidate_orphan(
    connection: Connection[Any],
    member_id: UUID,
    rep_id: UUID,
    first: dict[str, Any],
    evidence: dict[str, Any],
) -> bool:
    _idle(connection)
    with bounded_critical_section(
        connection,
        (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK),
        operation="reassigned_orphan_consolidation",
    ):
        connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents IMMEDIATE")
        written = _write_orphan_resolution(
            connection, member_id, rep_id, first["rep_competition_id"], evidence
        )
        connection.execute("SET CONSTRAINTS football.enforce_fixture_dependents DEFERRED")
    return bool(written)


def _choose_final(matching: Sequence[tuple[Any, ...]]) -> tuple[Any, ...] | None:
    finals = [
        item
        for item in matching
        if item[4] == "FINISHED"
        and item[5] is not None
        and item[6] is not None
        and item[7] in VALID_SCORE_BASES
    ]
    if not finals or len({(item[5], item[6]) for item in finals}) != 1:
        return None
    return next(
        (item for item in finals if item[1] == kickoff_authority.PRIMARY_AUTHORITY),
        finals[0],
    )


def _choose_non_played(matching: Sequence[tuple[Any, ...]]) -> tuple[Any, ...] | None:
    if any(item[4] in kickoff_authority.PLAYED for item in matching):
        return None
    not_played = [item for item in matching if item[4] in NON_PLAYED_STATUSES]
    if len({item[4] for item in not_played}) != 1:
        return None
    has_primary = any(item[1] == kickoff_authority.PRIMARY_AUTHORITY for item in not_played)
    if not has_primary and len({item[1] for item in not_played}) < 2:
        return None
    return next(
        (item for item in not_played if item[1] == kickoff_authority.PRIMARY_AUTHORITY),
        not_played[0],
    )


def _apply_retained_observation(
    connection: Connection[Any],
    row: dict[str, Any],
    matching: Sequence[tuple[Any, ...]],
    now: datetime,
    apply: bool,
) -> tuple[int, int]:
    """Apply one retained final or non-played observation; return (scores, statuses) updated."""
    fid: UUID = row["fixture_id"]
    if chosen := _choose_final(matching):
        if apply:
            _idle(connection)
            with connection.transaction(), fixture_attribution(connection, chosen[9]):
                updated = connection.execute(
                    """UPDATE football.product_fixtures
                       SET status = 'FINISHED', home_score = %s, away_score = %s,
                           result_score_basis = %s, updated_at = clock_timestamp()
                       WHERE fixture_id = %s
                         AND (status NOT IN ('FINISHED', 'AWARDED')
                              OR home_score IS NULL OR away_score IS NULL)""",
                    (chosen[5], chosen[6], chosen[7], fid),
                ).rowcount
            if not updated:
                return 0, 0
        return 1, (1 if row["status"] != "FINISHED" else 0)
    if row["status"] != "SCHEDULED" or row["kickoff_at"] > now - SETTLE_GRACE:
        return 0, 0
    if chosen := _choose_non_played(matching):
        if apply:
            _idle(connection)
            with connection.transaction(), fixture_attribution(connection, chosen[9]):
                updated = connection.execute(
                    """UPDATE football.product_fixtures
                       SET status = %s, updated_at = clock_timestamp()
                       WHERE fixture_id = %s AND status = 'SCHEDULED'""",
                    (str(chosen[4]), fid),
                ).rowcount
            if not updated:
                return 0, 0
        return 0, 1
    return 0, 0


def _feed_origin_observations(
    connection: Connection[Any],
    all_ids: Sequence[UUID],
    seen_pairs: set[tuple[Any, str, str]],
) -> list[tuple[Any, ...]]:
    from football.product.shared_feed_identity import FEED_ORIGIN, same_published_name

    extra: list[tuple[Any, ...]] = []
    for feed_provider, origin_provider in FEED_ORIGIN.items():
        origin_rows = connection.execute(
            _BATCH_FEED_ORIGIN_OBS,
            {"provider": feed_provider, "origin": origin_provider, "match_ids": list(all_ids)},
        ).fetchall()
        for item in origin_rows:
            key = (item[0], str(item[1]), str(item[2]))
            if key in seen_pairs:
                continue
            if (
                same_published_name(item[10], item[12])
                and same_published_name(item[11], item[13])
                and item[3] is not None
                and item[14] is not None
                and abs(item[3] - item[14]) <= OBSERVATION_TOLERANCE
            ):
                extra.append(item[:10])
                seen_pairs.add(key)
    return extra


def recover_retained_observations(
    connection: Connection[Any],
    fixture_ids: Sequence[UUID],
    *,
    now: datetime,
    apply: bool = True,
    failures: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Recover verified final scores or non-played statuses from retained DB observations.

    Each fixture is updated in its own transaction; with ``failures`` one fixture's
    containable failure is classified there (``pair_failures``) and the others go on.
    """
    if not fixture_ids:
        return {"scores_recovered": 0, "statuses_corrected": 0, "fixture_ids": []}
    _idle(connection)
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(_BATCH_UNFINISHED, (list(fixture_ids),)).fetchall()
        eligible = [r for r in rows if not r["quarantined"] and not r["official_in_force"]]
        if not eligible:
            return {"scores_recovered": 0, "statuses_corrected": 0, "fixture_ids": []}
        all_ids = [fid for r in eligible for fid in (r["fixture_id"], *(r["absorbed"] or ()))]
        obs_rows = connection.execute(_BATCH_LATEST_OBS, (all_ids,)).fetchall()
        seen_pairs = {(row[0], str(row[1]), str(row[2])) for row in obs_rows}
        obs_rows.extend(_feed_origin_observations(connection, all_ids, seen_pairs))
        denied = kickoff_authority._denied_canonical_providers(
            connection, [str(item[1]) for item in obs_rows]
        )

    obs_by_match: dict[UUID, list[tuple[Any, ...]]] = defaultdict(list)
    for item in obs_rows:
        if str(item[1]) not in denied:
            obs_by_match[item[0]].append(item)

    scores_recovered = 0
    statuses_corrected = 0
    remediated: list[str] = []
    for row in eligible:
        fid: UUID = row["fixture_id"]
        kickoff: datetime = row["kickoff_at"]
        ids = [fid, *(row["absorbed"] or ())]
        matching = [
            item
            for mid in ids
            for item in obs_by_match.get(mid, ())
            if item[3] is not None and abs(item[3] - kickoff) <= OBSERVATION_TOLERANCE
        ]
        if not matching:
            continue
        if failures is None:
            scored, status_chg = _apply_retained_observation(connection, row, matching, now, apply)
        else:
            _idle(connection)
            done, changed = pair_failures.contain(
                connection, failures, "retained_scores", (fid,),
                partial(_apply_retained_observation, connection, row, matching, now, apply),
            )  # fmt: skip
            scored, status_chg = changed if done and changed is not None else (0, 0)
        if scored or status_chg:
            scores_recovered += scored
            statuses_corrected += status_chg
            remediated.append(str(fid))

    return {
        "scores_recovered": scores_recovered,
        "statuses_corrected": statuses_corrected,
        "fixture_ids": sorted(set(remediated)),
    }
