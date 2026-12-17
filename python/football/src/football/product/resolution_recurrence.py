"""Previously Resolved Conflict Recurrence Rate KPI and attribution."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import Connection

ENTITY_TYPES = (
    "team",
    "competition",
    "competition_season",
    "fixture",
    "provider_mapping",
    "external_prediction",
)
DEFAULT_WINDOW_DAYS = 30
MAX_RECENT_RECURRENCES = 50


def _table_exists(connection: Connection[Any], qualified_name: str) -> bool:
    row = connection.execute("SELECT to_regclass(%s) IS NOT NULL", (qualified_name,)).fetchone()
    return bool(row and row[0])


def _dedupe_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str, str]] = set()
    unique: list[dict[str, Any]] = []
    for event in events:
        key = (
            str(event["entity_type"]),
            str(event["canonical_entity_key"]),
            str(event["recreating_event_id"]),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(event)
    return unique


def _iso(value: Any) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _team_recurrences(
    connection: Connection[Any], since: datetime
) -> tuple[int, list[dict[str, Any]]]:
    if not _table_exists(connection, "football.product_team_merge_decisions"):
        return 0, []
    resolved_row = connection.execute(
        """SELECT count(DISTINCT absorbed_team_id)
           FROM football.product_team_merge_decisions
           WHERE disposition = 'MERGED'
             AND NOT EXISTS (
                 SELECT 1 FROM football.product_team_merge_decisions rev
                 WHERE rev.reverses_decision_id = product_team_merge_decisions.decision_id
                   AND rev.disposition = 'REVERSED'
             )""",
    ).fetchone()
    resolved = int(resolved_row[0]) if resolved_row else 0
    rows = connection.execute(
        """SELECT d.decision_id::text, d.absorbed_team_id::text, f.fixture_id::text,
                  f.updated_at,
                  COALESCE(p.code, 'unknown'),
                  COALESCE(p.code || '_sync', 'sync')
           FROM football.product_team_merge_decisions d
           JOIN football.product_fixtures f
             ON (f.home_team_id = d.absorbed_team_id OR f.away_team_id = d.absorbed_team_id)
            AND f.updated_at > d.decided_at
            AND f.updated_at >= %s
           LEFT JOIN football.match_provider_mappings m
             ON m.match_id = f.fixture_id AND m.valid_to IS NULL
           LEFT JOIN football.providers p ON p.id = m.provider_id
           WHERE d.disposition = 'MERGED'
             AND NOT EXISTS (
                 SELECT 1 FROM football.product_team_merge_decisions rev
                 WHERE rev.reverses_decision_id = d.decision_id
                   AND rev.disposition = 'REVERSED'
             )
           ORDER BY f.updated_at DESC
           LIMIT 100""",
        (since,),
    ).fetchall()
    events = [
        {
            "entity_type": "team",
            "canonical_entity_key": absorbed_id,
            "recreating_event_id": fixture_id,
            "provider_code": None if provider == "unknown" else provider,
            "original_resolution_ref": f"team_merge:{decision_id}",
            "recreating_operation": str(write_source),
            "root_cause": "absorbed_team_reused_in_fixture",
            "detected_at": _iso(detected),
        }
        for decision_id, absorbed_id, fixture_id, detected, provider, write_source in rows
    ]
    return resolved, _dedupe_events(events)


def _competition_recurrences(
    connection: Connection[Any], since: datetime
) -> tuple[int, list[dict[str, Any]]]:
    if not _table_exists(connection, "football.competition_identity_redirects"):
        return 0, []
    resolved_row = connection.execute(
        """SELECT count(DISTINCT competition_id)
           FROM football.competition_identity_redirects
           WHERE reversed_at IS NULL""",
    ).fetchone()
    resolved = int(resolved_row[0]) if resolved_row else 0
    rows = connection.execute(
        """SELECT r.redirect_id::text, r.competition_id::text, m.id::text,
                  m.first_seen_at, p.code, m.mapping_method
           FROM football.competition_identity_redirects r
           JOIN football.competition_provider_mappings m
             ON m.competition_id = r.competition_id
            AND m.valid_to IS NULL
            AND m.first_seen_at > r.decided_at
            AND m.first_seen_at >= %s
           JOIN football.providers p ON p.id = m.provider_id
           WHERE r.reversed_at IS NULL
           ORDER BY m.first_seen_at DESC
           LIMIT 100""",
        (since,),
    ).fetchall()
    events = [
        {
            "entity_type": "competition",
            "canonical_entity_key": comp_id,
            "recreating_event_id": mapping_id,
            "provider_code": provider,
            "original_resolution_ref": f"competition_redirect:{redirect_id}",
            "recreating_operation": f"mapping:{method}",
            "root_cause": "retired_competition_received_active_mapping",
            "detected_at": _iso(detected),
        }
        for redirect_id, comp_id, mapping_id, detected, provider, method in rows
    ]
    return resolved, _dedupe_events(events)


def _season_recurrences(
    connection: Connection[Any], since: datetime
) -> tuple[int, list[dict[str, Any]]]:
    if not _table_exists(connection, "football.season_redirects"):
        return 0, []
    resolved_row = connection.execute(
        "SELECT count(DISTINCT source_season_id) FROM football.season_redirects",
    ).fetchone()
    resolved = int(resolved_row[0]) if resolved_row else 0
    rows = connection.execute(
        """SELECT r.source_season_id::text, r.season_key, m.id::text,
                  m.created_at, 'season_sync'
           FROM football.season_redirects r
           JOIN football.matches m
             ON m.season_id = r.source_season_id
            AND m.created_at > r.decided_at
            AND m.created_at >= %s
           ORDER BY m.created_at DESC
           LIMIT 100""",
        (since,),
    ).fetchall()
    events = [
        {
            "entity_type": "competition_season",
            "canonical_entity_key": season_key,
            "recreating_event_id": match_id,
            "provider_code": None,
            "original_resolution_ref": f"season_redirect:{source_id}",
            "recreating_operation": op,
            "root_cause": "redirected_season_reused_in_match",
            "detected_at": _iso(detected),
        }
        for source_id, season_key, match_id, detected, op in rows
    ]
    return resolved, _dedupe_events(events)


def _fixture_recurrences(
    connection: Connection[Any], since: datetime
) -> tuple[int, list[dict[str, Any]]]:
    if not _table_exists(connection, "football.fixture_identity_resolutions"):
        return 0, []
    resolved_row = connection.execute(
        """SELECT count(DISTINCT member_fixture_id)
           FROM football.fixture_identity_resolutions
           WHERE resolution_status = 'DUPLICATE_RESOLVED' AND active""",
    ).fetchone()
    deleted_count = 0
    if _table_exists(connection, "football.deleted_fixtures"):
        del_row = connection.execute(
            "SELECT count(DISTINCT fixture_id) FROM football.deleted_fixtures"
        ).fetchone()
        deleted_count = int(del_row[0]) if del_row else 0
    resolved = (int(resolved_row[0]) if resolved_row else 0) + deleted_count
    rows = connection.execute(
        """SELECT r.member_fixture_id::text, r.representative_fixture_id::text,
                  dup.fixture_id::text, dup.updated_at,
                  p.code, COALESCE(p.code || '_sync', 'sync')
           FROM football.fixture_identity_resolutions r
           JOIN football.product_fixtures canon
             ON canon.fixture_id = r.representative_fixture_id
           JOIN football.product_fixtures dup
             ON dup.competition_id = canon.competition_id
            AND dup.home_team_id = canon.home_team_id
            AND dup.away_team_id = canon.away_team_id
            AND dup.kickoff_at = canon.kickoff_at
            AND dup.fixture_id <> canon.fixture_id
            AND dup.fixture_id <> r.member_fixture_id
            AND dup.updated_at > r.created_at
            AND dup.updated_at >= %s
           LEFT JOIN football.match_provider_mappings m
             ON m.match_id = dup.fixture_id AND m.valid_to IS NULL
           LEFT JOIN football.providers p ON p.id = m.provider_id
           WHERE r.resolution_status = 'DUPLICATE_RESOLVED' AND r.active
             AND NOT EXISTS (
                 SELECT 1 FROM football.fixture_identity_resolutions r2
                 WHERE r2.member_fixture_id = dup.fixture_id
                   AND r2.resolution_status = 'DUPLICATE_RESOLVED'
                   AND r2.active
             )
           ORDER BY dup.updated_at DESC
           LIMIT 100""",
        (since,),
    ).fetchall()
    events = [
        {
            "entity_type": "fixture",
            "canonical_entity_key": canon_id,
            "recreating_event_id": dup_id,
            "provider_code": provider,
            "original_resolution_ref": f"fixture_resolution:{res_id}",
            "recreating_operation": str(write_source),
            "root_cause": "duplicate_fixture_recreated_for_resolved_match",
            "detected_at": _iso(detected),
        }
        for res_id, canon_id, dup_id, detected, provider, write_source in rows
    ]
    return resolved, _dedupe_events(events)


def _mapping_recurrences(
    connection: Connection[Any], since: datetime
) -> tuple[int, list[dict[str, Any]]]:
    if not _table_exists(connection, "football.product_identity_admissions"):
        return 0, []
    resolved_row = connection.execute(
        """SELECT count(DISTINCT (entity_type, mapping_id))
           FROM football.product_identity_admissions
           WHERE disposition IN ('ORIGIN_ANCHOR', 'CROSSWALK')""",
    ).fetchone()
    resolved = int(resolved_row[0]) if resolved_row else 0
    rows = connection.execute(
        """WITH ranked AS (
               SELECT entity_type, mapping_id, disposition, decision_id, decided_at,
                      LAG(disposition) OVER (
                          PARTITION BY entity_type, mapping_id ORDER BY decided_at, decision_id
                      ) AS prev_disposition,
                      LAG(decision_id) OVER (
                          PARTITION BY entity_type, mapping_id ORDER BY decided_at, decision_id
                      ) AS prev_decision_id
               FROM football.product_identity_admissions
           )
           SELECT prev_decision_id::text, entity_type || ':' || mapping_id::text,
                  decision_id::text, decided_at, disposition
           FROM ranked
           WHERE prev_disposition IN ('ORIGIN_ANCHOR', 'CROSSWALK')
             AND disposition IN ('CONTRADICTORY', 'NEEDS_REVIEW', 'BLOCKED')
             AND decided_at >= %s
           ORDER BY decided_at DESC
           LIMIT 100""",
        (since,),
    ).fetchall()
    events = [
        {
            "entity_type": "provider_mapping",
            "canonical_entity_key": key,
            "recreating_event_id": decision_id,
            "provider_code": None,
            "original_resolution_ref": f"admission:{prev_id}",
            "recreating_operation": f"admission_transition:{disp}",
            "root_cause": "resolved_provider_mapping_regressed",
            "detected_at": _iso(detected),
        }
        for prev_id, key, decision_id, detected, disp in rows
    ]
    return resolved, _dedupe_events(events)


def _external_recurrences(
    connection: Connection[Any], since: datetime
) -> tuple[int, list[dict[str, Any]]]:
    if not _table_exists(connection, "football.resolution_case_dispositions"):
        return 0, []
    resolved_row = connection.execute(
        """SELECT count(DISTINCT case_key)
           FROM football.resolution_case_dispositions
           WHERE case_key LIKE 'external:%%'
             AND disposition IN ('TERMINAL_REJECTED', 'TERMINAL_IRRECOVERABLE', 'DELETED')""",
    ).fetchone()
    resolved = int(resolved_row[0]) if resolved_row else 0
    rows = connection.execute(
        """SELECT r.supersedes::text, r.case_key, r.disposition_id::text,
                  r.recorded_at, COALESCE(r.actor, 'system'), COALESCE(r.rule, 'reopened')
           FROM football.resolution_case_dispositions r
           WHERE r.case_key LIKE 'external:%%'
             AND r.disposition = 'REOPENED'
             AND r.recorded_at >= %s
           ORDER BY r.recorded_at DESC
           LIMIT 100""",
        (since,),
    ).fetchall()
    events = [
        {
            "entity_type": "external_prediction",
            "canonical_entity_key": case_key,
            "recreating_event_id": disp_id,
            "provider_code": None,
            "original_resolution_ref": f"disposition:{prev_id or disp_id}",
            "recreating_operation": f"{actor}:{rule}",
            "root_cause": "closed_external_case_reopened",
            "detected_at": _iso(detected),
        }
        for prev_id, case_key, disp_id, detected, actor, rule in rows
    ]
    return resolved, _dedupe_events(events)


def _rate_summary(recurrence_count: int, resolved_count: int) -> dict[str, Any]:
    if resolved_count <= 0:
        return {
            "recurrence_count": recurrence_count,
            "resolved_count": 0,
            "recurrence_rate": None,
            "insufficient_history": True,
        }
    return {
        "recurrence_count": recurrence_count,
        "resolved_count": resolved_count,
        "recurrence_rate": round(recurrence_count / resolved_count, 6),
        "insufficient_history": False,
    }


def recurrence_metrics(
    connection: Connection[Any], *, window_days: int = DEFAULT_WINDOW_DAYS
) -> dict[str, Any]:
    """Compute the Previously Resolved Conflict Recurrence Rate across all 6 entity types."""
    since = datetime.now(UTC) - timedelta(days=max(1, window_days))
    collectors = {
        "team": _team_recurrences,
        "competition": _competition_recurrences,
        "competition_season": _season_recurrences,
        "fixture": _fixture_recurrences,
        "provider_mapping": _mapping_recurrences,
        "external_prediction": _external_recurrences,
    }
    by_entity: dict[str, Any] = {}
    all_events: list[dict[str, Any]] = []
    total_recurrences = 0
    total_resolved = 0
    for entity_type, collector in collectors.items():
        resolved_count, events = collector(connection, since)
        rec_count = len(events)
        by_entity[entity_type] = _rate_summary(rec_count, resolved_count)
        total_recurrences += rec_count
        total_resolved += resolved_count
        all_events.extend(events)
    all_events.sort(key=lambda item: item["detected_at"], reverse=True)
    overall = _rate_summary(total_recurrences, total_resolved)
    overall["target_rate"] = 0.0
    return {
        "window_days": window_days,
        "overall": overall,
        "by_entity_type": by_entity,
        "recent_recurrences": all_events[:MAX_RECENT_RECURRENCES],
    }
