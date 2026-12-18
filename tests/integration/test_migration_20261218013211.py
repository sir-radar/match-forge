"""Verify fixture-day read-path index and product_team_identity_at optimization migration."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg

from tests.integration.provider_control import admit_provider
from tests.integration.test_migration_20261205024733 import _code, _world
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261218010818"
VERSION = "20261218013211"


def test_fixture_day_read_path_indexes_migration() -> None:
    with isolated_database(PREVIOUS) as dsn:
        _migrate(dsn, "up-to", VERSION)

        now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
        with psycopg.connect(dsn) as conn:
            idx_row = conn.execute(
                """SELECT indexname
                   FROM pg_indexes
                   WHERE schemaname = 'football'
                     AND tablename = 'product_provider_fixture_observations'
                     AND indexname = 'product_provider_fixture_serving_obs_idx'"""
            ).fetchone()
            assert idx_row is not None

            conn.execute("SELECT football.authorize_worker_publication()")
            code = _code()
            admit_provider(conn, code)
            world = _world(conn)
            provider_id = conn.execute(
                "SELECT id FROM football.providers WHERE code = %s",
                (code,),
            ).fetchone()[0]
            team_a = world["home"]
            team_b = world["away"]

            mapping_id = uuid4()
            conn.execute(
                """INSERT INTO football.team_provider_mappings (
                       id, team_id, provider_id, provider_team_id,
                       valid_from, mapping_method, mapping_confidence, created_at
                   ) VALUES (%s, %s, %s, %s, %s, 'deterministic', 1.0, %s)""",
                (mapping_id, team_a, provider_id, f"ext-{uuid4().hex[:8]}", now - timedelta(days=1), now - timedelta(days=1)),
            )

            # 1. ORIGIN_ANCHOR at t0 -> returns team_a at t0 and t1.
            t0 = now - timedelta(hours=4)
            t1 = now - timedelta(hours=2)
            t2 = now - timedelta(hours=1)
            conn.execute(
                """INSERT INTO football.product_identity_admissions (
                       decision_id, entity_type, mapping_id, canonical_id,
                       disposition, decided_at, source_observed_at, evidence_sha256
                   ) VALUES (%s, 'team', %s, %s, 'ORIGIN_ANCHOR', %s, %s, %s)""",
                (uuid4(), mapping_id, team_a, t0, t0, f"ev-{uuid4().hex}"),
            )
            # 2. CROSSWALK at t1 -> returns team_b at t1.
            conn.execute(
                """INSERT INTO football.product_identity_admissions (
                       decision_id, entity_type, mapping_id, canonical_id,
                       disposition, decided_at, source_observed_at, evidence_sha256
                   ) VALUES (%s, 'team', %s, %s, 'CROSSWALK', %s, %s, %s)""",
                (uuid4(), mapping_id, team_b, t1, t1, f"ev-{uuid4().hex}"),
            )
            # 3. Non-eligible disposition (QUARANTINED) at t2 -> returns NULL at t2.
            conn.execute(
                """INSERT INTO football.product_identity_admissions (
                       decision_id, entity_type, mapping_id, canonical_id,
                       disposition, decided_at, source_observed_at, evidence_sha256
                   ) VALUES (%s, 'team', %s, %s, 'QUARANTINED', %s, %s, %s)""",
                (uuid4(), mapping_id, team_b, t2, t2, f"ev-{uuid4().hex}"),
            )
            # 4. Future source_observed_at boundary on another mapping -> returns NULL before observed.
            mapping_future = uuid4()
            conn.execute(
                """INSERT INTO football.team_provider_mappings (
                       id, team_id, provider_id, provider_team_id,
                       valid_from, mapping_method, mapping_confidence, created_at
                   ) VALUES (%s, %s, %s, %s, %s, 'deterministic', 1.0, %s)""",
                (mapping_future, team_a, provider_id, f"ext-{uuid4().hex[:8]}", t0, t0),
            )
            conn.execute(
                """INSERT INTO football.product_identity_admissions (
                       decision_id, entity_type, mapping_id, canonical_id,
                       disposition, decided_at, source_observed_at, evidence_sha256
                   ) VALUES (%s, 'team', %s, %s, 'ORIGIN_ANCHOR', %s, %s, %s)""",
                (uuid4(), mapping_future, team_a, t0, t2, f"ev-{uuid4().hex}"),
            )

            at_t0 = conn.execute(
                "SELECT football.product_team_identity_at(%s, %s)",
                (mapping_id, t0),
            ).fetchone()[0]
            at_t1 = conn.execute(
                "SELECT football.product_team_identity_at(%s, %s)",
                (mapping_id, t1),
            ).fetchone()[0]
            at_t2 = conn.execute(
                "SELECT football.product_team_identity_at(%s, %s)",
                (mapping_id, t2),
            ).fetchone()[0]
            future_at_t1 = conn.execute(
                "SELECT football.product_team_identity_at(%s, %s)",
                (mapping_future, t1),
            ).fetchone()[0]
            future_at_t2 = conn.execute(
                "SELECT football.product_team_identity_at(%s, %s)",
                (mapping_future, t2),
            ).fetchone()[0]

            assert at_t0 == team_a
            assert at_t1 == team_b
            assert at_t2 is None
            assert future_at_t1 is None
            assert future_at_t2 == team_a
