"""Opta Power Rankings migration: physically separate tables, constraints, and rollback."""

from __future__ import annotations

import hashlib

import psycopg
import pytest

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261218010818"
VERSION = "20261218011100"


def test_opta_power_rankings_strength_migration() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as conn:
        _migrate(url, "up-to", VERSION)

        provider = conn.execute(
            "SELECT code FROM football.providers WHERE code = 'opta_power_rankings'"
        ).fetchone()
        assert provider == ("opta_power_rankings",)

        sha = hashlib.sha256(b"opta-test").hexdigest()
        conn.execute(
            """
            INSERT INTO football.opta_men_club_rankings (
                observed_date, contestant_id, opta_id, club_name, global_rank,
                current_rating, raw_payload_sha256
            ) VALUES ('2026-12-17', 'men-1', 178, 'Barcelona', 1, 100.0, %s)
            """,
            (sha,),
        )
        conn.execute(
            """
            INSERT INTO football.opta_women_club_rankings (
                observed_date, contestant_id, opta_id, club_name, global_rank,
                current_rating, raw_payload_sha256
            ) VALUES ('2026-12-17', 'women-1', 9121, 'Barcelona', 1, 100.0, %s)
            """,
            (sha,),
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                """
                INSERT INTO football.opta_women_club_rankings (
                    gender, observed_date, contestant_id, club_name, global_rank,
                    current_rating, raw_payload_sha256
                ) VALUES ('MEN', '2026-12-17', 'bad', 'Invalid', 1, 50.0, %s)
                """,
                (sha,),
            )

        conn.execute(
            """
            INSERT INTO football.opta_men_league_rankings (
                observed_date, league_id, league_name, league_size, global_rank,
                season_average_rating, rating_source, raw_payload_sha256
            ) VALUES ('2026-12-17', 'epl', 'Premier League', 20, 1, 90.0, 'source_reported', %s)
            """,
            (sha,),
        )
        conn.execute(
            """
            INSERT INTO football.opta_women_league_rankings (
                observed_date, league_id, league_name, league_size, global_rank,
                season_average_rating, rating_source, raw_payload_sha256
            ) VALUES ('2026-12-17', 'wsl', 'WSL', 12, 1, 82.0, 'source_reported', %s)
            """,
            (sha,),
        )
        conn.execute(
            """
            INSERT INTO football.opta_men_club_rankings (
                observed_date, contestant_id, opta_id, club_name, global_rank,
                current_rating, raw_payload_sha256
            ) VALUES ('2026-12-17', 'men-unnamed', 179, NULL, 2, 99.0, %s)
            """,
            (sha,),
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                """
                INSERT INTO football.opta_men_club_rankings (
                    observed_date, contestant_id, opta_id, club_name, global_rank,
                    current_rating, raw_payload_sha256
                ) VALUES ('2026-12-17', 'men-blank', 180, '   ', 3, 98.0, %s)
                """,
                (sha,),
            )

        conn.execute(
            """
            INSERT INTO football.opta_power_rankings_sync_runs (
                dataset_scope, gender, status, freshness_status, observed_date,
                retrieved_count, parsed_count, accepted_count, rejected_count,
                rejection_diagnostics, raw_payload_sha256
            ) VALUES (
                'WOMEN_CLUBS', 'WOMEN', 'SUCCEEDED', 'CURRENT', '2026-12-17',
                2567, 2567, 2567, 0, '[]'::jsonb, %s
            )
            """,
            (sha,),
        )

        _migrate(url, "down-to", PREVIOUS)
        tables = conn.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'football'
              AND table_name LIKE 'opta_%'
            """
        ).fetchall()
        assert tables == []
