"""Canonical identity consolidation audit migration: table, FK relaxation, and rollback."""

from __future__ import annotations

import uuid

import psycopg

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261218011100"
VERSION = "20261218011212"


def test_canonical_identity_consolidation_audit_migration() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as conn:
        _migrate(url, "up-to", VERSION)

        table_exists = conn.execute(
            "SELECT to_regclass('football.canonical_identity_consolidations') IS NOT NULL"
        ).fetchone()
        assert table_exists == (True,)

        batch_id = uuid.uuid4()
        deleted_id = uuid.uuid4()
        survivor_id = uuid.uuid4()
        conn.execute(
            """
            INSERT INTO football.canonical_identity_consolidations (
                batch_id, entity_type, deleted_canonical_id, surviving_canonical_id,
                reason, evidence, references_transferred, aliases_transferred,
                mappings_transferred, verification_result
            ) VALUES (
                %s, 'TEAM', %s, %s, 'TEST_CONSOLIDATION',
                '{"test": true}'::jsonb, '{"product_fixtures_home": 2}'::jsonb,
                1, 1, '{"verified_zero_remaining": 1}'::jsonb
            )
            """,
            (batch_id, deleted_id, survivor_id),
        )

        # Verify FK constraints on absorbed/retired/redirected columns were dropped
        fks = conn.execute(
            """
            SELECT c.conrelid::regclass::text, a.attname
            FROM pg_constraint c
            JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey)
            WHERE c.contype = 'f'
              AND (
                  (c.conrelid = 'football.product_team_merge_decisions'::regclass
                   AND a.attname IN ('absorbed_team_id', 'survivor_team_id'))
                  OR (c.conrelid = 'football.team_identity_admissions'::regclass
                      AND a.attname IN ('team_id', 'target_team_id'))
                  OR (c.conrelid = 'football.competition_identity_redirects'::regclass
                      AND a.attname = 'competition_id')
                  OR (c.conrelid = 'football.competition_retirements'::regclass
                      AND a.attname = 'competition_id')
                  OR (c.conrelid = 'football.canonical_competition_aliases'::regclass
                      AND a.attname = 'competition_id')
              )
            """
        ).fetchall()
        assert fks == []

        _migrate(url, "down-to", PREVIOUS)
        dropped = conn.execute(
            "SELECT to_regclass('football.canonical_identity_consolidations') IS NULL"
        ).fetchone()
        assert dropped == (True,)
