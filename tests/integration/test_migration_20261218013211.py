"""Verify fixture-day read-path index and product_team_identity_at optimization migration."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from tests.integration.provider_control import admit_provider
from tests.integration.test_migration_20261205024733 import _code, _snapshot, _world
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261218011212"
VERSION = "20261218013211"


def test_fixture_day_read_path_indexes_migration() -> None:
    with isolated_database(PREVIOUS) as dsn:
        _migrate(dsn, "up-to", VERSION)

        now = datetime.now(UTC)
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
            snapshot_id = _snapshot(conn, code)
            res_sha = hashlib.sha256(b"test-evidence").hexdigest()
            resource_id = conn.execute(
                """INSERT INTO football.source_resources (
                       source_snapshot_id, provider_path, sha256,
                       size_bytes, media_type, parse_status, validation_status, acquired_at
                   ) VALUES (%s, %s, %s, 5, 'application/json', 'parsed', 'valid', %s)
                   RETURNING id""",
                (snapshot_id, f"team-{uuid4().hex[:8]}.json", res_sha, now),
            ).fetchone()[0]

            ext_a = f"ext-{uuid4().hex[:8]}"
            mapping_id = uuid4()
            conn.execute(
                """INSERT INTO football.team_provider_mappings (
                       id, team_id, provider_id, provider_team_id,
                       valid_from, first_seen_at, last_seen_at, source_snapshot_id,
                       mapping_method, mapping_confidence, created_at
                   ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'deterministic', 1.0, %s)""",
                (mapping_id, team_a, provider_id, ext_a, now - timedelta(days=1), now - timedelta(days=1), now - timedelta(days=1), snapshot_id, now - timedelta(days=1)),
            )

            proof_a = Jsonb({"source_resource_id": str(resource_id), "sha256": res_sha, "provider_entity_id": ext_a})
            # 1. ORIGIN_ANCHOR -> returns team_a.
            t_obs = now - timedelta(hours=4)
            conn.execute(
                """INSERT INTO football.product_identity_admissions (
                       decision_id, entity_type, mapping_id, canonical_id,
                       provider_code, provider_entity_id, disposition, reason,
                       source_snapshot_id, source_observed_at, evidence, evidence_sha256
                   ) VALUES (%s, 'team', %s, %s, %s, %s, 'ORIGIN_ANCHOR', 'test', %s, %s, %s, %s)""",
                (uuid4(), mapping_id, team_a, code, ext_a, snapshot_id, t_obs, proof_a, hashlib.sha256(uuid4().bytes).hexdigest()),
            )
            at_t0 = conn.execute(
                "SELECT football.product_team_identity_at(%s, clock_timestamp())",
                (mapping_id,),
            ).fetchone()[0]
            assert at_t0 == team_a

            # 2. CROSSWALK -> returns team_b.
            conn.execute(
                """INSERT INTO football.product_identity_admissions (
                       decision_id, entity_type, mapping_id, canonical_id,
                       provider_code, provider_entity_id, disposition, reason,
                       source_snapshot_id, source_observed_at, evidence, evidence_sha256
                   ) VALUES (%s, 'team', %s, %s, %s, %s, 'CROSSWALK', 'test', %s, %s, %s, %s)""",
                (uuid4(), mapping_id, team_b, code, ext_a, snapshot_id, t_obs, proof_a, hashlib.sha256(uuid4().bytes).hexdigest()),
            )
            at_t1 = conn.execute(
                "SELECT football.product_team_identity_at(%s, clock_timestamp())",
                (mapping_id,),
            ).fetchone()[0]
            assert at_t1 == team_b

            # 3. Non-eligible disposition (REVOKED) -> returns NULL.
            conn.execute(
                """INSERT INTO football.product_identity_admissions (
                       decision_id, entity_type, mapping_id, canonical_id,
                       provider_code, provider_entity_id, disposition, reason,
                       source_snapshot_id, source_observed_at, evidence, evidence_sha256
                   ) VALUES (%s, 'team', %s, %s, %s, %s, 'REVOKED', 'test', %s, %s, %s, %s)""",
                (uuid4(), mapping_id, team_b, code, ext_a, snapshot_id, t_obs, proof_a, hashlib.sha256(uuid4().bytes).hexdigest()),
            )
            at_t2 = conn.execute(
                "SELECT football.product_team_identity_at(%s, clock_timestamp())",
                (mapping_id,),
            ).fetchone()[0]
            assert at_t2 is None

            # 4. Future source_observed_at boundary on another mapping -> returns NULL before observed.
            ext_f = f"ext-{uuid4().hex[:8]}"
            mapping_future = uuid4()
            conn.execute(
                """INSERT INTO football.team_provider_mappings (
                       id, team_id, provider_id, provider_team_id,
                       valid_from, first_seen_at, last_seen_at, source_snapshot_id,
                       mapping_method, mapping_confidence, created_at
                   ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'deterministic', 1.0, %s)""",
                (mapping_future, team_a, provider_id, ext_f, t_obs, t_obs, t_obs, snapshot_id, t_obs),
            )
            t_future_obs = now + timedelta(hours=1)
            proof_f = Jsonb({"source_resource_id": str(resource_id), "sha256": res_sha, "provider_entity_id": ext_f})
            conn.execute(
                """INSERT INTO football.product_identity_admissions (
                       decision_id, entity_type, mapping_id, canonical_id,
                       provider_code, provider_entity_id, disposition, reason,
                       source_snapshot_id, source_observed_at, evidence, evidence_sha256
                   ) VALUES (%s, 'team', %s, %s, %s, %s, 'ORIGIN_ANCHOR', 'test', %s, %s, %s, %s)""",
                (uuid4(), mapping_future, team_a, code, ext_f, snapshot_id, t_future_obs, proof_f, hashlib.sha256(uuid4().bytes).hexdigest()),
            )
            future_before = conn.execute(
                "SELECT football.product_team_identity_at(%s, %s)",
                (mapping_future, now),
            ).fetchone()[0]
            future_after = conn.execute(
                "SELECT football.product_team_identity_at(%s, %s)",
                (mapping_future, t_future_obs + timedelta(minutes=1)),
            ).fetchone()[0]
            assert future_before is None
            assert future_after == team_a
