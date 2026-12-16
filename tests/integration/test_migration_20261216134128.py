"""Club strength observations migration: tables, constraints, and rollback."""

from __future__ import annotations

import hashlib

import psycopg
import pytest

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261216123256"
VERSION = "20261216134128"


def test_club_strength_observations_migration() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as conn:
        _migrate(url, "up-to", VERSION)

        provider = conn.execute(
            "SELECT code FROM football.providers WHERE code = 'statsultra'"
        ).fetchone()
        assert provider == ("statsultra",)

        sha = hashlib.sha256(b"statsultra-test").hexdigest()
        conn.execute(
            """
            INSERT INTO football.club_strength_observations (
                provider_code, observed_date, provider_club_key, club_name,
                league_name, country_name, overall_rating, attack_rating,
                defence_rating, global_rank, raw_payload_sha256
            ) VALUES (
                'statsultra', '2026-12-16', 'barcelona', 'Barcelona',
                'La Liga', 'Spain', 90.8, 91.8, 89.6, 1, %s
            )
            """,
            (sha,),
        )
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                """
                INSERT INTO football.club_strength_observations (
                    provider_code, observed_date, provider_club_key, club_name,
                    league_name, country_name, overall_rating, global_rank,
                    raw_payload_sha256
                ) VALUES (
                    'statsultra', '2026-12-16', 'barcelona', 'Barcelona',
                    'La Liga', 'Spain', 90.8, 1, %s
                )
                """,
                (sha,),
            )

        conn.execute(
            """
            INSERT INTO football.club_strength_sync_runs (
                provider_code, status, observed_date, discovered_club_count,
                imported_count, raw_payload_sha256
            ) VALUES (
                'statsultra', 'SUCCEEDED', '2026-12-16', 526, 526, %s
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
              AND table_name IN ('club_strength_observations', 'club_strength_sync_runs')
            """
        ).fetchall()
        assert tables == []
