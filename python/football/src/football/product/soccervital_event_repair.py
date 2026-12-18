"""Governed one-time repair for SoccerVital event associations and penalty flags.

Temporary operational remediation:
- Links unlinked ``EVENTS`` and ``NORMALIZED_EVENTS`` observations when the match has
  a latest ``AUTO_ACCEPTED`` decision, exactly one active ``match_provider_mappings``
  row, and an existing canonical fixture. Preserves ``REVIEW_REQUIRED``, missing
  decisions, conflicting multi-mappings, and any existing non-NULL association.
- Corrects historical ``NORMALIZED_EVENTS`` scored-penalty flags where ``type == 'GOAL'``,
  ``penalty`` is ``False``, and ``player_name`` matches ``_PENALTY_TEXT_RE``. Never
  modifies raw ``EVENTS`` observations or ``source_snapshots``.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from football.product.domain import canonical_json
from football.product.operational_store import relink_provider_resource_observations
from football.providers.soccervital import _PENALTY_TEXT_RE
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks

PROVIDER = "soccervital"
EVENT_RESOURCE_TYPES = ("EVENTS", "NORMALIZED_EVENTS")
DEFAULT_BATCH_SIZE = 25
MAX_BATCH_SIZE = 100

_ASSOCIATION_SUMMARY_SQL = """
WITH sv_obs AS MATERIALIZED (
    SELECT resource_observation_id, provider_match_id, resource_type, canonical_fixture_id
      FROM football.product_provider_resource_observations
     WHERE provider_code = %(provider)s
       AND resource_type = ANY(%(resource_types)s)
),
active_maps AS MATERIALIZED (
    SELECT m.provider_match_id,
           count(*) AS map_count,
           min(m.match_id::text)::uuid AS match_id
      FROM football.match_provider_mappings m
      JOIN football.providers p ON p.id = m.provider_id
     WHERE p.code = %(provider)s
       AND m.valid_to IS NULL
     GROUP BY m.provider_match_id
),
latest_dec AS MATERIALIZED (
    SELECT DISTINCT ON (provider_match_id) provider_match_id, disposition
      FROM football.product_provider_mapping_decisions
     WHERE provider_code = %(provider)s
     ORDER BY provider_match_id, observed_at DESC
)
SELECT
    count(*) FILTER (WHERE o.canonical_fixture_id IS NULL) AS total_candidate_observations,
    count(DISTINCT o.provider_match_id) FILTER (WHERE o.canonical_fixture_id IS NULL)
        AS total_candidate_matches,
    count(DISTINCT o.provider_match_id) FILTER (
        WHERE o.canonical_fixture_id IS NULL
          AND ld.disposition = 'AUTO_ACCEPTED'
          AND am.map_count = 1
          AND pf.fixture_id IS NOT NULL
    ) AS eligible_unique_auto_accepted_matches,
    count(*) FILTER (
        WHERE o.canonical_fixture_id IS NULL
          AND ld.disposition = 'AUTO_ACCEPTED'
          AND am.map_count = 1
          AND pf.fixture_id IS NOT NULL
    ) AS eligible_observations_to_update,
    count(DISTINCT o.provider_match_id) FILTER (
        WHERE o.canonical_fixture_id IS NULL AND am.map_count > 1
    ) AS conflicting_multiple_mappings,
    count(DISTINCT o.provider_match_id) FILTER (
        WHERE o.canonical_fixture_id IS NULL AND am.map_count = 1 AND pf.fixture_id IS NULL
    ) AS missing_canonical_fixtures,
    count(DISTINCT o.provider_match_id) FILTER (
        WHERE o.canonical_fixture_id IS NOT NULL
          AND am.map_count = 1
          AND o.canonical_fixture_id <> am.match_id
    ) AS disagreeing_existing_associations,
    count(DISTINCT o.provider_match_id) FILTER (
        WHERE o.canonical_fixture_id IS NULL AND ld.disposition = 'REVIEW_REQUIRED'
    ) AS review_required_preserved,
    count(DISTINCT o.provider_match_id) FILTER (
        WHERE o.canonical_fixture_id IS NULL AND ld.disposition IS NULL
    ) AS no_decision_preserved
  FROM sv_obs o
  LEFT JOIN active_maps am ON am.provider_match_id = o.provider_match_id
  LEFT JOIN football.product_fixtures pf ON pf.fixture_id = am.match_id
  LEFT JOIN latest_dec ld ON ld.provider_match_id = o.provider_match_id
"""

_ELIGIBLE_BATCH_SQL = """
WITH unlinked_matches AS MATERIALIZED (
    SELECT DISTINCT provider_match_id
      FROM football.product_provider_resource_observations
     WHERE provider_code = %(provider)s
       AND resource_type = ANY(%(resource_types)s)
       AND canonical_fixture_id IS NULL
),
active_maps AS MATERIALIZED (
    SELECT m.provider_match_id,
           count(*) AS map_count,
           min(m.match_id::text)::uuid AS match_id
      FROM football.match_provider_mappings m
      JOIN football.providers p ON p.id = m.provider_id
     WHERE p.code = %(provider)s
       AND m.valid_to IS NULL
     GROUP BY m.provider_match_id
),
latest_dec AS MATERIALIZED (
    SELECT DISTINCT ON (provider_match_id) provider_match_id, disposition
      FROM football.product_provider_mapping_decisions
     WHERE provider_code = %(provider)s
     ORDER BY provider_match_id, observed_at DESC
)
SELECT u.provider_match_id, am.match_id
  FROM unlinked_matches u
  JOIN active_maps am ON am.provider_match_id = u.provider_match_id AND am.map_count = 1
  JOIN football.product_fixtures pf ON pf.fixture_id = am.match_id
  JOIN latest_dec ld ON ld.provider_match_id = u.provider_match_id
                    AND ld.disposition = 'AUTO_ACCEPTED'
 ORDER BY u.provider_match_id
 LIMIT %(limit)s
"""

_PENALTY_CANDIDATES_SQL = """
SELECT DISTINCT r.resource_observation_id,
                r.provider_match_id,
                r.source_checksum,
                r.payload
  FROM football.product_provider_resource_observations r,
       LATERAL jsonb_array_elements(
           CASE WHEN jsonb_typeof(r.payload->'events') = 'array'
                THEN r.payload->'events'
                ELSE '[]'::jsonb END
       ) AS ev
 WHERE r.provider_code = %(provider)s
   AND r.resource_type = 'NORMALIZED_EVENTS'
   AND ev->>'type' = 'GOAL'
   AND COALESCE((ev->>'penalty')::boolean, false) = false
   AND COALESCE((ev->>'own_goal')::boolean, false) = false
   AND COALESCE(ev->>'player_name', '') ~* '\\((?:pen(?:alty)?\\.?|p)\\)'
 ORDER BY r.resource_observation_id
"""


def _validate_batch_size(batch_size: int) -> int:
    if not 1 <= batch_size <= MAX_BATCH_SIZE:
        raise ValueError(f"batch_size must be between 1 and {MAX_BATCH_SIZE}")
    return batch_size


def _semantic_sha256(
    provider_match_id: str,
    payload: dict[str, Any],
    source_checksum: str,
) -> str:
    return hashlib.sha256(
        canonical_json(
            {
                "provider": PROVIDER,
                "match": provider_match_id,
                "resource": "NORMALIZED_EVENTS",
                "payload": payload,
                "source_checksum": source_checksum,
            }
        )
    ).hexdigest()


def _fix_penalty_payload(payload: dict[str, Any]) -> tuple[dict[str, Any], int]:
    events = payload.get("events")
    if not isinstance(events, list):
        return payload, 0
    changed = 0
    fixed_events: list[Any] = []
    for event in events:
        if (
            isinstance(event, dict)
            and event.get("type") == "GOAL"
            and not event.get("penalty", False)
            and not event.get("own_goal", False)
            and isinstance(event.get("player_name"), str)
            and _PENALTY_TEXT_RE.search(event["player_name"]) is not None
        ):
            fixed_events.append({**event, "penalty": True})
            changed += 1
        else:
            fixed_events.append(event)
    if changed == 0:
        return payload, 0
    return {**payload, "events": fixed_events}, changed


def preview_association_repair(connection: Any) -> dict[str, int]:
    """Return a read-only dry-run summary of SoccerVital event association candidates."""
    row = connection.execute(
        _ASSOCIATION_SUMMARY_SQL,
        {"provider": PROVIDER, "resource_types": list(EVENT_RESOURCE_TYPES)},
    ).fetchone()
    assert row is not None
    return {
        "total_candidate_observations": int(row[0]),
        "total_candidate_matches": int(row[1]),
        "eligible_unique_auto_accepted_matches": int(row[2]),
        "eligible_observations_to_update": int(row[3]),
        "conflicting_multiple_mappings": int(row[4]),
        "missing_canonical_fixtures": int(row[5]),
        "disagreeing_existing_associations": int(row[6]),
        "review_required_preserved": int(row[7]),
        "no_decision_preserved": int(row[8]),
    }


def apply_association_repair_batch(
    connection: Any, *, batch_size: int = DEFAULT_BATCH_SIZE
) -> dict[str, Any]:
    """Relink up to ``batch_size`` eligible AUTO_ACCEPTED SoccerVital event matches."""
    limit = _validate_batch_size(batch_size)
    acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
    batch = connection.execute(
        _ELIGIBLE_BATCH_SQL,
        {
            "provider": PROVIDER,
            "resource_types": list(EVENT_RESOURCE_TYPES),
            "limit": limit,
        },
    ).fetchall()
    now = datetime.now(UTC)
    updated_rows = 0
    processed_matches = 0
    for provider_match_id, fixture_id in batch:
        updated_rows += relink_provider_resource_observations(
            connection,
            PROVIDER,
            str(provider_match_id),
            UUID(str(fixture_id)),
            now,
            only_unlinked=True,
        )
        processed_matches += 1
    connection.commit()
    after = preview_association_repair(connection)
    return {
        "processed_matches": processed_matches,
        "updated_rows": updated_rows,
        "remaining_matches": after["eligible_unique_auto_accepted_matches"],
        "dry_run_summary": after,
    }


def preview_penalty_repair(connection: Any) -> dict[str, int]:
    """Return a read-only dry-run summary of historical SoccerVital penalty-goal fixes."""
    rows = connection.execute(
        _PENALTY_CANDIDATES_SQL,
        {"provider": PROVIDER},
    ).fetchall()
    affected_matches: set[str] = set()
    event_instances = 0
    for _obs_id, provider_match_id, _checksum, payload in rows:
        if not isinstance(payload, dict):
            continue
        _, changed = _fix_penalty_payload(payload)
        if changed > 0:
            affected_matches.add(str(provider_match_id))
            event_instances += changed
    return {
        "affected_rows": len(rows),
        "affected_matches": len(affected_matches),
        "event_instances_to_fix": event_instances,
    }


def apply_penalty_repair_batch(
    connection: Any, *, batch_size: int = DEFAULT_BATCH_SIZE
) -> dict[str, Any]:
    """Fix up to ``batch_size`` NORMALIZED_EVENTS rows with misclassified scored penalties."""
    limit = _validate_batch_size(batch_size)
    rows = connection.execute(
        f"{_PENALTY_CANDIDATES_SQL} LIMIT %(limit)s",
        {"provider": PROVIDER, "limit": limit},
    ).fetchall()
    updated_rows = 0
    merged_duplicate_rows = 0
    skipped_referenced = 0
    events_fixed = 0
    unfixable: list[str] = []

    for obs_id, provider_match_id, source_checksum, payload in rows:
        if not isinstance(payload, dict):
            unfixable.append(str(obs_id))
            continue
        fixed_payload, changed = _fix_penalty_payload(payload)
        if changed == 0:
            continue
        new_digest = _semantic_sha256(str(provider_match_id), fixed_payload, str(source_checksum))
        with connection.cursor() as cursor:
            existing = cursor.execute(
                """SELECT resource_observation_id
                     FROM football.product_provider_resource_observations
                    WHERE semantic_sha256 = %s
                      AND resource_observation_id <> %s""",
                (new_digest, obs_id),
            ).fetchone()
            if existing is not None:
                ref = cursor.execute(
                    """SELECT 1 FROM football.fixture_statistic_observations
                        WHERE resource_observation_id = %s LIMIT 1""",
                    (obs_id,),
                ).fetchone()
                if ref is not None:
                    skipped_referenced += 1
                    continue
                cursor.execute(
                    """UPDATE football.product_provider_resource_observations AS target
                          SET last_fetched_at = GREATEST(
                                  target.last_fetched_at, src.last_fetched_at
                              ),
                              canonical_fixture_id = COALESCE(
                                  target.canonical_fixture_id, src.canonical_fixture_id
                              )
                         FROM football.product_provider_resource_observations AS src
                        WHERE target.resource_observation_id = %s
                          AND src.resource_observation_id = %s""",
                    (existing[0], obs_id),
                )
                cursor.execute(
                    """DELETE FROM football.product_provider_resource_observations
                        WHERE resource_observation_id = %s""",
                    (obs_id,),
                )
                merged_duplicate_rows += 1
                events_fixed += changed
                continue
            cursor.execute(
                """UPDATE football.product_provider_resource_observations
                      SET payload = %s,
                          semantic_sha256 = %s
                    WHERE resource_observation_id = %s""",
                (json.dumps(fixed_payload, sort_keys=True), new_digest, obs_id),
            )
            updated_rows += 1
            events_fixed += changed

    connection.commit()
    after = preview_penalty_repair(connection)
    return {
        "processed_rows": len(rows),
        "updated_rows": updated_rows,
        "merged_duplicate_rows": merged_duplicate_rows,
        "skipped_referenced": skipped_referenced,
        "events_fixed": events_fixed,
        "unfixable_ids": unfixable,
        "remaining_rows": after["affected_rows"],
        "dry_run_summary": after,
    }


def run_repair(
    connection: Any,
    *,
    apply: bool = False,
    batch_size: int = DEFAULT_BATCH_SIZE,
    scope: str = "all",
) -> dict[str, Any]:
    """Run dry-run preview or one bounded repair batch for SoccerVital events."""
    if scope not in {"all", "associations", "penalties"}:
        raise ValueError(f"Unsupported repair scope: {scope}")
    result: dict[str, Any] = {
        "operation": "repair-soccervital-events",
        "lifecycle": "TEMPORARY",
        "mode": "apply" if apply else "dry-run",
        "scope": scope,
        "batch_size": batch_size,
    }
    if scope in {"all", "associations"}:
        result["associations"] = (
            apply_association_repair_batch(connection, batch_size=batch_size)
            if apply
            else preview_association_repair(connection)
        )
    if scope in {"all", "penalties"}:
        result["penalties"] = (
            apply_penalty_repair_batch(connection, batch_size=batch_size)
            if apply
            else preview_penalty_repair(connection)
        )
    return result
