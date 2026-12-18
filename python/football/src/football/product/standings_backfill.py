"""Historical standings backfill from archived snapshots and conservative reconstruction."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from psycopg import Connection

from football.identity.resolver import IdentityResolver
from football.product.derived_standings import DERIVED
from football.product.standings_snapshots import (
    CompetitionTeamIndex,
    StandingRowInput,
    allows_latest_standings_promotion,
    load_competition_team_index,
    parse_provider_timestamp,
    persist_standings_snapshot,
    validate_and_persist_standings_snapshot,
    validate_standing_table,
)
from football.product.sync_storage import _normalize_standing_scope
from football.product.sync_support import FALLBACK_PROVIDER_CODE, PROVIDER_CODE, _empty_standing

_STANDINGS_IDENTITY_SEASON = re.compile(r"^standings-\d+-(\d+)$")


def _lookup_competition_id(
    connection: Connection[Any], provider_code: str, provider_competition_id: str
) -> UUID | None:
    row = connection.execute(
        """
        SELECT football.product_competition_root(cpm.competition_id)
        FROM football.competition_provider_mappings cpm
        JOIN football.providers p ON p.id = cpm.provider_id
        WHERE p.code = %s
          AND cpm.provider_competition_id = %s
          AND cpm.valid_to IS NULL
        ORDER BY cpm.first_seen_at
        LIMIT 1
        """,
        (provider_code, provider_competition_id),
    ).fetchone()
    return cast(UUID, row[0]) if row is not None and row[0] is not None else None


def _lookup_team_id(
    connection: Connection[Any], provider_code: str, provider_team_id: str, observed_at: datetime
) -> UUID | None:
    return (
        IdentityResolver(connection)
        .provider_team(provider_code, provider_team_id, at=observed_at)
        .canonical_id
    )


def _parse_api_football_row(
    connection: Connection[Any],
    row: Mapping[str, Any],
    acquired_at: datetime,
    team_index: CompetitionTeamIndex | None = None,
) -> StandingRowInput | None:
    team = row.get("team")
    all_results = row.get("all")
    goals = all_results.get("goals") if isinstance(all_results, Mapping) else None
    if (
        not isinstance(team, Mapping)
        or not isinstance(all_results, Mapping)
        or not isinstance(goals, Mapping)
    ):
        return None
    raw_team_id = team.get("id")
    if not isinstance(raw_team_id, int) or isinstance(raw_team_id, bool):
        return None
    mapped_team_id = _lookup_team_id(connection, PROVIDER_CODE, str(raw_team_id), acquired_at)
    team_id = (
        team_index.resolve(mapped_team_id, (team.get("name"),))
        if team_index is not None
        else mapped_team_id
    )
    if team_id is None:
        return None
    return StandingRowInput(
        team_id=team_id,
        position=row.get("rank"),  # type: ignore[arg-type]
        played=all_results.get("played"),  # type: ignore[arg-type]
        won=all_results.get("win"),  # type: ignore[arg-type]
        drawn=all_results.get("draw"),  # type: ignore[arg-type]
        lost=all_results.get("lose"),  # type: ignore[arg-type]
        goals_for=goals.get("for"),  # type: ignore[arg-type]
        goals_against=goals.get("against"),  # type: ignore[arg-type]
        goal_difference=row.get("goalsDiff"),  # type: ignore[arg-type]
        points=row.get("points"),  # type: ignore[arg-type]
        provider_updated_at=parse_provider_timestamp(row.get("update")),
    )


def _parse_api_football_league(
    connection: Connection[Any],
    league: Mapping[str, Any],
    acquired_at: datetime,
) -> tuple[list[tuple[UUID, str, str, str, list[StandingRowInput]]], int]:
    league_id = league.get("id")
    season_label = str(league.get("season") or "").strip()
    if not isinstance(league_id, int) or isinstance(league_id, bool) or not season_label:
        return [], 1
    competition_id = _lookup_competition_id(connection, PROVIDER_CODE, str(league_id))
    if competition_id is None:
        return [], 1
    groups = league.get("standings")
    if not isinstance(groups, list) or not groups:
        return [], 0
    team_index = load_competition_team_index(
        connection, competition_id, provider_code=PROVIDER_CODE
    )
    multi_group = len(groups) > 1
    grouped: dict[tuple[str, str], list[StandingRowInput]] = {}
    unmapped_scopes: set[tuple[str, str]] = set()
    for group_rows in groups:
        if not isinstance(group_rows, list):
            continue
        for row in group_rows:
            if not isinstance(row, Mapping):
                continue
            stage, group_name = _normalize_standing_scope(
                None, row.get("group"), multi_group=multi_group
            )
            if multi_group and not group_name:
                unmapped_scopes.add((stage, group_name))
                continue
            parsed = _parse_api_football_row(connection, row, acquired_at, team_index)
            if parsed is None:
                unmapped_scopes.add((stage, group_name))
                continue
            grouped.setdefault((stage, group_name), []).append(parsed)
    tables = [
        (competition_id, season_label, stage, group_name, table_rows)
        for (stage, group_name), table_rows in grouped.items()
        if (stage, group_name) not in unmapped_scopes
    ]
    return tables, len(unmapped_scopes)


def _parse_api_football_tables(
    connection: Connection[Any],
    payload: Mapping[str, Any],
    acquired_at: datetime,
) -> tuple[list[tuple[UUID, str, str, str, list[StandingRowInput]]], int]:
    """Return parsed tables and count of tables skipped due to unmapped entities."""
    results: list[tuple[UUID, str, str, str, list[StandingRowInput]]] = []
    skipped_unmapped = 0
    response = payload.get("response")
    if not isinstance(response, list):
        return results, skipped_unmapped
    for envelope in response:
        if not isinstance(envelope, Mapping):
            continue
        league = envelope.get("league")
        if not isinstance(league, Mapping):
            continue
        tables, unmapped = _parse_api_football_league(connection, league, acquired_at)
        results.extend(tables)
        skipped_unmapped += unmapped
    return results, skipped_unmapped


def _football_data_org_season(payload: Mapping[str, Any], source_identity: str) -> str:
    season_obj = payload.get("season")
    if isinstance(season_obj, Mapping) and isinstance(season_obj.get("startDate"), str):
        return str(season_obj["startDate"][:4])
    match = _STANDINGS_IDENTITY_SEASON.match(source_identity)
    return match.group(1) if match is not None else ""


def _parse_football_data_org_entry(
    connection: Connection[Any],
    entry: Mapping[str, Any],
    acquired_at: datetime,
    team_index: CompetitionTeamIndex | None = None,
) -> StandingRowInput | None:
    team = entry.get("team")
    raw_team_id = team.get("id") if isinstance(team, Mapping) else None
    if not isinstance(raw_team_id, int) or isinstance(raw_team_id, bool):
        return None
    mapped_team_id = _lookup_team_id(
        connection, FALLBACK_PROVIDER_CODE, str(raw_team_id), acquired_at
    )
    team_id = (
        team_index.resolve(
            mapped_team_id,
            (
                cast(Mapping[str, Any], team).get("name"),
                cast(Mapping[str, Any], team).get("shortName"),
            ),
        )
        if team_index is not None
        else mapped_team_id
    )
    if team_id is None:
        return None
    return StandingRowInput(
        team_id=team_id,
        position=entry.get("position"),  # type: ignore[arg-type]
        played=entry.get("playedGames"),  # type: ignore[arg-type]
        won=entry.get("won"),  # type: ignore[arg-type]
        drawn=entry.get("draw"),  # type: ignore[arg-type]
        lost=entry.get("lost"),  # type: ignore[arg-type]
        goals_for=entry.get("goalsFor"),  # type: ignore[arg-type]
        goals_against=entry.get("goalsAgainst"),  # type: ignore[arg-type]
        goal_difference=entry.get("goalDifference"),  # type: ignore[arg-type]
        points=entry.get("points"),  # type: ignore[arg-type]
    )


def _parse_football_data_org_tables(
    connection: Connection[Any],
    payload: Mapping[str, Any],
    source_identity: str,
    acquired_at: datetime,
) -> tuple[list[tuple[UUID, str, str, str, list[StandingRowInput]]], int]:
    """Return parsed tables and count of tables skipped due to unmapped entities."""
    competition = payload.get("competition")
    comp_code = competition.get("code") if isinstance(competition, Mapping) else None
    if not isinstance(comp_code, str) or not comp_code.strip():
        return [], 1
    competition_id = _lookup_competition_id(connection, FALLBACK_PROVIDER_CODE, comp_code.strip())
    season_label = _football_data_org_season(payload, source_identity)
    if competition_id is None or not season_label:
        return [], 1
    standings = payload.get("standings")
    if not isinstance(standings, list):
        return [], 0
    team_index = load_competition_team_index(
        connection, competition_id, provider_code=FALLBACK_PROVIDER_CODE
    )

    total_blocks = [
        block for block in standings if isinstance(block, Mapping) and block.get("type") == "TOTAL"
    ]
    distinct_groups = {
        raw_group.strip().lower()
        for block in total_blocks
        if isinstance((raw_group := block.get("group")), str) and raw_group.strip()
    }
    multi_group = len(distinct_groups) > 1
    grouped: dict[tuple[str, str], list[StandingRowInput]] = {}
    unmapped_scopes: set[tuple[str, str]] = set()
    for block in total_blocks:
        stage, group_name = _normalize_standing_scope(
            block.get("stage"), block.get("group"), multi_group=multi_group
        )
        if multi_group and not group_name:
            unmapped_scopes.add((stage, group_name))
            continue
        table = block.get("table")
        if not isinstance(table, list):
            continue
        for entry in table:
            if not isinstance(entry, Mapping):
                continue
            parsed = _parse_football_data_org_entry(connection, entry, acquired_at, team_index)
            if parsed is None:
                unmapped_scopes.add((stage, group_name))
                continue
            grouped.setdefault((stage, group_name), []).append(parsed)
    results = [
        (competition_id, season_label, stage, group_name, table_rows)
        for (stage, group_name), table_rows in grouped.items()
        if (stage, group_name) not in unmapped_scopes
    ]
    return results, len(unmapped_scopes)


def _should_promote_to_latest_standings(
    cursor: Any,
    comp_id: UUID,
    snap_ids: list[UUID],
    newest_captured: datetime,
    target_season: str,
) -> bool:
    """Lock competition row and verify incoming snapshots do not regress latest standings."""
    new_rows = cursor.execute(
        """
        SELECT football.product_team_merge_at(e.team_id, statement_timestamp()) AS team_id,
               e.played
        FROM football.product_standings_snapshot_entries e
        WHERE e.snapshot_id = ANY(%s::uuid[])
        """,
        (snap_ids,),
    ).fetchall()
    new_ids: set[UUID] = set()
    new_played: dict[UUID, int] = {}
    for row in new_rows:
        tid = cast(UUID, row[0])
        new_ids.add(tid)
        if len(row) > 1 and row[1] is not None:
            new_played[tid] = max(new_played.get(tid, 0), int(row[1]))
    return allows_latest_standings_promotion(
        cursor,
        comp_id,
        new_team_ids=new_ids,
        target_season=target_season,
        newest_observed_at=newest_captured,
        new_played_by_team=new_played or None,
    )


def sync_latest_product_standings_from_snapshots(
    connection: Connection[Any],
    competition_ids: Sequence[UUID] | None = None,
) -> int:
    """Refresh football.product_standings from the latest observed snapshot per competition."""
    filter_sql = ""
    params: list[Any] = [DERIVED]
    if competition_ids is not None:
        if not competition_ids:
            return 0
        filter_sql = "AND s.competition_id = ANY(%s::uuid[])"
        params.append(list(competition_ids))

    latest_snaps = connection.execute(
        f"""
        WITH ranked AS (
            SELECT DISTINCT ON (s.competition_id, s.stage, s.group_name)
                   s.snapshot_id,
                   s.competition_id,
                   s.season_label,
                   s.stage,
                   s.group_name,
                   s.source_provider_code,
                   s.captured_at
            FROM football.product_standings_snapshots s
            JOIN football.product_competitions c ON c.competition_id = s.competition_id
            WHERE s.source_kind = 'PROVIDER_OBSERVED'
              AND s.validation_status = 'COMPLETE'
              AND s.source_provider_code <> %s
              AND s.team_count >= 2
              AND (
                  c.season_label = ''
                  OR c.season_label = 'Unknown'
                  OR s.season_label = c.season_label
              )
              {filter_sql}
            ORDER BY s.competition_id, s.stage, s.group_name, s.captured_at DESC, s.snapshot_id DESC
        )
        SELECT snapshot_id, competition_id, season_label, stage, group_name,
               source_provider_code, captured_at
        FROM ranked
        ORDER BY competition_id, stage, group_name
        """,
        params,
    ).fetchall()
    if not latest_snaps:
        return 0

    by_comp: dict[UUID, list[tuple[UUID, str, str, str, str, datetime]]] = {}
    for (
        snap_id,
        comp_id,
        season_label,
        stage,
        group_name,
        provider_code,
        captured_at,
    ) in latest_snaps:
        by_comp.setdefault(cast(UUID, comp_id), []).append(
            (
                cast(UUID, snap_id),
                str(season_label),
                str(stage),
                str(group_name),
                str(provider_code),
                cast(datetime, captured_at),
            )
        )

    updated = 0
    for comp_id, tables in by_comp.items():
        newest_captured = max(row[5] for row in tables)
        snap_ids = [row[0] for row in tables]
        target_season = tables[0][1].strip()
        with connection.transaction(), connection.cursor() as cursor:
            if not _should_promote_to_latest_standings(
                cursor, comp_id, snap_ids, newest_captured, target_season
            ):
                continue
            cursor.execute(
                "DELETE FROM football.product_standings WHERE competition_id = %s",
                (comp_id,),
            )
            cursor.execute(
                """
                WITH merged_entries AS (
                    SELECT s.competition_id,
                           football.product_team_merge_at(
                               e.team_id, statement_timestamp()
                           ) AS team_id,
                           e.position, e.played, e.won, e.drawn, e.lost,
                           e.goals_for, e.goals_against, e.goal_difference, e.points,
                           s.source_provider_code, s.captured_at AS updated_at,
                           s.stage, s.group_name, s.season_label, s.snapshot_id
                    FROM football.product_standings_snapshot_entries e
                    JOIN football.product_standings_snapshots s ON s.snapshot_id = e.snapshot_id
                    WHERE s.snapshot_id = ANY(%s::uuid[])
                ),
                dedup_team AS (
                    SELECT DISTINCT ON (competition_id, team_id)
                        competition_id, team_id, position, played, won, drawn, lost,
                        goals_for, goals_against, goal_difference, points,
                        source_provider_code, updated_at,
                        stage, group_name, season_label, snapshot_id
                    FROM merged_entries
                    ORDER BY competition_id,
                             team_id,
                             updated_at DESC,
                             CASE
                                 WHEN stage IN ('', 'LEAGUE', 'LEAGUE_PHASE', 'GROUP') THEN 0
                                 WHEN stage IN ('CLAUSURA', 'WINNERS STAGE', 'ROUND 2') THEN 1
                                 ELSE 2
                             END ASC,
                             stage ASC,
                             group_name ASC,
                             position ASC,
                             snapshot_id DESC
                ),
                dedup_pos AS (
                    SELECT DISTINCT ON (competition_id, stage, group_name, position)
                        competition_id, team_id, position, played, won, drawn, lost,
                        goals_for, goals_against, goal_difference, points,
                        source_provider_code, updated_at, stage, group_name, season_label
                    FROM dedup_team
                    ORDER BY competition_id, stage, group_name, position,
                             updated_at DESC, snapshot_id DESC
                )
                INSERT INTO football.product_standings (
                    competition_id, team_id, position, played, won, drawn, lost,
                    goals_for, goals_against, goal_difference, points,
                    source_provider_code, updated_at, stage, group_name, season_label
                )
                SELECT
                    competition_id, team_id, position, played, won, drawn, lost,
                    goals_for, goals_against, goal_difference, points,
                    source_provider_code, updated_at, stage, group_name, season_label
                FROM dedup_pos
                ON CONFLICT (competition_id, team_id) DO UPDATE SET
                    position = EXCLUDED.position,
                    played = EXCLUDED.played,
                    won = EXCLUDED.won,
                    drawn = EXCLUDED.drawn,
                    lost = EXCLUDED.lost,
                    goals_for = EXCLUDED.goals_for,
                    goals_against = EXCLUDED.goals_against,
                    goal_difference = EXCLUDED.goal_difference,
                    points = EXCLUDED.points,
                    source_provider_code = EXCLUDED.source_provider_code,
                    updated_at = EXCLUDED.updated_at,
                    stage = EXCLUDED.stage,
                    group_name = EXCLUDED.group_name,
                    season_label = EXCLUDED.season_label
                """,
                (snap_ids,),
            )
            cursor.execute(
                """
                UPDATE football.product_competitions
                SET standings_available = true, updated_at = GREATEST(updated_at, %s)
                WHERE competition_id = %s
                """,
                (newest_captured, comp_id),
            )
        updated += 1
    return updated


def _resolve_archived_payload_path(
    data_root: Path, manifest_path: object, provider_path: object
) -> Path | None:
    for raw_path in (manifest_path, provider_path):
        if isinstance(raw_path, str) and raw_path.strip():
            candidate = data_root / raw_path.strip()
            if candidate.is_file():
                return candidate
    return None


def _replay_one_standings_snapshot(
    connection: Connection[Any],
    data_root: Path,
    row: tuple[Any, ...],
    counts: dict[str, int],
) -> UUID | None:
    (
        source_snapshot_id,
        provider_code,
        source_identity,
        acquired_at,
        manifest_path,
        provider_path,
    ) = row
    file_path = _resolve_archived_payload_path(data_root, manifest_path, provider_path)
    if file_path is None:
        counts["missing_files"] += 1
        return None
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        counts["tables_skipped_incomplete"] += 1
        return None
    if not isinstance(payload, Mapping):
        counts["tables_skipped_incomplete"] += 1
        return None

    if provider_code == PROVIDER_CODE:
        parsed_tables, unmapped = _parse_api_football_tables(connection, payload, acquired_at)
    else:
        parsed_tables, unmapped = _parse_football_data_org_tables(
            connection, payload, str(source_identity), acquired_at
        )
    counts["tables_skipped_unmapped"] += unmapped

    touched_comp: UUID | None = None
    for competition_id, season_label, stage, group_name, table_rows in parsed_tables:
        validated = validate_standing_table(
            stage, group_name, table_rows, season_label=season_label
        )
        if validated is None:
            counts["tables_skipped_incomplete"] += 1
            continue
        persisted_id, check = validate_and_persist_standings_snapshot(
            connection,
            competition_id,
            season_label,
            validated,
            str(provider_code),
            acquired_at,
            source_snapshot_id=cast(UUID, source_snapshot_id),
            source_kind="PROVIDER_OBSERVED",
        )
        if not check.allowed:
            counts["tables_skipped_incomplete"] += 1
        elif persisted_id is not None:
            counts["tables_persisted"] += 1
            touched_comp = competition_id
    return touched_comp


def backfill_standings_from_source_snapshots(
    connection: Connection[Any],
    data_root: Path,
    *,
    limit: int | None = None,
    update_latest: bool = False,
) -> dict[str, int]:
    """Replay archived validated standings payloads into product_standings_snapshots."""
    query = """
        SELECT s.id, p.code, s.source_identity, s.acquired_at, s.manifest_path, r.provider_path
        FROM football.source_snapshots s
        JOIN football.providers p ON p.id = s.provider_id
        LEFT JOIN football.source_resources r ON r.source_snapshot_id = s.id
        WHERE p.code IN (%s, %s)
          AND s.source_identity LIKE 'standings-%%'
          AND s.status = 'validated'
        ORDER BY s.acquired_at ASC, s.id ASC
    """
    params: list[Any] = [PROVIDER_CODE, FALLBACK_PROVIDER_CODE]
    if limit is not None:
        query += " LIMIT %s"
        params.append(limit)

    rows = connection.execute(query, params).fetchall()
    counts = {
        "snapshots_scanned": len(rows),
        "tables_persisted": 0,
        "tables_skipped_incomplete": 0,
        "tables_skipped_unmapped": 0,
        "missing_files": 0,
        "latest_competitions_updated": 0,
    }
    touched_competitions: set[UUID] = set()
    for row in rows:
        comp_id = _replay_one_standings_snapshot(connection, data_root, row, counts)
        if comp_id is not None:
            touched_competitions.add(comp_id)
    if update_latest and touched_competitions:
        counts["latest_competitions_updated"] = sync_latest_product_standings_from_snapshots(
            connection, sorted(touched_competitions)
        )
    return counts


def reconstruct_historical_standings_snapshot(
    connection: Connection[Any],
    competition_id: UUID,
    season_id: UUID,
    season_label: str,
    cutoff_at: datetime,
    *,
    allow_standard_points_rules: bool = False,
) -> UUID | None:
    """Conservatively reconstruct a league standings snapshot at cutoff_at.

    Reconstructed snapshots are tagged with source_kind='RECONSTRUCTED' and
    source_provider_code='matchforge_results'. They are NEVER served as official
    provider positions in attachFixtureStandings and NEVER consumed by
    prediction models.
    """
    if not allow_standard_points_rules or not season_label.strip():
        return None
    utc_cutoff = (
        cutoff_at.astimezone(UTC) if cutoff_at.tzinfo is not None else cutoff_at.replace(tzinfo=UTC)
    )
    comp_row = connection.execute(
        """
        SELECT competition_type
        FROM football.product_competitions
        WHERE competition_id = %s
        """,
        (competition_id,),
    ).fetchone()
    if comp_row is None or str(comp_row[0]).upper() != "LEAGUE":
        return None

    # Refuse reconstruction if any pre-cutoff fixture in this season lacks a clean
    # regulation-time resolution (awarded/abandoned/unresolved past matches).
    incomplete_row = connection.execute(
        """
        SELECT 1
        FROM football.product_fixtures f
        JOIN football.matches m ON m.id = f.fixture_id
        WHERE m.season_id = %s
          AND f.competition_id = %s
          AND f.kickoff_at < %s
          AND (
              f.status IN ('AWARDED', 'ABANDONED', 'LIVE', 'HALF_TIME', 'INTERRUPTED', 'SUSPENDED')
              OR (f.status = 'SCHEDULED' AND f.kickoff_at < %s)
          )
        LIMIT 1
        """,
        (season_id, competition_id, utc_cutoff, utc_cutoff - timedelta(hours=3)),
    ).fetchone()
    if incomplete_row is not None:
        return None

    matches = connection.execute(
        """
        SELECT history.home_team_id, history.away_team_id,
               history.home_goals, history.away_goals
        FROM football.product_eligible_fixture_history_at(
            %s,
            ARRAY(SELECT m.id FROM football.matches m WHERE m.season_id = %s)
        ) history
        WHERE history.competition_id = %s
          AND history.kickoff_at < %s
          AND history.known_at <= %s
        ORDER BY history.kickoff_at, history.fixture_id
        """,
        (utc_cutoff, season_id, competition_id, utc_cutoff, utc_cutoff),
    ).fetchall()
    if not matches:
        return None

    teams = IdentityResolver(connection).teams({t for row in matches for t in row[:2]})
    table: dict[UUID, dict[str, int]] = {}
    for raw_home, raw_away, home_goals, away_goals in matches:
        home_id = teams[raw_home]
        away_id = teams[raw_away]
        home = table.setdefault(home_id, _empty_standing())
        away = table.setdefault(away_id, _empty_standing())
        home["played"] += 1
        away["played"] += 1
        home["goals_for"] += home_goals
        home["goals_against"] += away_goals
        away["goals_for"] += away_goals
        away["goals_against"] += home_goals
        if home_goals > away_goals:
            home["won"] += 1
            home["points"] += 3
            away["lost"] += 1
        elif away_goals > home_goals:
            away["won"] += 1
            away["points"] += 3
            home["lost"] += 1
        else:
            home["drawn"] += 1
            away["drawn"] += 1
            home["points"] += 1
            away["points"] += 1

    ranked = sorted(
        table.items(),
        key=lambda item: (
            -item[1]["points"],
            -(item[1]["goals_for"] - item[1]["goals_against"]),
            -item[1]["goals_for"],
            str(item[0]),
        ),
    )
    rows: Sequence[StandingRowInput] = [
        StandingRowInput(
            team_id=team_id,
            position=position,
            played=stats["played"],
            won=stats["won"],
            drawn=stats["drawn"],
            lost=stats["lost"],
            goals_for=stats["goals_for"],
            goals_against=stats["goals_against"],
            goal_difference=stats["goals_for"] - stats["goals_against"],
            points=stats["points"],
        )
        for position, (team_id, stats) in enumerate(ranked, start=1)
    ]
    validated = validate_standing_table("", "", rows, season_label=season_label)
    if validated is None:
        return None
    return persist_standings_snapshot(
        connection,
        competition_id,
        season_label,
        validated,
        DERIVED,
        utc_cutoff,
        source_kind="RECONSTRUCTED",
    )
