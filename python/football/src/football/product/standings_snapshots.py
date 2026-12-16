"""Atomic validation and append-only persistence for historical standings snapshots."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from psycopg import Connection

from football.product.domain import sha256_json

_DEDUP_WINDOW_SECONDS = 6 * 3600


@dataclass(frozen=True, slots=True)
class StandingRowInput:
    """Validated numeric fields for one team row in a standings table."""

    team_id: UUID
    position: int
    played: int
    won: int
    drawn: int
    lost: int
    goals_for: int
    goals_against: int
    goal_difference: int
    points: int
    provider_updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ValidatedStandingTable:
    """A complete, validated standings table ready for snapshot persistence."""

    stage: str
    group_name: str
    rows: tuple[StandingRowInput, ...]
    content_sha256: str
    provider_updated_at: datetime | None


def parse_provider_timestamp(value: object) -> datetime | None:
    """Parse an ISO-8601 provider timestamp to UTC without substituting capture time."""
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _valid_row(row: StandingRowInput) -> bool:
    numeric = (
        row.position,
        row.played,
        row.won,
        row.drawn,
        row.lost,
        row.goals_for,
        row.goals_against,
        row.goal_difference,
        row.points,
    )
    if not all(_is_strict_int(v) for v in numeric):
        return False
    if row.position <= 0 or row.played < 0 or row.won < 0 or row.drawn < 0 or row.lost < 0:
        return False
    if row.goals_for < 0 or row.goals_against < 0 or row.points < 0:
        return False
    if row.won + row.drawn + row.lost != row.played:
        return False
    return row.goals_for - row.goals_against == row.goal_difference


def validate_standing_table(
    stage: str,
    group_name: str,
    rows: Sequence[StandingRowInput],
    *,
    season_label: str,
) -> ValidatedStandingTable | None:
    """Validate that a standings table is complete and internally consistent."""
    if not season_label.strip() or len(rows) < 2:
        return None

    seen_teams: set[UUID] = set()
    seen_positions: set[int] = set()
    max_provider_updated_at: datetime | None = None

    for row in rows:
        if not _valid_row(row):
            return None
        if row.team_id in seen_teams or row.position in seen_positions:
            return None
        seen_teams.add(row.team_id)
        seen_positions.add(row.position)
        if row.provider_updated_at is not None:
            ts = parse_provider_timestamp(row.provider_updated_at)
            if ts is not None and (max_provider_updated_at is None or ts > max_provider_updated_at):
                max_provider_updated_at = ts

    if sorted(seen_positions) != list(range(1, len(rows) + 1)):
        return None

    ordered_rows = tuple(sorted(rows, key=lambda item: (item.position, str(item.team_id))))
    digest = sha256_json(
        [
            [
                str(r.team_id),
                r.position,
                r.played,
                r.won,
                r.drawn,
                r.lost,
                r.goals_for,
                r.goals_against,
                r.goal_difference,
                r.points,
            ]
            for r in ordered_rows
        ]
    )
    return ValidatedStandingTable(
        stage=stage,
        group_name=group_name,
        rows=ordered_rows,
        content_sha256=digest,
        provider_updated_at=max_provider_updated_at,
    )


def persist_standings_snapshot(
    connection: Connection[Any],
    competition_id: UUID,
    season_label: str,
    table: ValidatedStandingTable,
    source_provider_code: str,
    captured_at: datetime,
    *,
    source_snapshot_id: UUID | None = None,
    source_kind: str = "PROVIDER_OBSERVED",
) -> UUID | None:
    """Persist one validated standings table atomically and idempotently."""
    season = season_label.strip()
    if not season or not table.rows:
        return None
    utc_captured = (
        captured_at.astimezone(UTC)
        if captured_at.tzinfo is not None
        else captured_at.replace(tzinfo=UTC)
    )
    with connection.transaction(), connection.cursor() as cursor:
        if source_snapshot_id is not None:
            existing = cursor.execute(
                """
                SELECT snapshot_id
                FROM football.product_standings_snapshots
                WHERE source_snapshot_id = %s
                  AND competition_id = %s
                  AND season_label = %s
                  AND stage = %s
                  AND group_name = %s
                  AND validation_status = 'COMPLETE'
                LIMIT 1
                """,
                (
                    source_snapshot_id,
                    competition_id,
                    season,
                    table.stage,
                    table.group_name,
                ),
            ).fetchone()
            if existing is not None:
                return cast(UUID, existing[0])

        exact = cursor.execute(
            """
            SELECT snapshot_id
            FROM football.product_standings_snapshots
            WHERE competition_id = %s
              AND season_label = %s
              AND stage = %s
              AND group_name = %s
              AND source_provider_code = %s
              AND source_kind = %s
              AND captured_at = %s
              AND content_sha256 = %s
            LIMIT 1
            """,
            (
                competition_id,
                season,
                table.stage,
                table.group_name,
                source_provider_code,
                source_kind,
                utc_captured,
                table.content_sha256,
            ),
        ).fetchone()
        if exact is not None:
            return cast(UUID, exact[0])

        latest = cursor.execute(
            """
            SELECT snapshot_id, captured_at, content_sha256
            FROM football.product_standings_snapshots
            WHERE competition_id = %s
              AND season_label = %s
              AND stage = %s
              AND group_name = %s
              AND source_provider_code = %s
              AND source_kind = %s
              AND validation_status = 'COMPLETE'
            ORDER BY captured_at DESC
            LIMIT 1
            """,
            (
                competition_id,
                season,
                table.stage,
                table.group_name,
                source_provider_code,
                source_kind,
            ),
        ).fetchone()
        if (
            latest is not None
            and latest[2] == table.content_sha256
            and abs((utc_captured - latest[1]).total_seconds()) < _DEDUP_WINDOW_SECONDS
        ):
            return cast(UUID, latest[0])

        inserted = cursor.execute(
            """
            INSERT INTO football.product_standings_snapshots (
                competition_id, season_label, stage, group_name,
                source_provider_code, source_kind, source_snapshot_id,
                captured_at, provider_updated_at, validation_status,
                team_count, content_sha256
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'COMPLETE', %s, %s)
            RETURNING snapshot_id
            """,
            (
                competition_id,
                season,
                table.stage,
                table.group_name,
                source_provider_code,
                source_kind,
                source_snapshot_id,
                utc_captured,
                table.provider_updated_at,
                len(table.rows),
                table.content_sha256,
            ),
        ).fetchone()
        assert inserted is not None
        snapshot_id = cast(UUID, inserted[0])

        cursor.executemany(
            """
            INSERT INTO football.product_standings_snapshot_entries (
                snapshot_id, team_id, position, played, won, drawn, lost,
                goals_for, goals_against, goal_difference, points, provider_updated_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (
                    snapshot_id,
                    row.team_id,
                    row.position,
                    row.played,
                    row.won,
                    row.drawn,
                    row.lost,
                    row.goals_for,
                    row.goals_against,
                    row.goal_difference,
                    row.points,
                    row.provider_updated_at,
                )
                for row in table.rows
            ],
        )
        return snapshot_id
