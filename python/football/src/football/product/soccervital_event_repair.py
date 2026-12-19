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
from datetime import UTC, datetime, timedelta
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

_SAFEGUARD_COUNTS_SQL = """
WITH sv_obs AS MATERIALIZED (
    SELECT resource_observation_id, provider_match_id, canonical_fixture_id
      FROM football.product_provider_resource_observations
     WHERE provider_code = %(provider)s
       AND resource_type = ANY(%(resource_types)s)
),
latest_dec AS MATERIALIZED (
    SELECT DISTINCT ON (provider_match_id) provider_match_id, disposition
      FROM football.product_provider_mapping_decisions
     WHERE provider_code = %(provider)s
     ORDER BY provider_match_id, observed_at DESC
),
multi_links AS (
    SELECT provider_match_id
      FROM sv_obs
     WHERE canonical_fixture_id IS NOT NULL
     GROUP BY provider_match_id
    HAVING count(DISTINCT canonical_fixture_id) > 1
)
SELECT
    count(DISTINCT o.provider_match_id) FILTER (
        WHERE o.canonical_fixture_id IS NOT NULL AND ld.disposition = 'REVIEW_REQUIRED'
    ) AS review_required_linked,
    count(DISTINCT o.provider_match_id) FILTER (
        WHERE o.canonical_fixture_id IS NOT NULL AND ld.disposition IS NULL
    ) AS no_decision_linked,
    (SELECT count(*) FROM multi_links) AS multi_fixture_links,
    count(*) FILTER (
        WHERE o.canonical_fixture_id IS NOT NULL AND pf.fixture_id IS NULL
    ) AS orphan_linked_observations
  FROM sv_obs o
  LEFT JOIN latest_dec ld ON ld.provider_match_id = o.provider_match_id
  LEFT JOIN football.product_fixtures pf ON pf.fixture_id = o.canonical_fixture_id
"""

# Mirrors soccervital_event_health in go/api/internal/app/admin_live_sync.go.
_ADMIN_EVENT_HEALTH_SQL = """
WITH soccervital_events_latest AS MATERIALIZED (
    SELECT DISTINCT ON (r.provider_match_id)
           r.provider_match_id,
           r.canonical_fixture_id,
           r.last_fetched_at,
           CASE WHEN jsonb_typeof(r.payload->'events') = 'array'
                THEN jsonb_array_length(r.payload->'events')
                ELSE 0 END AS event_count
      FROM football.product_provider_resource_observations r
     WHERE r.provider_code = %(provider)s
       AND r.resource_type = 'NORMALIZED_EVENTS'
     ORDER BY r.provider_match_id,
              r.last_fetched_at DESC,
              r.observed_at DESC,
              r.resource_observation_id DESC
), soccervital_active_maps AS MATERIALIZED (
    SELECT m.provider_match_id,
           count(*) AS map_count,
           min(m.match_id::text)::uuid AS match_id
      FROM football.match_provider_mappings m
      JOIN football.providers pr ON pr.id = m.provider_id
     WHERE pr.code = %(provider)s
       AND m.valid_to IS NULL
       AND m.provider_match_id IN (
           SELECT e.provider_match_id FROM soccervital_events_latest e
            WHERE e.canonical_fixture_id IS NULL
       )
     GROUP BY m.provider_match_id
), soccervital_latest_decisions AS MATERIALIZED (
    SELECT DISTINCT ON (m.provider_match_id)
           m.provider_match_id,
           m.disposition
      FROM football.product_provider_mapping_decisions m
     WHERE m.provider_code = %(provider)s
     ORDER BY m.provider_match_id, m.observed_at DESC
), soccervital_event_serving AS MATERIALIZED (
    SELECT e.provider_match_id,
           e.canonical_fixture_id,
           e.event_count,
           w.provider_code AS winning_provider
      FROM soccervital_events_latest e
      LEFT JOIN LATERAL (
          SELECT ur.provider_code
            FROM football.product_uncontested_provider_resources ur
           WHERE ur.canonical_fixture_id = e.canonical_fixture_id
             AND ur.resource_type = 'NORMALIZED_EVENTS'
           ORDER BY (ur.payload->'events' <> '[]'::jsonb) DESC,
                    (ur.provider_code = 'btfscores'),
                    (ur.provider_code = 'soccervital'),
                    (ur.provider_code = 'soccerway'),
                    ur.observed_at DESC,
                    ur.resource_observation_id DESC
           LIMIT 1
      ) w ON e.canonical_fixture_id IS NOT NULL
)
SELECT
    max(e.last_fetched_at) AS last_event_fetch_at,
    count(*) FILTER (WHERE e.event_count > 0)::int AS matches_with_events,
    count(*) FILTER (WHERE e.event_count = 0)::int AS matches_empty,
    COALESCE(sum(e.event_count), 0)::int AS total_events,
    count(*) FILTER (WHERE e.canonical_fixture_id IS NOT NULL)::int AS linked_matches,
    count(*) FILTER (WHERE e.canonical_fixture_id IS NULL)::int AS unlinked_matches,
    count(*) FILTER (
        WHERE e.canonical_fixture_id IS NULL AND d.disposition = 'REVIEW_REQUIRED'
    )::int AS awaiting_review_matches,
    count(*) FILTER (
        WHERE e.canonical_fixture_id IS NULL
          AND d.disposition = 'AUTO_ACCEPTED'
          AND am.map_count = 1
          AND pf.fixture_id IS NOT NULL
    )::int AS awaiting_repair_matches,
    count(*) FILTER (
        WHERE s.canonical_fixture_id IS NOT NULL AND s.winning_provider = 'soccervital'
    )::int AS served_matches,
    count(*) FILTER (
        WHERE s.canonical_fixture_id IS NOT NULL
          AND s.event_count > 0
          AND s.winning_provider IS NOT NULL
          AND s.winning_provider <> 'soccervital'
    )::int AS shadowed_matches
  FROM soccervital_events_latest e
  LEFT JOIN soccervital_active_maps am ON am.provider_match_id = e.provider_match_id
  LEFT JOIN football.product_fixtures pf ON pf.fixture_id = am.match_id
  LEFT JOIN soccervital_latest_decisions d ON d.provider_match_id = e.provider_match_id
  LEFT JOIN soccervital_event_serving s ON s.provider_match_id = e.provider_match_id
"""

_TELEMETRY_RUN_SQL = """
SELECT run_id::text, sync_type, finished_at, summary->'event_telemetry'
  FROM football.product_sync_runs
 WHERE sync_type IN ('SOCCERVITAL_LIVE', 'SOCCERVITAL_SYNC')
   AND status = 'SUCCEEDED'
   AND (%(cutoff)s::timestamptz IS NULL OR finished_at >= %(cutoff)s::timestamptz)
 ORDER BY finished_at DESC
 LIMIT 1
"""

_REQUIRED_TELEMETRY_KEYS = (
    "matches_requested",
    "events_returned",
    "resources_inserted",
    "resources_updated",
)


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


def _safeguard_counts(connection: Any) -> dict[str, int]:
    row = connection.execute(
        _SAFEGUARD_COUNTS_SQL,
        {"provider": PROVIDER, "resource_types": list(EVENT_RESOURCE_TYPES)},
    ).fetchone()
    assert row is not None
    return {
        "review_required_linked": int(row[0]),
        "no_decision_linked": int(row[1]),
        "multi_fixture_links": int(row[2]),
        "orphan_linked_observations": int(row[3]),
    }


def capture_initial_inventory(connection: Any) -> dict[str, Any]:
    """Capture a read-only baseline inventory and safeguard counts before repair."""
    associations = preview_association_repair(connection)
    penalties = preview_penalty_repair(connection)
    safeguards = _safeguard_counts(connection)
    return {
        "associations": associations,
        "penalties": penalties,
        "review_required_linked_before": safeguards["review_required_linked"],
        "no_decision_linked_before": safeguards["no_decision_linked"],
        "multi_fixture_links_before": safeguards["multi_fixture_links"],
    }


def query_admin_event_health(connection: Any) -> dict[str, Any]:
    """Run the exact Live Sync Admin SoccerVital event health aggregation."""
    row = connection.execute(_ADMIN_EVENT_HEALTH_SQL, {"provider": PROVIDER}).fetchone()
    assert row is not None
    last_fetch = row[0]
    return {
        "last_event_fetch_at": (
            last_fetch.astimezone(UTC).isoformat().replace("+00:00", "Z")
            if isinstance(last_fetch, datetime)
            else None
        ),
        "matches_with_events": int(row[1]),
        "matches_empty": int(row[2]),
        "total_events": int(row[3]),
        "linked_matches": int(row[4]),
        "unlinked_matches": int(row[5]),
        "awaiting_review_matches": int(row[6]),
        "awaiting_repair_matches": int(row[7]),
        "served_matches": int(row[8]),
        "shadowed_matches": int(row[9]),
    }


def _check_event_telemetry(
    connection: Any,
    *,
    telemetry_cutoff: datetime | None,
    now: datetime,
    telemetry_grace_minutes: int,
) -> dict[str, Any]:
    row = connection.execute(_TELEMETRY_RUN_SQL, {"cutoff": telemetry_cutoff}).fetchone()
    if row is None:
        if telemetry_cutoff is not None and (now - telemetry_cutoff) < timedelta(
            minutes=telemetry_grace_minutes
        ):
            return {
                "status": "PENDING_TELEMETRY",
                "detail": (
                    f"No SUCCEEDED SoccerVital sync run since "
                    f"{telemetry_cutoff.astimezone(UTC).isoformat()}; waiting within "
                    f"{telemetry_grace_minutes}m grace window."
                ),
            }
        return {
            "status": "FAIL",
            "detail": (
                "No SUCCEEDED SoccerVital sync run found"
                + (
                    f" after {telemetry_cutoff.astimezone(UTC).isoformat()}"
                    if telemetry_cutoff is not None
                    else ""
                )
                + " to verify event_telemetry population."
            ),
        }
    run_id, sync_type, finished_at, telemetry = row
    if not isinstance(telemetry, dict):
        return {
            "status": "FAIL",
            "run_id": run_id,
            "sync_type": sync_type,
            "detail": "Latest SUCCEEDED SoccerVital sync run summary is missing event_telemetry.",
        }
    missing_or_invalid = [
        k
        for k in _REQUIRED_TELEMETRY_KEYS
        if not isinstance(telemetry.get(k), int) or isinstance(telemetry.get(k), bool)
    ]
    if missing_or_invalid:
        return {
            "status": "FAIL",
            "run_id": run_id,
            "sync_type": sync_type,
            "detail": (
                f"event_telemetry is missing integer keys: {', '.join(missing_or_invalid)}."
            ),
        }
    return {
        "status": "PASS",
        "run_id": run_id,
        "sync_type": sync_type,
        "finished_at": (
            finished_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
            if isinstance(finished_at, datetime)
            else None
        ),
        "detail": (
            f"event_telemetry present on {sync_type} run {run_id} "
            f"(requested={telemetry['matches_requested']}, "
            f"returned={telemetry['events_returned']})."
        ),
    }


def verify_post_repair_state(
    connection: Any,
    *,
    initial_inventory: dict[str, Any] | None = None,
    telemetry_cutoff: datetime | None = None,
    now: datetime | None = None,
    telemetry_grace_minutes: int = 20,
) -> dict[str, Any]:
    """Verify all 8 SoccerVital post-repair acceptance conditions."""
    checked_at = (now or datetime.now(UTC)).astimezone(UTC)
    after_assoc = preview_association_repair(connection)
    after_pen = preview_penalty_repair(connection)
    safeguards = _safeguard_counts(connection)
    admin_health = query_admin_event_health(connection)

    initial_assoc = (initial_inventory or {}).get("associations") or {}
    rr_before = int((initial_inventory or {}).get("review_required_linked_before", 0))
    nd_before = int((initial_inventory or {}).get("no_decision_linked_before", 0))
    disagreeing_before = int(initial_assoc.get("disagreeing_existing_associations", 0))

    telemetry_check = _check_event_telemetry(
        connection,
        telemetry_cutoff=telemetry_cutoff,
        now=checked_at,
        telemetry_grace_minutes=telemetry_grace_minutes,
    )

    reconciles = (
        admin_health["awaiting_repair_matches"]
        == after_assoc["eligible_unique_auto_accepted_matches"]
        == 0
        and (admin_health["matches_with_events"] + admin_health["matches_empty"])
        == (admin_health["linked_matches"] + admin_health["unlinked_matches"])
        and admin_health["unlinked_matches"] <= after_assoc["total_candidate_matches"]
        and admin_health["awaiting_review_matches"] <= after_assoc["review_required_preserved"]
        and (admin_health["served_matches"] + admin_health["shadowed_matches"])
        <= admin_health["linked_matches"]
    )

    checks: dict[str, dict[str, Any]] = {
        "eligible_associations_zero": {
            "status": (
                "PASS"
                if (
                    after_assoc["eligible_unique_auto_accepted_matches"] == 0
                    and after_assoc["eligible_observations_to_update"] == 0
                )
                else "FAIL"
            ),
            "eligible_matches": after_assoc["eligible_unique_auto_accepted_matches"],
            "eligible_observations": after_assoc["eligible_observations_to_update"],
        },
        "affected_penalties_zero": {
            "status": "PASS" if after_pen["affected_rows"] == 0 else "FAIL",
            "affected_rows": after_pen["affected_rows"],
        },
        "review_required_preserved": {
            "status": ("PASS" if safeguards["review_required_linked"] <= rr_before else "FAIL"),
            "linked_before": rr_before,
            "linked_after": safeguards["review_required_linked"],
            "unlinked_preserved": after_assoc["review_required_preserved"],
        },
        "no_decision_preserved": {
            "status": ("PASS" if safeguards["no_decision_linked"] <= nd_before else "FAIL"),
            "linked_before": nd_before,
            "linked_after": safeguards["no_decision_linked"],
            "unlinked_preserved": after_assoc["no_decision_preserved"],
        },
        "no_multi_fixture_links": {
            "status": "PASS" if safeguards["multi_fixture_links"] == 0 else "FAIL",
            "multi_fixture_links": safeguards["multi_fixture_links"],
        },
        "observations_correctly_linked": {
            "status": (
                "PASS"
                if (
                    safeguards["orphan_linked_observations"] == 0
                    and after_assoc["disagreeing_existing_associations"] <= disagreeing_before
                )
                else "FAIL"
            ),
            "orphan_linked_observations": safeguards["orphan_linked_observations"],
            "disagreeing_before": disagreeing_before,
            "disagreeing_after": after_assoc["disagreeing_existing_associations"],
        },
        "event_telemetry_populated": telemetry_check,
        "admin_health_reconciles": {
            "status": "PASS" if reconciles else "FAIL",
            "admin_health": admin_health,
        },
    }

    statuses = {c["status"] for c in checks.values()}
    if "FAIL" in statuses:
        overall = "FAIL"
    elif "PENDING_TELEMETRY" in statuses:
        overall = "PENDING_TELEMETRY"
    else:
        overall = "PASS"

    return {
        "status": overall,
        "verified_at": checked_at.isoformat().replace("+00:00", "Z"),
        "checks": checks,
        "associations_after": after_assoc,
        "penalties_after": after_pen,
        "admin_health": admin_health,
        "unresolved_exceptions": {
            "review_required_preserved": after_assoc["review_required_preserved"],
            "no_decision_preserved": after_assoc["no_decision_preserved"],
            "conflicting_multiple_mappings": after_assoc["conflicting_multiple_mappings"],
            "missing_canonical_fixtures": after_assoc["missing_canonical_fixtures"],
            "disagreeing_existing_associations": after_assoc["disagreeing_existing_associations"],
        },
    }


def run_repair(
    connection: Any,
    *,
    apply: bool = False,
    batch_size: int = DEFAULT_BATCH_SIZE,
    scope: str = "all",
    verify: bool = False,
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
    initial = capture_initial_inventory(connection) if verify else None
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
    if verify:
        result["verification"] = verify_post_repair_state(connection, initial_inventory=initial)
    return result
