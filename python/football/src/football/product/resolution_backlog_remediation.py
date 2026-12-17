"""Bounded, resumable, auditable Resolution Center backlog remediation.

Preserves all SUSPENDED-provider (e.g. ``openfootball``) quarantined records
untouched and never deletes valid fixtures, predictions, observations, or
canonical mappings.
"""

from __future__ import annotations

import contextlib
import json
import time as clock
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

from psycopg import Connection

from football.product.domain import sha256_json
from football.product.fixture_requalification import requalify_provisional_unlocked
from football.product.identity_admission import admit_provider_mappings

ACTOR = "system:resolution-remediation"
BATCH_SIZE = 500


def _suspended_providers(connection: Connection[Any]) -> tuple[str, ...]:
    row = connection.execute(
        "SELECT to_regclass('football.provider_admission_current') IS NOT NULL"
    ).fetchone()
    if not (row and row[0]):
        return ()
    return tuple(
        r[0]
        for r in connection.execute(
            """SELECT DISTINCT provider_code
               FROM football.provider_admission_current
               WHERE kind = 'TRUST' AND scope_kind = 'PROVIDER' AND state = 'SUSPENDED'
               ORDER BY provider_code"""
        ).fetchall()
    )


def dry_run_report(connection: Connection[Any]) -> dict[str, Any]:
    """Compute exact population counts per remediation rule without mutating."""
    suspended = list(_suspended_providers(connection))
    synthetic_providers = connection.execute(
        """SELECT count(*) FROM football.providers p
           WHERE p.code LIKE 'provider_%%'
             AND NOT EXISTS (
                 SELECT 1 FROM football.source_snapshots s WHERE s.provider_id = p.id
             )
             AND NOT EXISTS (
                 SELECT 1 FROM football.match_provider_mappings m WHERE m.provider_id = p.id
             )
             AND NOT EXISTS (
                 SELECT 1 FROM football.team_provider_mappings t WHERE t.provider_id = p.id
             )
             AND NOT EXISTS (
                 SELECT 1 FROM football.competition_provider_mappings c WHERE c.provider_id = p.id
             )"""
    ).fetchone()
    unresolved_identities = connection.execute(
        """WITH latest AS (
               SELECT DISTINCT ON (entity_type, mapping_id)
                      entity_type, mapping_id, disposition
               FROM football.product_identity_admissions
               ORDER BY entity_type, mapping_id, decided_at DESC, decision_id DESC
           )
           SELECT count(*) FROM (
               SELECT 'team' AS kind, m.id, p.code
               FROM football.team_provider_mappings m
               JOIN football.providers p ON p.id = m.provider_id
               WHERE m.valid_to IS NULL AND NOT (p.code = ANY(%s))
               UNION ALL
               SELECT 'competition' AS kind, m.id, p.code
               FROM football.competition_provider_mappings m
               JOIN football.providers p ON p.id = m.provider_id
               WHERE m.valid_to IS NULL AND NOT (p.code = ANY(%s))
           ) m
           LEFT JOIN latest l ON l.entity_type = m.kind AND l.mapping_id = m.id
           WHERE coalesce(l.disposition, 'UNRESOLVED') NOT IN ('ORIGIN_ANCHOR', 'CROSSWALK')""",
        (suspended, suspended),
    ).fetchone()
    provisional_fixtures = connection.execute(
        """SELECT count(*)
           FROM football.product_fixtures f
           LEFT JOIN football.fixture_identity_resolutions r
             ON r.member_fixture_id = f.fixture_id AND r.active
           WHERE f.identity_status = 'PROVISIONAL'
             AND (r.resolution_status IS NULL OR r.resolution_status <> 'DUPLICATE_RESOLVED')"""
    ).fetchone()
    settled_natives = connection.execute(
        """WITH latest AS (
               SELECT l.provider_code, l.provider_match_id, l.disposition
               FROM football.native_latest_mapping_decisions l
               WHERE l.disposition IN ('REVIEW_REQUIRED', 'CONTRADICTORY')
                 AND NOT (l.provider_code = ANY(%s))
           ), obs AS (
               SELECT DISTINCT ON (o.provider_code, o.provider_match_id)
                      o.provider_code, o.provider_match_id, o.canonical_fixture_id
               FROM football.product_provider_fixture_observations o
               JOIN latest l ON l.provider_code = o.provider_code
                            AND l.provider_match_id = o.provider_match_id
               ORDER BY o.provider_code, o.provider_match_id,
                        o.observed_at DESC, o.observation_id DESC
           )
           SELECT count(*)
           FROM obs
           JOIN football.product_fixtures f ON f.fixture_id = obs.canonical_fixture_id
           WHERE f.identity_status = 'VERIFIED'""",
        (suspended,),
    ).fetchone()
    future_and_historical_unbound = connection.execute(
        """WITH latest AS (
               SELECT l.provider_code, l.provider_match_id, l.disposition, l.reason
               FROM football.native_latest_mapping_decisions l
               WHERE l.disposition = 'REVIEW_REQUIRED'
                 AND NOT (l.provider_code = ANY(%s))
                 AND NOT EXISTS (
                     SELECT 1 FROM football.resolution_terminal_cases t
                     WHERE t.case_key = 'fixture:' || l.provider_code || ':' || l.provider_match_id
                 )
           ), obs AS (
               SELECT DISTINCT ON (o.provider_code, o.provider_match_id)
                      o.provider_code, o.provider_match_id, o.canonical_fixture_id, o.kickoff_at
               FROM football.product_provider_fixture_observations o
               JOIN latest l ON l.provider_code = o.provider_code
                            AND l.provider_match_id = o.provider_match_id
               ORDER BY o.provider_code, o.provider_match_id,
                        o.observed_at DESC, o.observation_id DESC
           )
           SELECT count(*)
           FROM latest l
           JOIN obs ON obs.provider_code = l.provider_code
                   AND obs.provider_match_id = l.provider_match_id
           WHERE obs.canonical_fixture_id IS NULL
             AND ((l.reason = 'no exact canonical candidate'
                   AND obs.kickoff_at > statement_timestamp() + interval '14 days')
                  OR obs.kickoff_at < statement_timestamp() - interval '7 days')""",
        (suspended,),
    ).fetchone()
    quarantined_openfootball = connection.execute(
        """SELECT count(*)
           FROM football.product_result_quarantines q
           JOIN football.match_provider_mappings m
             ON m.match_id = q.fixture_id AND m.valid_to IS NULL
           JOIN football.providers p ON p.id = m.provider_id
           WHERE q.released_at IS NULL AND p.code = ANY(%s)""",
        (suspended,),
    ).fetchone()
    return {
        "dry_run": True,
        "suspended_providers_preserved": suspended,
        "quarantined_result_holds_untouched": int(quarantined_openfootball[0])
        if quarantined_openfootball
        else 0,
        "candidates": {
            "synthetic_providers_to_clean": int(synthetic_providers[0])
            if synthetic_providers
            else 0,
            "unresolved_identities_to_admit": int(unresolved_identities[0])
            if unresolved_identities
            else 0,
            "provisional_fixtures_to_requalify": int(provisional_fixtures[0])
            if provisional_fixtures
            else 0,
            "settled_natives_to_reconcile": int(settled_natives[0]) if settled_natives else 0,
            "unbound_future_or_historical_to_dispose": int(future_and_historical_unbound[0])
            if future_and_historical_unbound
            else 0,
        },
    }


def _cleanup_synthetic_providers(connection: Connection[Any]) -> int:
    rows = connection.execute(
        """SELECT p.id FROM football.providers p
           WHERE p.code LIKE 'provider_%%'
             AND NOT EXISTS (
                 SELECT 1 FROM football.source_snapshots s WHERE s.provider_id = p.id
             )
             AND NOT EXISTS (
                 SELECT 1 FROM football.match_provider_mappings m WHERE m.provider_id = p.id
             )
             AND NOT EXISTS (
                 SELECT 1 FROM football.team_provider_mappings t WHERE t.provider_id = p.id
             )
             AND NOT EXISTS (
                 SELECT 1 FROM football.competition_provider_mappings c WHERE c.provider_id = p.id
             )
             AND NOT EXISTS (
                 SELECT 1 FROM football.product_provider_fixture_observations o
                 WHERE o.provider_code = p.code
             )"""
    ).fetchall()
    if not rows:
        return 0
    ids = [r[0] for r in rows]
    connection.execute(
        "DELETE FROM football.provider_admission_decisions WHERE provider_id = ANY(%s::uuid[])",
        (ids,),
    )
    res = connection.execute(
        "DELETE FROM football.providers WHERE id = ANY(%s::uuid[])",
        (ids,),
    )
    connection.commit()
    return int(res.rowcount or 0)


def _should_stop(deadline: float, stop: Callable[[], bool] | None) -> bool:
    return (stop is not None and stop()) or clock.monotonic() >= deadline


def _admit_pending_identities(
    connection: Connection[Any],
    data_root: Path,
    suspended: tuple[str, ...],
    deadline: float | None = None,
    stop: Callable[[], bool] | None = None,
) -> tuple[dict[str, int], bool]:
    providers = [
        r[0]
        for r in connection.execute(
            """SELECT DISTINCT p.code
               FROM football.providers p
               WHERE NOT (p.code = ANY(%s))
                 AND (EXISTS (
                          SELECT 1 FROM football.team_provider_mappings t
                          WHERE t.provider_id = p.id AND t.valid_to IS NULL
                      )
                      OR EXISTS (
                          SELECT 1 FROM football.competition_provider_mappings c
                          WHERE c.provider_id = p.id AND c.valid_to IS NULL
                      ))
               ORDER BY p.code""",
            (list(suspended),),
        ).fetchall()
    ]
    connection.commit()
    admitted: dict[str, int] = {}
    for provider in providers:
        if deadline is not None and _should_stop(deadline, stop):
            return admitted, False
        decisions = admit_provider_mappings(connection, data_root, provider, commit_each=True)
        admitted[provider] = sum(
            1 for d in decisions if d.get("disposition") in {"ORIGIN_ANCHOR", "CROSSWALK"}
        )
    return admitted, True


def _reconcile_settled_natives_batch(
    connection: Connection[Any], suspended: tuple[str, ...], limit: int = BATCH_SIZE
) -> int:
    rows = connection.execute(
        """WITH latest AS (
               SELECT l.provider_code, l.provider_match_id, l.disposition, l.decision_id
               FROM football.native_latest_mapping_decisions l
               WHERE l.disposition = 'REVIEW_REQUIRED'
                 AND NOT (l.provider_code = ANY(%s))
           ), obs AS (
               SELECT DISTINCT ON (o.provider_code, o.provider_match_id)
                      o.provider_code, o.provider_match_id, o.canonical_fixture_id,
                      o.source_snapshot_id, o.observed_at
               FROM football.product_provider_fixture_observations o
               JOIN latest l ON l.provider_code = o.provider_code
                            AND l.provider_match_id = o.provider_match_id
               ORDER BY o.provider_code, o.provider_match_id,
                        o.observed_at DESC, o.observation_id DESC
           )
           SELECT obs.provider_code, obs.provider_match_id, obs.canonical_fixture_id,
                  obs.source_snapshot_id, obs.observed_at, l.decision_id
           FROM obs
           JOIN latest l ON l.provider_code = obs.provider_code
                        AND l.provider_match_id = obs.provider_match_id
           JOIN football.product_fixtures f ON f.fixture_id = obs.canonical_fixture_id
           LEFT JOIN football.fixture_identity_resolutions q
             ON q.member_fixture_id = f.fixture_id AND q.active
            AND q.resolution_status IN (
                'AMBIGUOUS_QUARANTINED', 'IMPOSSIBLE_TEAM_SCHEDULE_QUARANTINED'
            )
           WHERE f.identity_status = 'VERIFIED' AND q.member_fixture_id IS NULL
           LIMIT %s""",
        (list(suspended), limit),
    ).fetchall()
    if not rows:
        return 0
    reconciled = 0
    for provider_code, provider_match_id, fixture_id, snapshot_id, observed_at, prev_id in rows:
        evidence = {
            "rule": "REMEDIATION_BOUND_VERIFIED_V1",
            "supersedes_decision_id": str(prev_id),
        }
        semantic = sha256_json(
            {
                "provider": provider_code,
                "match": provider_match_id,
                "fixture": str(fixture_id),
                "disposition": "AUTO_ACCEPTED",
                "reason": "native observation bound to verified canonical fixture",
                "evidence": evidence,
                "snapshot": str(snapshot_id),
            }
        )
        res = connection.execute(
            """INSERT INTO football.product_provider_mapping_decisions (
                   semantic_sha256, provider_code, provider_match_id,
                   candidate_fixture_id, disposition, reason, evidence,
                   source_snapshot_id, observed_at
               ) VALUES (%s, %s, %s, %s, 'AUTO_ACCEPTED',
                         'native observation bound to verified canonical fixture',
                         %s::jsonb, %s, %s)
               ON CONFLICT (semantic_sha256) DO NOTHING""",
            (
                semantic,
                provider_code,
                provider_match_id,
                fixture_id,
                json.dumps(evidence, sort_keys=True),
                snapshot_id,
                observed_at,
            ),
        )
        reconciled += int(res.rowcount or 0)
    connection.commit()
    return reconciled


def _dispose_unbound_stale_natives_batch(
    connection: Connection[Any], suspended: tuple[str, ...], limit: int = BATCH_SIZE
) -> int:
    rows = connection.execute(
        """WITH latest AS (
               SELECT l.provider_code, l.provider_match_id, l.reason
               FROM football.native_latest_mapping_decisions l
               WHERE l.disposition = 'REVIEW_REQUIRED'
                 AND NOT (l.provider_code = ANY(%s))
                 AND NOT EXISTS (
                     SELECT 1 FROM football.resolution_terminal_cases t
                     WHERE t.case_key = 'fixture:' || l.provider_code || ':' || l.provider_match_id
                 )
           ), obs AS (
               SELECT DISTINCT ON (o.provider_code, o.provider_match_id)
                      o.provider_code, o.provider_match_id, o.canonical_fixture_id, o.kickoff_at
               FROM football.product_provider_fixture_observations o
               JOIN latest l ON l.provider_code = o.provider_code
                            AND l.provider_match_id = o.provider_match_id
               ORDER BY o.provider_code, o.provider_match_id,
                        o.observed_at DESC, o.observation_id DESC
           )
           SELECT l.provider_code, l.provider_match_id, l.reason, obs.kickoff_at
           FROM latest l
           JOIN obs ON obs.provider_code = l.provider_code
                   AND obs.provider_match_id = l.provider_match_id
           WHERE obs.canonical_fixture_id IS NULL
             AND ((l.reason = 'no exact canonical candidate'
                   AND obs.kickoff_at > statement_timestamp() + interval '14 days')
                  OR obs.kickoff_at < statement_timestamp() - interval '7 days')
           LIMIT %s""",
        (list(suspended), limit),
    ).fetchall()
    if not rows:
        return 0
    disposed = 0
    for provider_code, provider_match_id, reason, kickoff_at in rows:
        case_key = f"fixture:{provider_code}:{provider_match_id}"
        evidence = {
            "reassessments": 1,
            "recovery_paths_tried": ["exact_canonical_match", "schedule_corroboration"],
            "missing_evidence": f"no_canonical_fixture:{reason}",
            "kickoff_at": kickoff_at.isoformat() if kickoff_at else None,
        }
        reconstruction = {
            "subjects": [
                {
                    "kind": "native_observation",
                    "provider_code": provider_code,
                    "provider_match_id": provider_match_id,
                }
            ]
        }
        res = connection.execute(
            """INSERT INTO football.resolution_case_dispositions (
                   case_key, disposition, rule, actor, reason,
                   evidence, evidence_sha256, reconstruction, supersedes
               )
               SELECT %s, 'TERMINAL_IRRECOVERABLE', 'REASSESSMENT_EXHAUSTED_V1', %s, %s,
                      %s::jsonb, %s, %s::jsonb, NULL
               WHERE NOT EXISTS (
                   SELECT 1 FROM football.resolution_terminal_cases t WHERE t.case_key = %s
               )""",
            (
                case_key,
                ACTOR,
                "Unbound observation outside active matching window or without canonical fixture",
                json.dumps(evidence, sort_keys=True),
                sha256_json(evidence),
                json.dumps(reconstruction, sort_keys=True),
                case_key,
            ),
        )
        disposed += int(res.rowcount or 0)
    connection.commit()
    return disposed


def _try_remediation_lock(connection: Connection[Any]) -> bool:
    row = connection.execute(
        "SELECT pg_try_advisory_lock(hashtextextended('resolution-backlog-remediation', 0))"
    ).fetchone()
    connection.commit()
    return bool(row and row[0])


def _release_remediation_lock(connection: Connection[Any]) -> None:
    with contextlib.suppress(Exception):
        connection.rollback()
    with contextlib.suppress(Exception):
        connection.execute(
            "SELECT pg_advisory_unlock(hashtextextended('resolution-backlog-remediation', 0))"
        )
        connection.commit()


def _run_remediation_steps(
    connection: Connection[Any],
    data_root: Path,
    state: dict[str, Any],
    suspended: tuple[str, ...],
    deadline: float,
    stop: Callable[[], bool] | None,
) -> dict[str, Any]:
    if not state.get("synthetic_cleaned") and not _should_stop(deadline, stop):
        state["synthetic_providers_cleaned"] = _cleanup_synthetic_providers(connection)
        state["synthetic_cleaned"] = True

    if not state.get("identities_admitted") and not _should_stop(deadline, stop):
        connection.commit()
        admitted, completed = _admit_pending_identities(
            connection, data_root, suspended, deadline=deadline, stop=stop
        )
        counts = dict(state.get("identities_admitted_counts") or {})
        counts.update(admitted)
        state["identities_admitted_counts"] = counts
        state["identities_admitted"] = completed

    promoted = int(state.get("provisional_promoted", 0))
    while not state.get("provisional_drained") and not _should_stop(deadline, stop):
        ids: list[UUID] = requalify_provisional_unlocked(connection, limit=500, batch_size=50)
        connection.commit()
        promoted += len(ids)
        state["provisional_promoted"] = promoted
        if not ids:
            state["provisional_drained"] = True

    settled = int(state.get("settled_natives_reconciled", 0))
    while not state.get("settled_natives_drained") and not _should_stop(deadline, stop):
        count = _reconcile_settled_natives_batch(connection, suspended, limit=BATCH_SIZE)
        settled += count
        state["settled_natives_reconciled"] = settled
        if count < BATCH_SIZE:
            state["settled_natives_drained"] = True

    disposed = int(state.get("unbound_natives_disposed", 0))
    while not state.get("unbound_natives_drained") and not _should_stop(deadline, stop):
        count = _dispose_unbound_stale_natives_batch(connection, suspended, limit=BATCH_SIZE)
        disposed += count
        state["unbound_natives_disposed"] = disposed
        if count < BATCH_SIZE:
            state["unbound_natives_drained"] = True

    completed = all(
        state.get(flag)
        for flag in (
            "synthetic_cleaned",
            "identities_admitted",
            "provisional_drained",
            "settled_natives_drained",
            "unbound_natives_drained",
        )
    )
    admitted_total = sum(
        int(v)
        for v in (state.get("identities_admitted_counts") or {}).values()
        if isinstance(v, int)
    )
    remediated_total = (
        int(state.get("synthetic_providers_cleaned", 0))
        + admitted_total
        + promoted
        + settled
        + disposed
    )
    remaining_report = dry_run_report(connection)
    remaining_unresolved = int(remaining_report.get("unresolved_identities", 0)) + int(
        remaining_report.get("provisional_fixtures", 0)
    )
    state["completed"] = completed
    state["interrupted"] = not completed
    state["remediated"] = remediated_total
    state["remaining_unresolved"] = remaining_unresolved
    state["failed"] = 0
    state["status"] = "COMPLETED" if completed else "INTERRUPTED"
    state["suspended_providers_preserved"] = list(suspended)
    return state


def run_remediation(
    connection: Connection[Any],
    data_root: Path,
    *,
    dry_run: bool = False,
    time_budget_seconds: float = 300.0,
    progress: dict[str, Any] | None = None,
    stop: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Execute bounded, resumable Resolution Center backlog remediation."""
    if dry_run:
        return dry_run_report(connection)

    if not _try_remediation_lock(connection):
        return {
            "status": "SKIPPED_LOCKED",
            "completed": False,
            "remediated": 0,
            "remaining_unresolved": 0,
            "failed": 0,
            "interrupted": False,
        }

    state = dict(progress or {})
    try:
        deadline = clock.monotonic() + time_budget_seconds
        suspended = _suspended_providers(connection)
        return _run_remediation_steps(connection, data_root, state, suspended, deadline, stop)
    finally:
        _release_remediation_lock(connection)
