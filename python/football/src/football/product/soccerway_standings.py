"""Automated, checkpointed standings ingestion and coverage reporting for Soccerway."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from psycopg import Connection
from psycopg import Error as PsycopgError

from football.product.standings_backfill import (
    _lookup_team_id,
    sync_latest_product_standings_from_snapshots,
)
from football.product.standings_snapshots import (
    CompetitionTeamIndex,
    StandingRowInput,
    ValidatedStandingTable,
    load_competition_team_index,
    persist_standings_snapshot,
    validate_standing_table,
)
from football.product.sync_storage import _normalize_standing_scope
from football.providers.base import ProviderFetchError
from football.providers.soccerway import SoccerwayClient, SoccerwayStandingTable

SOCCERWAY_PROVIDER = "soccerway"
_STANDINGS_SYNC_PREFIX = "standings-sync:"
_ACTIVE_REFRESH_INTERVAL = timedelta(hours=6)
_SWEEP_REFRESH_INTERVAL = timedelta(hours=24)
_NO_FEED_RECHECK_INTERVAL = timedelta(days=7)
_BASE_BACKOFF_MINUTES = 15
_MAX_BACKOFF_HOURS = 6
_NO_FEED_ERROR = "NO_STANDINGS_FEED"
_INCOMPLETE_ERROR = "INCOMPLETE_OR_UNMAPPED_TABLE"


def _backoff_interval(failed_requests: int) -> timedelta:
    exponent = max(0, min(failed_requests - 1, 6))
    minutes = min(_MAX_BACKOFF_HOURS * 60, _BASE_BACKOFF_MINUTES * (2**exponent))
    return timedelta(minutes=minutes)


def _record_sync_checkpoint(
    connection: Connection[Any],
    competition_id: UUID,
    *,
    observed_at: datetime,
    next_attempt_at: datetime,
    succeeded: bool,
    error: str | None,
    reset_failures: bool,
) -> None:
    resource_name = f"{_STANDINGS_SYNC_PREFIX}{competition_id}"
    connection.execute(
        """
        INSERT INTO football.product_provider_refresh_state (
            provider_code, resource_name, last_attempt_at, last_success_at,
            next_attempt_at, failed_requests, last_error
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s
        )
        ON CONFLICT (provider_code, resource_name) DO UPDATE SET
            last_attempt_at = EXCLUDED.last_attempt_at,
            last_success_at = CASE
                WHEN EXCLUDED.last_success_at IS NOT NULL THEN EXCLUDED.last_success_at
                ELSE football.product_provider_refresh_state.last_success_at
            END,
            next_attempt_at = EXCLUDED.next_attempt_at,
            failed_requests = CASE
                WHEN %s THEN 0
                ELSE football.product_provider_refresh_state.failed_requests + 1
            END,
            last_error = EXCLUDED.last_error
        """,
        (
            SOCCERWAY_PROVIDER,
            resource_name,
            observed_at,
            observed_at if succeeded else None,
            next_attempt_at,
            0 if reset_failures else 1,
            error,
            reset_failures,
        ),
    )


def _resolve_soccerway_table(
    connection: Connection[Any],
    team_index: CompetitionTeamIndex,
    table: SoccerwayStandingTable,
    *,
    multi_group: bool,
    season_label: str,
    observed_at: datetime,
) -> ValidatedStandingTable | None:
    stage, group_name = _normalize_standing_scope(
        table.stage_name, table.group_name, multi_group=multi_group
    )
    if multi_group and not group_name:
        return None
    row_inputs: list[StandingRowInput] = []
    for row in table.rows:
        mapped_id = _lookup_team_id(
            connection, SOCCERWAY_PROVIDER, row.provider_team_id, observed_at
        )
        team_id = team_index.resolve(mapped_id, (row.team_name,))
        if team_id is None:
            return None
        row_inputs.append(
            StandingRowInput(
                team_id=team_id,
                position=row.position,
                played=row.played,
                won=row.won,
                drawn=row.drawn,
                lost=row.lost,
                goals_for=row.goals_for,
                goals_against=row.goals_against,
                goal_difference=row.goal_difference,
                points=row.points,
            )
        )
    return validate_standing_table(stage, group_name, row_inputs, season_label=season_label)


def _is_not_found_error(exc: Exception) -> bool:
    text = str(exc)
    return "http_status=404" in text or "HTTP Error 404" in text


def _persist_competition_tables(
    connection: Connection[Any],
    comp_id: UUID,
    season_label: str,
    tables: list[SoccerwayStandingTable],
    observed_at: datetime,
    summary: dict[str, Any],
) -> tuple[int, int]:
    team_index = load_competition_team_index(connection, comp_id)
    distinct_groups = {t.group_name.strip().lower() for t in tables if t.group_name.strip()}
    multi_group = len(distinct_groups) > 1
    persisted = 0
    skipped = 0
    for table in tables:
        validated = _resolve_soccerway_table(
            connection,
            team_index,
            table,
            multi_group=multi_group,
            season_label=season_label,
            observed_at=observed_at,
        )
        if validated is None:
            skipped += 1
            continue
        snap_id = persist_standings_snapshot(
            connection,
            comp_id,
            season_label,
            validated,
            SOCCERWAY_PROVIDER,
            table.fetched_at or observed_at,
            source_kind="PROVIDER_OBSERVED",
        )
        if snap_id is not None:
            persisted += 1
    summary["tables_persisted"] += persisted
    summary["tables_skipped"] += skipped
    return persisted, skipped


def _sync_one_competition(
    connection: Connection[Any],
    client: SoccerwayClient,
    *,
    comp_id: UUID,
    comp_name: str,
    season_label: str,
    route: str,
    is_active: bool,
    failed_requests: int,
    summary: dict[str, Any],
) -> bool:
    observed_at = datetime.now(UTC)
    effective_season = (
        season_label if season_label and season_label != "Unknown" else str(observed_at.year)
    )
    try:
        tables = client.standings(route)
    except (ProviderFetchError, OSError, ValueError) as exc:
        if _is_not_found_error(exc):
            with connection.transaction():
                _record_sync_checkpoint(
                    connection,
                    comp_id,
                    observed_at=observed_at,
                    next_attempt_at=observed_at + _NO_FEED_RECHECK_INTERVAL,
                    succeeded=False,
                    error=_NO_FEED_ERROR,
                    reset_failures=True,
                )
            summary["no_standings_feed"] += 1
            return False
        err_msg = (str(exc).splitlines() or [type(exc).__name__])[0][:300]
        summary["errors"].append(f"{comp_name}: {err_msg}")
        summary["transient_failures"] += 1
        with connection.transaction():
            _record_sync_checkpoint(
                connection,
                comp_id,
                observed_at=observed_at,
                next_attempt_at=observed_at + _backoff_interval(failed_requests + 1),
                succeeded=False,
                error=err_msg,
                reset_failures=False,
            )
        return False

    if not tables:
        with connection.transaction():
            _record_sync_checkpoint(
                connection,
                comp_id,
                observed_at=observed_at,
                next_attempt_at=observed_at + _NO_FEED_RECHECK_INTERVAL,
                succeeded=False,
                error=_NO_FEED_ERROR,
                reset_failures=True,
            )
        summary["no_standings_feed"] += 1
        return False

    try:
        with connection.transaction():
            persisted, _ = _persist_competition_tables(
                connection, comp_id, effective_season, tables, observed_at, summary
            )
            if persisted > 0:
                sync_latest_product_standings_from_snapshots(connection, [comp_id])
                next_at = observed_at + (
                    _ACTIVE_REFRESH_INTERVAL if is_active else _SWEEP_REFRESH_INTERVAL
                )
                _record_sync_checkpoint(
                    connection,
                    comp_id,
                    observed_at=observed_at,
                    next_attempt_at=next_at,
                    succeeded=True,
                    error=None,
                    reset_failures=True,
                )
                summary["competitions_updated"] += 1
                summary["latest_updated"] += 1
                return True
            _record_sync_checkpoint(
                connection,
                comp_id,
                observed_at=observed_at,
                next_attempt_at=observed_at + _backoff_interval(failed_requests + 1),
                succeeded=False,
                error=_INCOMPLETE_ERROR,
                reset_failures=False,
            )
            summary["incomplete_or_unmapped"] += 1
            return False
    except PsycopgError as exc:
        err_msg = (str(exc).splitlines() or [type(exc).__name__])[0][:300]
        summary["errors"].append(f"{comp_name} (db): {err_msg}")
        summary["transient_failures"] += 1
        with connection.transaction():
            _record_sync_checkpoint(
                connection,
                comp_id,
                observed_at=observed_at,
                next_attempt_at=observed_at + _backoff_interval(failed_requests + 1),
                succeeded=False,
                error=err_msg,
                reset_failures=False,
            )
        return False


def _query_due_competitions(
    connection: Connection[Any],
    *,
    competition: str | None,
    limit: int | None,
    force: bool,
) -> list[tuple[Any, ...]]:
    filters = ["p.code = %s", "cpm.valid_to IS NULL"]
    params: list[Any] = [
        SOCCERWAY_PROVIDER,
        SOCCERWAY_PROVIDER,
        _STANDINGS_SYNC_PREFIX,
        SOCCERWAY_PROVIDER,
    ]
    if competition:
        filters.append("(c.name ILIKE %s OR c.competition_id::text = %s)")
        params.extend([f"%{competition}%", competition])
    if not force:
        filters.append("(ss.next_attempt_at IS NULL OR ss.next_attempt_at <= clock_timestamp())")

    limit_sql = ""
    if limit is not None:
        limit_sql = "LIMIT %s"
        params.append(limit)

    return connection.execute(
        f"""
        WITH mapped AS (
            SELECT DISTINCT ON (c.competition_id)
                c.competition_id,
                c.name,
                c.season_label,
                split_part(rt.resource_name, ':', 3) AS route,
                ss.last_attempt_at,
                ss.last_success_at,
                COALESCE(ss.failed_requests, 0) AS failed_requests,
                EXISTS (
                    SELECT 1
                    FROM football.product_fixtures f
                    WHERE f.competition_id = c.competition_id
                      AND f.kickoff_at >= clock_timestamp() - interval '7 days'
                      AND f.kickoff_at <= clock_timestamp() + interval '14 days'
                ) AS is_active,
                CASE
                    WHEN ss.last_attempt_at IS NULL THEN 0
                    WHEN EXISTS (
                        SELECT 1
                        FROM football.product_fixtures f
                        WHERE f.competition_id = c.competition_id
                          AND f.status IN ('FINISHED', 'AWARDED')
                          AND f.updated_at > COALESCE(ss.last_success_at, '-infinity'::timestamptz)
                    ) THEN 1
                    WHEN EXISTS (
                        SELECT 1
                        FROM football.product_fixtures f
                        WHERE f.competition_id = c.competition_id
                          AND f.kickoff_at >= clock_timestamp() - interval '7 days'
                          AND f.kickoff_at <= clock_timestamp() + interval '14 days'
                    ) THEN 2
                    ELSE 3
                END AS priority_tier
            FROM football.competition_provider_mappings cpm
            JOIN football.providers p ON p.id = cpm.provider_id
            JOIN football.product_competitions c
              ON c.competition_id = football.product_competition_root(cpm.competition_id)
            JOIN football.product_provider_refresh_state rt
              ON rt.provider_code = %s
             AND rt.resource_name LIKE 'competition-route:' || cpm.provider_competition_id || ':%%'
            LEFT JOIN football.product_provider_refresh_state ss
              ON ss.provider_code = %s
             AND ss.resource_name = %s || c.competition_id::text
            WHERE {' AND '.join(filters)}
            ORDER BY c.competition_id, rt.resource_name
        )
        SELECT competition_id, name, season_label, route, is_active, failed_requests
        FROM mapped
        ORDER BY priority_tier ASC, last_attempt_at ASC NULLS FIRST, name ASC
        {limit_sql}
        """,
        params,
    ).fetchall()


def sync_soccerway_standings(
    connection: Connection[Any],
    client: SoccerwayClient,
    *,
    competition: str | None = None,
    limit: int | None = 50,
    force: bool = False,
    delay_seconds: float = 0.0,
) -> dict[str, Any]:
    """Discover and synchronize Soccerway standings across all eligible mapped competitions."""
    eligible_row = connection.execute(
        """
        SELECT COUNT(DISTINCT football.product_competition_root(cpm.competition_id))
        FROM football.competition_provider_mappings cpm
        JOIN football.providers p ON p.id = cpm.provider_id
        WHERE p.code = %s AND cpm.valid_to IS NULL
        """,
        (SOCCERWAY_PROVIDER,),
    ).fetchone()
    total_eligible = int(eligible_row[0]) if eligible_row is not None else 0

    rows = _query_due_competitions(
        connection, competition=competition, limit=limit, force=force
    )
    summary: dict[str, Any] = {
        "total_eligible_competitions": total_eligible,
        "competitions_attempted": len(rows),
        "competitions_updated": 0,
        "tables_persisted": 0,
        "tables_skipped": 0,
        "no_standings_feed": 0,
        "incomplete_or_unmapped": 0,
        "transient_failures": 0,
        "latest_updated": 0,
        "errors": [],
    }
    for idx, (comp_id, comp_name, season_label, route, is_active, failed_requests) in enumerate(
        rows
    ):
        if idx > 0 and delay_seconds > 0:
            time.sleep(delay_seconds)
        if not isinstance(route, str) or not route:
            continue
        _sync_one_competition(
            connection,
            client,
            comp_id=cast(UUID, comp_id),
            comp_name=str(comp_name),
            season_label=str(season_label),
            route=route,
            is_active=bool(is_active),
            failed_requests=int(failed_requests or 0),
            summary=summary,
        )
    return summary


def standings_coverage_report(connection: Connection[Any]) -> dict[str, Any]:
    """Return a global standings coverage and sync-health report across all mapped competitions."""
    totals = connection.execute(
        """
        WITH mapped AS (
            SELECT DISTINCT
                c.competition_id,
                c.continent,
                EXISTS (
                    SELECT 1
            FROM football.product_provider_refresh_state rt
            WHERE rt.provider_code = %s
              AND rt.resource_name LIKE
                  'competition-route:' || cpm.provider_competition_id || ':%%'
                ) AS has_route,
                EXISTS (
                    SELECT 1
                    FROM football.product_standings_snapshots s
                    WHERE s.competition_id = c.competition_id
                      AND s.source_kind = 'PROVIDER_OBSERVED'
                      AND s.validation_status = 'COMPLETE'
                ) AS has_snapshot,
                EXISTS (
                    SELECT 1
                    FROM football.product_standings_snapshots s
                    WHERE s.competition_id = c.competition_id
                      AND s.source_kind = 'PROVIDER_OBSERVED'
                      AND s.validation_status = 'COMPLETE'
                      AND s.captured_at >= clock_timestamp() - interval '24 hours'
                ) AS fresh_24h,
                ss.last_attempt_at,
                ss.last_error,
                COALESCE(ss.failed_requests, 0) AS failed_requests
            FROM football.competition_provider_mappings cpm
            JOIN football.providers p ON p.id = cpm.provider_id
            JOIN football.product_competitions c
              ON c.competition_id = football.product_competition_root(cpm.competition_id)
            LEFT JOIN football.product_provider_refresh_state ss
              ON ss.provider_code = %s
             AND ss.resource_name = %s || c.competition_id::text
            WHERE p.code = %s AND cpm.valid_to IS NULL
        )
        SELECT
            continent,
            COUNT(*) AS total_mapped,
            COUNT(*) FILTER (WHERE has_route) AS with_route,
            COUNT(*) FILTER (WHERE NOT has_route) AS without_route,
            COUNT(*) FILTER (WHERE has_snapshot) AS with_observed_snapshot,
            COUNT(*) FILTER (WHERE fresh_24h) AS fresh_within_24h,
            COUNT(*) FILTER (WHERE has_snapshot AND NOT fresh_24h) AS stale_over_24h,
            COUNT(*) FILTER (WHERE last_attempt_at IS NULL) AS never_synced,
            COUNT(*) FILTER (WHERE last_error = %s) AS no_standings_feed,
            COUNT(*) FILTER (WHERE last_error = %s) AS incomplete_or_unmapped,
            COUNT(*) FILTER (
                WHERE failed_requests > 0 AND last_error IS DISTINCT FROM %s
            ) AS transient_failures
        FROM mapped
        GROUP BY continent
        ORDER BY total_mapped DESC, continent ASC
        """,
        (
            SOCCERWAY_PROVIDER,
            SOCCERWAY_PROVIDER,
            _STANDINGS_SYNC_PREFIX,
            SOCCERWAY_PROVIDER,
            _NO_FEED_ERROR,
            _INCOMPLETE_ERROR,
            _INCOMPLETE_ERROR,
        ),
    ).fetchall()

    provider_rows = connection.execute(
        """
        SELECT source_provider_code,
               COUNT(DISTINCT competition_id) AS competitions,
               COUNT(*) AS snapshots
        FROM football.product_standings_snapshots
        WHERE source_kind = 'PROVIDER_OBSERVED'
          AND validation_status = 'COMPLETE'
        GROUP BY source_provider_code
        ORDER BY competitions DESC
        """
    ).fetchall()

    by_continent: dict[str, dict[str, int]] = {}
    aggregate = {
        "total_mapped_competitions": 0,
        "with_stored_route": 0,
        "without_stored_route": 0,
        "with_observed_snapshot": 0,
        "fresh_within_24h": 0,
        "stale_over_24h": 0,
        "never_synced": 0,
        "no_standings_feed": 0,
        "incomplete_or_unmapped": 0,
        "transient_failures": 0,
    }
    for (
        continent,
        total_mapped,
        with_route,
        without_route,
        with_snap,
        fresh_24h,
        stale_24h,
        never_synced,
        no_feed,
        incomplete,
        transient,
    ) in totals:
        bucket = {
            "total_mapped": int(total_mapped),
            "with_route": int(with_route),
            "without_route": int(without_route),
            "with_observed_snapshot": int(with_snap),
            "fresh_within_24h": int(fresh_24h),
            "stale_over_24h": int(stale_24h),
            "never_synced": int(never_synced),
            "no_standings_feed": int(no_feed),
            "incomplete_or_unmapped": int(incomplete),
            "transient_failures": int(transient),
        }
        by_continent[str(continent)] = bucket
        aggregate["total_mapped_competitions"] += bucket["total_mapped"]
        aggregate["with_stored_route"] += bucket["with_route"]
        aggregate["without_stored_route"] += bucket["without_route"]
        aggregate["with_observed_snapshot"] += bucket["with_observed_snapshot"]
        aggregate["fresh_within_24h"] += bucket["fresh_within_24h"]
        aggregate["stale_over_24h"] += bucket["stale_over_24h"]
        aggregate["never_synced"] += bucket["never_synced"]
        aggregate["no_standings_feed"] += bucket["no_standings_feed"]
        aggregate["incomplete_or_unmapped"] += bucket["incomplete_or_unmapped"]
        aggregate["transient_failures"] += bucket["transient_failures"]

    return {
        **aggregate,
        "by_continent": by_continent,
        "observed_snapshots_by_provider": {
            str(prov): {"competitions": int(comps), "snapshots": int(snaps)}
            for prov, comps, snaps in provider_rows
        },
    }
