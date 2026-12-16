"""Verify append-only historical standings snapshots migration and immutability."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import psycopg
import pytest
from psycopg.errors import CheckViolation, RaiseException, UniqueViolation

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261216200126"
VERSION = "20261216202348"


def _seed_competition_and_teams(conn: psycopg.Connection[object]) -> tuple[str, str, str]:
    comp_id = str(uuid4())
    team_a = str(uuid4())
    team_b = str(uuid4())
    conn.execute("INSERT INTO football.competitions (id) VALUES (%s)", (comp_id,))
    conn.execute(
        """INSERT INTO football.product_competitions (
               competition_id, name, country, continent, competition_type,
               season_label, availability_status, source_roles, updated_at
           ) VALUES (%s, 'Snapshot Test League', 'England', 'Europe', 'LEAGUE', '2026',
                     'NO_STANDINGS', '{}'::jsonb, now())""",
        (comp_id,),
    )
    for team_id, name in ((team_a, "Team A"), (team_b, "Team B")):
        conn.execute("INSERT INTO football.teams (id) VALUES (%s)", (team_id,))
        conn.execute(
            "INSERT INTO football.product_teams (team_id, name, updated_at) VALUES (%s, %s, now())",
            (team_id, name),
        )
    conn.commit()
    return comp_id, team_a, team_b


def test_historical_standings_snapshots_migration() -> None:
    with isolated_database(PREVIOUS) as dsn:
        with psycopg.connect(dsn) as conn:
            comp_id, team_a, team_b = _seed_competition_and_teams(conn)
            conn.execute(
                """INSERT INTO football.product_standings (
                       competition_id, team_id, position, played, won, drawn, lost,
                       goals_for, goals_against, goal_difference, points,
                       source_provider_code, updated_at, stage, group_name, season_label
                   ) VALUES (
                       %s, %s, 1, 1, 1, 0, 0, 2, 0, 2, 3, 'api_football', now(), '', '', '2026'
                   )""",
                (comp_id, team_a),
            )
            conn.commit()

        _migrate(dsn, "up-to", VERSION)

        digest = sha256(b"snapshot-v1").hexdigest()
        captured_at = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
        with psycopg.connect(dsn) as conn:
            # Previous-build writes to football.product_standings continue to work.
            conn.execute(
                """INSERT INTO football.product_standings (
                       competition_id, team_id, position, played, won, drawn, lost,
                       goals_for, goals_against, goal_difference, points,
                       source_provider_code, updated_at
                   ) VALUES (%s, %s, 2, 1, 0, 0, 1, 0, 2, -2, 0, 'api_football', now())
                   ON CONFLICT (competition_id, team_id) DO UPDATE SET
                       position = EXCLUDED.position,
                       updated_at = EXCLUDED.updated_at""",
                (comp_id, team_b),
            )
            conn.commit()

            # Insert a complete snapshot and its entries.
            snap_row = conn.execute(
                """INSERT INTO football.product_standings_snapshots (
                       competition_id, season_label, stage, group_name,
                       source_provider_code, source_kind, captured_at,
                       validation_status, team_count, content_sha256
                   ) VALUES (%s, '2026', '', '', 'api_football', 'PROVIDER_OBSERVED',
                             %s, 'COMPLETE', 2, %s)
                   RETURNING snapshot_id::text""",
                (comp_id, captured_at, digest),
            ).fetchone()
            assert snap_row is not None
            snap_id = snap_row[0]
            conn.execute(
                """INSERT INTO football.product_standings_snapshot_entries (
                       snapshot_id, team_id, position, played, won, drawn, lost,
                       goals_for, goals_against, goal_difference, points
                   ) VALUES
                       (%s, %s, 1, 1, 1, 0, 0, 2, 0, 2, 3),
                       (%s, %s, 2, 1, 0, 0, 1, 0, 2, -2, 0)""",
                (snap_id, team_a, snap_id, team_b),
            )
            conn.commit()

            # Accepted COMPLETE snapshot is immutable.
            with pytest.raises(RaiseException, match="immutable"):
                conn.execute(
                    """UPDATE football.product_standings_snapshots
                       SET team_count = 3
                       WHERE snapshot_id = %s""",
                    (snap_id,),
                )
            conn.rollback()

            # Entries of an accepted COMPLETE snapshot are immutable.
            with pytest.raises(RaiseException, match="immutable"):
                conn.execute(
                    """UPDATE football.product_standings_snapshot_entries
                       SET position = 5
                       WHERE snapshot_id = %s AND team_id = %s""",
                    (snap_id, team_a),
                )
            conn.rollback()

            # Duplicate position within the same snapshot is rejected.
            with pytest.raises(UniqueViolation):
                conn.execute(
                    """INSERT INTO football.product_standings_snapshot_entries (
                           snapshot_id, team_id, position, played, won, drawn, lost,
                           goals_for, goals_against, goal_difference, points
                       ) VALUES (%s, %s, 1, 1, 1, 0, 0, 1, 0, 1, 3)""",
                    (snap_id, str(uuid4())),
                )
            conn.rollback()

            # Invalid source_kind is rejected.
            with pytest.raises(CheckViolation):
                conn.execute(
                    """INSERT INTO football.product_standings_snapshots (
                           competition_id, season_label, stage, group_name,
                           source_provider_code, source_kind, captured_at,
                           validation_status, team_count, content_sha256
                       ) VALUES (%s, '2026', '', '', 'api_football', 'SYNTHETIC',
                                 %s, 'COMPLETE', 2, %s)""",
                    (comp_id, captured_at, digest),
                )
            conn.rollback()

            # Duplicate source_snapshot_id for the same scope is rejected.
            provider_id = str(uuid4())
            source_snap_id = str(uuid4())
            conn.execute(
                """INSERT INTO football.providers (id, code, name, source_type)
                   VALUES (%s, 'snap_test_provider', 'Snap Test', 'manual')
                   ON CONFLICT (code) DO NOTHING""",
                (provider_id,),
            )
            prov_row = conn.execute(
                "SELECT id::text FROM football.providers WHERE code = 'snap_test_provider'"
            ).fetchone()
            assert prov_row is not None
            conn.execute(
                """INSERT INTO football.source_snapshots (
                       id, provider_id, source_identity, source_revision,
                       acquired_at, manifest_path, manifest_sha256, status
                   ) VALUES (%s, %s, 'standings-1-2026', 'rev-1', now(),
                             'raw/snap.json', %s, 'validated')""",
                (source_snap_id, prov_row[0], digest),
            )
            snap_captured = captured_at + timedelta(hours=1)
            conn.execute(
                """INSERT INTO football.product_standings_snapshots (
                       competition_id, season_label, stage, group_name,
                       source_provider_code, source_kind, source_snapshot_id,
                       captured_at, validation_status, team_count, content_sha256
                   ) VALUES (%s, '2026', '', '', 'api_football', 'PROVIDER_OBSERVED',
                             %s, %s, 'COMPLETE', 2, %s)""",
                (comp_id, source_snap_id, snap_captured, digest),
            )
            conn.commit()
            with pytest.raises(UniqueViolation):
                conn.execute(
                    """INSERT INTO football.product_standings_snapshots (
                           competition_id, season_label, stage, group_name,
                           source_provider_code, source_kind, source_snapshot_id,
                           captured_at, validation_status, team_count, content_sha256
                       ) VALUES (%s, '2026', '', '', 'api_football', 'PROVIDER_OBSERVED',
                                 %s, %s, 'COMPLETE', 2, %s)""",
                    (
                        comp_id,
                        source_snap_id,
                        snap_captured + timedelta(minutes=1),
                        sha256(b"snapshot-v2").hexdigest(),
                    ),
                )
            conn.rollback()
