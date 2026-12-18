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

import psycopg
from psycopg import Connection

from football.product.domain import sha256_json
from football.product.fixture_requalification import requalify_provisional_unlocked
from football.product.identity_admission import admit_provider_mappings

ACTOR = "system:resolution-remediation"
BATCH_SIZE = 500
MAX_STATEMENT_TIMEOUT_MS = 15_000
MIN_STATEMENT_TIMEOUT_MS = 1_000

_STEP_NAMES = (
    "synthetic_cleaned",
    "identities_admitted",
    "provisional_drained",
    "settled_natives_drained",
    "unbound_natives_drained",
)

_SYNTHETIC_PROVIDER_UNREFERENCED_SQL = """
    p.code LIKE 'provider_%%'
    AND NOT EXISTS (SELECT 1 FROM football.source_snapshots s WHERE s.provider_id = p.id)
    AND NOT EXISTS (SELECT 1 FROM football.match_provider_mappings m WHERE m.provider_id = p.id)
    AND NOT EXISTS (SELECT 1 FROM football.team_provider_mappings t WHERE t.provider_id = p.id)
    AND NOT EXISTS (
        SELECT 1 FROM football.competition_provider_mappings c WHERE c.provider_id = p.id
    )
    AND NOT EXISTS (SELECT 1 FROM football.season_provider_mappings sm WHERE sm.provider_id = p.id)
    AND NOT EXISTS (SELECT 1 FROM football.player_provider_mappings pm WHERE pm.provider_id = p.id)
    AND NOT EXISTS (SELECT 1 FROM football.event_provider_mappings em WHERE em.provider_id = p.id)
    AND NOT EXISTS (
        SELECT 1 FROM football.product_provider_fixture_observations o
        WHERE o.provider_code = p.code
    )
    AND NOT EXISTS (
        SELECT 1 FROM football.provider_admission_decisions pad
        WHERE pad.provider_code = p.code
    )
    AND NOT EXISTS (
        SELECT 1 FROM football.provider_sync_runs psr WHERE psr.provider_id = p.id
    )
    AND NOT EXISTS (
        SELECT 1 FROM football.acquisition_jobs aj WHERE aj.provider_id = p.id
    )
    AND NOT EXISTS (
        SELECT 1 FROM football.product_identity_admissions pia WHERE pia.provider_code = p.code
    )
"""


def _table_exists(connection: Connection[Any], qualified_name: str) -> bool:
    row = connection.execute("SELECT to_regclass(%s) IS NOT NULL", (qualified_name,)).fetchone()
    return bool(row and row[0])


def _set_local_timeout(connection: Connection[Any], deadline: float) -> None:
    remaining_ms = int((deadline - clock.monotonic()) * 1000)
    timeout_ms = max(MIN_STATEMENT_TIMEOUT_MS, min(MAX_STATEMENT_TIMEOUT_MS, remaining_ms))
    connection.execute(f"SET LOCAL statement_timeout = '{timeout_ms}ms'")


def _suspended_providers(connection: Connection[Any]) -> tuple[str, ...]:
    if not _table_exists(connection, "football.provider_admission_current"):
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


def _load_durable_checkpoints(connection: Connection[Any]) -> dict[str, dict[str, Any]]:
    if not _table_exists(connection, "football.resolution_backlog_remediation_state"):
        return {}
    rows = connection.execute(
        """SELECT step_name, cursor_key, processed_count, completed_count,
                  skipped_count, failed_count, last_error
           FROM football.resolution_backlog_remediation_state"""
    ).fetchall()
    connection.commit()
    return {
        row[0]: {
            "cursor_key": row[1],
            "processed_count": int(row[2] or 0),
            "completed_count": int(row[3] or 0),
            "skipped_count": int(row[4] or 0),
            "failed_count": int(row[5] or 0),
            "last_error": row[6],
        }
        for row in rows
    }


def _save_durable_checkpoint(
    connection: Connection[Any],
    step_name: str,
    *,
    cursor_key: str | None,
    completed: bool,
    processed_delta: int = 0,
    completed_delta: int = 0,
    skipped_delta: int = 0,
    failed_delta: int = 0,
    last_error: str | None = None,
) -> None:
    if not _table_exists(connection, "football.resolution_backlog_remediation_state"):
        return
    with connection.transaction():
        connection.execute(
            """INSERT INTO football.resolution_backlog_remediation_state (
                   step_name, cursor_key, last_run_at, last_completed_at,
                   processed_count, completed_count, skipped_count, failed_count,
                   last_error, updated_at
               ) VALUES (
                   %s, %s, clock_timestamp(),
                   CASE WHEN %s THEN clock_timestamp() ELSE NULL END,
                   %s, %s, %s, %s, %s, clock_timestamp()
               )
               ON CONFLICT (step_name) DO UPDATE SET
                   cursor_key = EXCLUDED.cursor_key,
                   last_run_at = clock_timestamp(),
                   last_completed_at = CASE
                       WHEN %s THEN clock_timestamp()
                       ELSE football.resolution_backlog_remediation_state.last_completed_at
                   END,
                   processed_count = (
                       football.resolution_backlog_remediation_state.processed_count + %s
                   ),
                   completed_count = (
                       football.resolution_backlog_remediation_state.completed_count + %s
                   ),
                   skipped_count = (
                       football.resolution_backlog_remediation_state.skipped_count + %s
                   ),
                   failed_count = (
                       football.resolution_backlog_remediation_state.failed_count + %s
                   ),
                   last_error = %s,
                   updated_at = clock_timestamp()""",
            (
                step_name,
                cursor_key,
                completed,
                processed_delta,
                completed_delta,
                skipped_delta,
                failed_delta,
                last_error,
                completed,
                processed_delta,
                completed_delta,
                skipped_delta,
                failed_delta,
                last_error,
            ),
        )


def dry_run_report(connection: Connection[Any]) -> dict[str, Any]:
    """Compute exact population counts per remediation rule without mutating."""
    suspended = list(_suspended_providers(connection))
    synthetic_providers = connection.execute(
        f"""SELECT count(*) FROM football.providers p
            WHERE {_SYNTHETIC_PROVIDER_UNREFERENCED_SQL}"""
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


def _cleanup_synthetic_providers(
    connection: Connection[Any],
    *,
    failures: list[dict[str, Any]] | None = None,
    deadline: float | None = None,
    stop: Callable[[], bool] | None = None,
) -> int:
    with connection.transaction():
        if deadline is not None:
            _set_local_timeout(connection, deadline)
        rows = connection.execute(
            f"""SELECT p.id, p.code FROM football.providers p
                WHERE {_SYNTHETIC_PROVIDER_UNREFERENCED_SQL}
                ORDER BY p.code"""
        ).fetchall()
    if not rows:
        return 0
    cleaned = 0
    for provider_id, provider_code in rows:
        if deadline is not None and _should_stop(deadline, stop):
            break
        try:
            with connection.transaction():
                if deadline is not None:
                    _set_local_timeout(connection, deadline)
                res = connection.execute(
                    "DELETE FROM football.providers WHERE id = %s",
                    (provider_id,),
                )
                cleaned += int(res.rowcount or 0)
        except psycopg.Error as exc:
            if failures is not None:
                failures.append(
                    {
                        "step": "synthetic_cleaned",
                        "entity": str(provider_code),
                        "category": "SYNTHETIC_PROVIDER_DELETE_FAILED",
                        "error": str(exc)[:300],
                    }
                )
    return cleaned


def _should_stop(deadline: float, stop: Callable[[], bool] | None) -> bool:
    return (stop is not None and stop()) or clock.monotonic() >= deadline


def _admit_pending_identities(
    connection: Connection[Any],
    data_root: Path,
    suspended: tuple[str, ...],
    *,
    cursor_key: str | None = None,
    deadline: float | None = None,
    stop: Callable[[], bool] | None = None,
    failures: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, int], bool, str | None]:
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
    ordered = [p for p in providers if cursor_key is None or p > cursor_key]
    if not ordered and cursor_key is not None:
        ordered = providers
    admitted: dict[str, int] = {}
    last_cursor: str | None = cursor_key
    had_failure = False
    for provider in ordered:
        if deadline is not None and _should_stop(deadline, stop):
            return admitted, False, last_cursor
        try:
            decisions = admit_provider_mappings(
                connection,
                data_root,
                provider,
                commit_each=True,
                deadline=deadline,
                stop=stop,
            )
            admitted[provider] = sum(
                1 for d in decisions if d.get("disposition") in {"ORIGIN_ANCHOR", "CROSSWALK"}
            )
            if deadline is not None and _should_stop(deadline, stop):
                return admitted, False, last_cursor
            last_cursor = provider
        except Exception as exc:
            with contextlib.suppress(Exception):
                connection.rollback()
            had_failure = True
            if failures is not None:
                failures.append(
                    {
                        "step": "identities_admitted",
                        "entity": provider,
                        "category": "IDENTITY_ADMISSION_FAILED",
                        "error": str(exc)[:300],
                    }
                )
            last_cursor = provider
    if had_failure:
        return admitted, False, last_cursor
    return admitted, True, None


def _decode_pair_cursor(cursor_key: str | None) -> tuple[str, str] | None:
    if not cursor_key or "\t" not in cursor_key:
        return None
    prov, match_id = cursor_key.split("\t", 1)
    return prov, match_id


def _encode_pair_cursor(provider_code: str, provider_match_id: str) -> str:
    return f"{provider_code}\t{provider_match_id}"


def _reconcile_settled_natives_batch(
    connection: Connection[Any],
    suspended: tuple[str, ...],
    limit: int = BATCH_SIZE,
    *,
    cursor_key: str | None = None,
    deadline: float | None = None,
    failures: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    pair_cursor = _decode_pair_cursor(cursor_key)
    cursor_prov = pair_cursor[0] if pair_cursor else ""
    cursor_match = pair_cursor[1] if pair_cursor else ""
    with connection.transaction():
        if deadline is not None:
            _set_local_timeout(connection, deadline)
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
                 AND (%s = '' OR (obs.provider_code, obs.provider_match_id) > (%s, %s))
               ORDER BY obs.provider_code, obs.provider_match_id
               LIMIT %s""",
            (list(suspended), cursor_prov, cursor_prov, cursor_match, limit),
        ).fetchall()
    if not rows:
        return {
            "fetched": 0,
            "inserted": 0,
            "already_existing": 0,
            "failed": 0,
            "next_cursor": None,
        }

    inserted = 0
    already_existing = 0
    failed = 0
    next_cursor = cursor_key
    for provider_code, provider_match_id, fixture_id, snapshot_id, observed_at, prev_id in rows:
        next_cursor = _encode_pair_cursor(str(provider_code), str(provider_match_id))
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
        try:
            with connection.transaction():
                if deadline is not None:
                    _set_local_timeout(connection, deadline)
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
                count = int(res.rowcount or 0)
                if count > 0:
                    inserted += count
                else:
                    already_existing += 1
        except psycopg.Error as exc:
            failed += 1
            if failures is not None:
                failures.append(
                    {
                        "step": "settled_natives_drained",
                        "entity": f"{provider_code}:{provider_match_id}",
                        "category": "SETTLED_NATIVE_RECONCILE_FAILED",
                        "error": str(exc)[:300],
                    }
                )
    exhausted = len(rows) < limit
    return {
        "fetched": len(rows),
        "inserted": inserted,
        "already_existing": already_existing,
        "failed": failed,
        "next_cursor": None if exhausted else next_cursor,
    }


def _dispose_unbound_stale_natives_batch(
    connection: Connection[Any],
    suspended: tuple[str, ...],
    limit: int = BATCH_SIZE,
    *,
    cursor_key: str | None = None,
    deadline: float | None = None,
    failures: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    pair_cursor = _decode_pair_cursor(cursor_key)
    cursor_prov = pair_cursor[0] if pair_cursor else ""
    cursor_match = pair_cursor[1] if pair_cursor else ""
    with connection.transaction():
        if deadline is not None:
            _set_local_timeout(connection, deadline)
        rows = connection.execute(
            """WITH latest AS (
                   SELECT l.provider_code, l.provider_match_id, l.reason
                   FROM football.native_latest_mapping_decisions l
                   WHERE l.disposition = 'REVIEW_REQUIRED'
                     AND NOT (l.provider_code = ANY(%s))
                     AND NOT EXISTS (
                         SELECT 1 FROM football.resolution_terminal_cases t
                         WHERE t.case_key = (
                             'fixture:' || l.provider_code || ':' || l.provider_match_id
                         )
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
                 AND (%s = '' OR (l.provider_code, l.provider_match_id) > (%s, %s))
               ORDER BY l.provider_code, l.provider_match_id
               LIMIT %s""",
            (list(suspended), cursor_prov, cursor_prov, cursor_match, limit),
        ).fetchall()
    if not rows:
        return {
            "fetched": 0,
            "inserted": 0,
            "already_existing": 0,
            "failed": 0,
            "next_cursor": None,
        }

    inserted = 0
    already_existing = 0
    failed = 0
    next_cursor = cursor_key
    for provider_code, provider_match_id, reason, kickoff_at in rows:
        next_cursor = _encode_pair_cursor(str(provider_code), str(provider_match_id))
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
        try:
            with connection.transaction():
                if deadline is not None:
                    _set_local_timeout(connection, deadline)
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
                        (
                            "Unbound observation outside active matching window "
                            "or without canonical fixture"
                        ),
                        json.dumps(evidence, sort_keys=True),
                        sha256_json(evidence),
                        json.dumps(reconstruction, sort_keys=True),
                        case_key,
                    ),
                )
                count = int(res.rowcount or 0)
                if count > 0:
                    inserted += count
                else:
                    already_existing += 1
        except psycopg.Error as exc:
            failed += 1
            if failures is not None:
                failures.append(
                    {
                        "step": "unbound_natives_drained",
                        "entity": case_key,
                        "category": "UNBOUND_NATIVE_DISPOSE_FAILED",
                        "error": str(exc)[:300],
                    }
                )
    exhausted = len(rows) < limit
    return {
        "fetched": len(rows),
        "inserted": inserted,
        "already_existing": already_existing,
        "failed": failed,
        "next_cursor": None if exhausted else next_cursor,
    }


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


def _step_deadline(overall_deadline: float, remaining_steps: int) -> float:
    now = clock.monotonic()
    remaining = max(0.0, overall_deadline - now)
    slice_seconds = remaining / max(1, remaining_steps)
    return min(overall_deadline, now + slice_seconds)


def _run_cursor_drain_step(
    connection: Connection[Any],
    *,
    step_name: str,
    drained_key: str,
    count_key: str,
    cursor_state_key: str,
    failure_category: str,
    batch_fn: Callable[..., dict[str, Any]],
    state: dict[str, Any],
    checkpoints: dict[str, dict[str, Any]],
    suspended: tuple[str, ...],
    step_deadline: float,
    stop: Callable[[], bool] | None,
    failures: list[dict[str, Any]],
) -> int:
    count = int(state.get(count_key, 0))
    cursor_key = state.get(cursor_state_key) or (checkpoints.get(step_name) or {}).get("cursor_key")
    while not state.get(drained_key) and not _should_stop(step_deadline, stop):
        try:
            batch = batch_fn(
                connection,
                suspended,
                limit=BATCH_SIZE,
                cursor_key=cursor_key,
                deadline=step_deadline,
                failures=failures,
            )
        except psycopg.Error as exc:
            with contextlib.suppress(Exception):
                connection.rollback()
            failures.append(
                {
                    "step": step_name,
                    "entity": cursor_key or "batch",
                    "category": failure_category,
                    "error": str(exc)[:300],
                }
            )
            _save_durable_checkpoint(
                connection,
                step_name,
                cursor_key=cursor_key,
                completed=False,
                failed_delta=1,
                last_error=str(exc)[:300],
            )
            break
        count += int(batch["inserted"])
        state[count_key] = count
        cursor_key = batch["next_cursor"]
        state[cursor_state_key] = cursor_key
        batch_failed = int(batch["failed"])
        exhausted = int(batch["fetched"]) < BATCH_SIZE and batch_failed == 0
        if exhausted:
            state[drained_key] = True
        _save_durable_checkpoint(
            connection,
            step_name,
            cursor_key=cursor_key,
            completed=exhausted,
            processed_delta=int(batch["fetched"]),
            completed_delta=int(batch["inserted"]),
            skipped_delta=int(batch["already_existing"]),
            failed_delta=batch_failed,
            last_error=failures[-1]["error"] if batch_failed > 0 and failures else None,
        )
    return count


def _run_remediation_steps(
    connection: Connection[Any],
    data_root: Path,
    state: dict[str, Any],
    suspended: tuple[str, ...],
    deadline: float,
    stop: Callable[[], bool] | None,
) -> dict[str, Any]:
    checkpoints = _load_durable_checkpoints(connection)
    failures: list[dict[str, Any]] = list(state.get("failures") or [])

    if not state.get("synthetic_cleaned") and not _should_stop(deadline, stop):
        step1_dl = _step_deadline(deadline, 5)
        before_fail = len(failures)
        try:
            cleaned = _cleanup_synthetic_providers(
                connection, failures=failures, deadline=step1_dl, stop=stop
            )
        except psycopg.Error as exc:
            with contextlib.suppress(Exception):
                connection.rollback()
            failures.append(
                {
                    "step": "synthetic_cleaned",
                    "entity": "synthetic_providers",
                    "category": "SYNTHETIC_PROVIDER_QUERY_FAILED",
                    "error": str(exc)[:300],
                }
            )
            cleaned = 0
        state["synthetic_providers_cleaned"] = (
            int(state.get("synthetic_providers_cleaned", 0)) + cleaned
        )
        step1_failed = len(failures) > before_fail
        step1_completed = not step1_failed and not _should_stop(step1_dl, stop)
        if step1_completed:
            state["synthetic_cleaned"] = True
        _save_durable_checkpoint(
            connection,
            "synthetic_cleaned",
            cursor_key=None,
            completed=step1_completed,
            processed_delta=cleaned,
            completed_delta=cleaned,
            failed_delta=len(failures) - before_fail,
            last_error=failures[-1]["error"] if step1_failed else None,
        )

    if not state.get("identities_admitted") and not _should_stop(deadline, stop):
        connection.commit()
        step_dl = _step_deadline(deadline, 4)
        cursor_key = state.get("identities_cursor") or (
            checkpoints.get("identities_admitted") or {}
        ).get("cursor_key")
        before_fail = len(failures)
        admitted, completed, next_cursor = _admit_pending_identities(
            connection,
            data_root,
            suspended,
            cursor_key=cursor_key,
            deadline=step_dl,
            stop=stop,
            failures=failures,
        )
        counts = dict(state.get("identities_admitted_counts") or {})
        counts.update(admitted)
        state["identities_admitted_counts"] = counts
        state["identities_admitted"] = completed
        state["identities_cursor"] = next_cursor
        admitted_delta = sum(admitted.values())
        _save_durable_checkpoint(
            connection,
            "identities_admitted",
            cursor_key=next_cursor,
            completed=completed,
            processed_delta=admitted_delta,
            completed_delta=admitted_delta,
            failed_delta=len(failures) - before_fail,
            last_error=failures[-1]["error"] if len(failures) > before_fail else None,
        )

    promoted = int(state.get("provisional_promoted", 0))
    step3_dl = _step_deadline(deadline, 3)
    while not state.get("provisional_drained") and not _should_stop(step3_dl, stop):
        try:
            ids: list[UUID] = requalify_provisional_unlocked(connection, limit=500, batch_size=50)
            connection.commit()
            promoted += len(ids)
            state["provisional_promoted"] = promoted
            drained = not ids
            if drained:
                state["provisional_drained"] = True
            _save_durable_checkpoint(
                connection,
                "provisional_drained",
                cursor_key=None,
                completed=drained,
                processed_delta=len(ids),
                completed_delta=len(ids),
            )
        except psycopg.Error as exc:
            with contextlib.suppress(Exception):
                connection.rollback()
            failures.append(
                {
                    "step": "provisional_drained",
                    "entity": "provisional_fixtures",
                    "category": "PROVISIONAL_REQUALIFY_FAILED",
                    "error": str(exc)[:300],
                }
            )
            _save_durable_checkpoint(
                connection,
                "provisional_drained",
                cursor_key=None,
                completed=False,
                failed_delta=1,
                last_error=str(exc)[:300],
            )
            break

    settled = _run_cursor_drain_step(
        connection,
        step_name="settled_natives_drained",
        drained_key="settled_natives_drained",
        count_key="settled_natives_reconciled",
        cursor_state_key="settled_natives_cursor",
        failure_category="SETTLED_NATIVE_BATCH_FAILED",
        batch_fn=_reconcile_settled_natives_batch,
        state=state,
        checkpoints=checkpoints,
        suspended=suspended,
        step_deadline=_step_deadline(deadline, 2),
        stop=stop,
        failures=failures,
    )
    disposed = _run_cursor_drain_step(
        connection,
        step_name="unbound_natives_drained",
        drained_key="unbound_natives_drained",
        count_key="unbound_natives_disposed",
        cursor_state_key="unbound_natives_cursor",
        failure_category="UNBOUND_NATIVE_BATCH_FAILED",
        batch_fn=_dispose_unbound_stale_natives_batch,
        state=state,
        checkpoints=checkpoints,
        suspended=suspended,
        step_deadline=deadline,
        stop=stop,
        failures=failures,
    )

    completed = all(state.get(flag) for flag in _STEP_NAMES) and not failures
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
    candidates = remaining_report.get("candidates") or {}
    remaining_unresolved = sum(int(v or 0) for v in candidates.values())
    state["completed"] = completed
    state["interrupted"] = not completed
    state["remediated"] = remediated_total
    state["remaining_unresolved"] = remaining_unresolved
    state["failed"] = len(failures)
    state["failures"] = failures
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
