"""Ingestion of official competition standings from Soccerway."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from psycopg import Connection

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
_FRESHNESS_HOURS = 12


def _has_fresh_observed_snapshot(
    connection: Connection[Any], competition_id: UUID, season_label: str
) -> bool:
    row = connection.execute(
        """
        SELECT 1
        FROM football.product_standings_snapshots
        WHERE competition_id = %s
          AND season_label = %s
          AND source_kind = 'PROVIDER_OBSERVED'
          AND validation_status = 'COMPLETE'
          AND captured_at >= clock_timestamp() - %s
        LIMIT 1
        """,
        (competition_id, season_label, timedelta(hours=_FRESHNESS_HOURS)),
    ).fetchone()
    return row is not None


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


def _sync_one_competition(
    connection: Connection[Any],
    client: SoccerwayClient,
    *,
    comp_id: UUID,
    comp_name: str,
    season_label: str,
    route: str,
    force: bool,
    summary: dict[str, Any],
) -> bool:
    if not force and _has_fresh_observed_snapshot(connection, comp_id, season_label):
        summary["skipped_fresh"] += 1
        return False

    try:
        tables = client.standings(route)
    except (ProviderFetchError, OSError, ValueError) as exc:
        summary["errors"].append(f"{comp_name}: {exc}")
        return False

    if not tables:
        return False

    observed_at = datetime.now(UTC)
    team_index = load_competition_team_index(connection, comp_id)
    distinct_groups = {t.group_name.strip().lower() for t in tables if t.group_name.strip()}
    multi_group = len(distinct_groups) > 1

    persisted_any = False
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
            summary["tables_skipped"] += 1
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
            summary["tables_persisted"] += 1
            persisted_any = True

    if persisted_any:
        summary["competitions_updated"] += 1
    return persisted_any


def sync_soccerway_standings(
    connection: Connection[Any],
    client: SoccerwayClient,
    *,
    competition: str | None = None,
    limit: int = 50,
    force: bool = False,
) -> dict[str, Any]:
    """Fetch and persist Soccerway standings for active competitions."""
    filters = [
        "f.kickoff_at >= clock_timestamp() - interval '7 days'",
        "f.kickoff_at <= clock_timestamp() + interval '14 days'",
        "c.competition_type IN ('LEAGUE', 'CUP')",
        "c.season_label <> ''",
        "c.season_label <> 'Unknown'",
    ]
    params: list[Any] = [SOCCERWAY_PROVIDER, SOCCERWAY_PROVIDER]
    if competition:
        filters.append("(c.name ILIKE %s OR c.competition_id::text = %s)")
        params.extend([f"%{competition}%", competition])

    rows = connection.execute(
        f"""
        SELECT DISTINCT ON (c.competition_id)
            c.competition_id,
            c.name,
            c.season_label,
            split_part(rs.resource_name, ':', 3) AS route
        FROM football.product_competitions c
        JOIN football.product_fixtures f ON f.competition_id = c.competition_id
        JOIN football.competition_provider_mappings cpm
          ON football.product_competition_root(cpm.competition_id) = c.competition_id
        JOIN football.providers p ON p.id = cpm.provider_id
        JOIN football.product_provider_refresh_state rs
          ON rs.provider_code = %s
         AND rs.resource_name LIKE 'competition-route:' || cpm.provider_competition_id || ':%%'
        WHERE p.code = %s
          AND cpm.valid_to IS NULL
          AND {' AND '.join(filters)}
        ORDER BY c.competition_id, c.name
        LIMIT %s
        """,
        [*params, limit],
    ).fetchall()

    summary: dict[str, Any] = {
        "competitions_scanned": len(rows),
        "competitions_updated": 0,
        "tables_persisted": 0,
        "tables_skipped": 0,
        "skipped_fresh": 0,
        "latest_updated": 0,
        "errors": [],
    }
    touched: list[UUID] = []
    for comp_id, comp_name, season_label, route in rows:
        if not isinstance(route, str) or not route:
            continue
        if _sync_one_competition(
            connection,
            client,
            comp_id=cast(UUID, comp_id),
            comp_name=str(comp_name),
            season_label=str(season_label),
            route=route,
            force=force,
            summary=summary,
        ):
            touched.append(cast(UUID, comp_id))

    if touched:
        summary["latest_updated"] = sync_latest_product_standings_from_snapshots(
            connection, touched
        )
    return summary
