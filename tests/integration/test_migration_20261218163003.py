"""Integration tests for migration 20261218163003_provider_integrity_impact_findings."""

from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product.provider_integrity.impact import assess_impact
from football.product.provider_integrity.policy import append_incident_event
from psycopg import Connection

DIGEST = hashlib.sha256(b"impact-test").hexdigest()


@pytest.fixture
def connection() -> Any:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        c.execute(
            """INSERT INTO football.provider_integrity_policies (version, sha256, body)
               VALUES (1, %s, '{"version": 1}')
               ON CONFLICT (version) DO NOTHING""",
            (DIGEST,),
        )
        yield c


def test_impact_assessment_exposed_and_cutoff_negatives(connection: Connection[Any]) -> None:
    code = f"provider_{uuid4().hex[:12]}"
    connection.execute(
        "INSERT INTO football.providers (code, name, source_type) "
        "VALUES (%s, %s, 'git_repository')",
        (code, code),
    )
    provider_id = connection.execute(
        "SELECT id FROM football.providers WHERE code = %s", (code,)
    ).fetchone()
    assert provider_id is not None

    comp_id, season_id, home_id, away_id = uuid4(), uuid4(), uuid4(), uuid4()
    affected_fid, target_fid, snapshot_id = uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    kickoff = now - timedelta(days=5)

    connection.execute("INSERT INTO football.competitions (id) VALUES (%s)", (comp_id,))
    connection.execute("INSERT INTO football.teams (id) VALUES (%s), (%s)", (home_id, away_id))
    connection.execute(
        "INSERT INTO football.seasons (id, competition_id) VALUES (%s, %s)",
        (season_id, comp_id),
    )
    for fid in (affected_fid, target_fid):
        connection.execute(
            "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s, %s, %s)",
            (fid, comp_id, season_id),
        )
    connection.execute(
        """INSERT INTO football.product_competitions
               (competition_id, name, country, continent, competition_type,
                season_label, availability_status, source_roles, updated_at)
           VALUES (%s, 'Impact League', 'England', 'Europe', 'LEAGUE',
                   '2025-26', 'NOT_ENOUGH_HISTORY', '{}'::jsonb, now())""",
        (comp_id,),
    )
    connection.execute(
        "INSERT INTO football.product_teams (team_id, name, updated_at) "
        "VALUES (%s, 'Home FC', now()), (%s, 'Away FC', now())",
        (home_id, away_id),
    )
    connection.execute(
        """INSERT INTO football.source_snapshots
               (id, provider_id, source_identity, source_revision,
                acquired_at, manifest_path, manifest_sha256, status)
           VALUES (%s, %s, 'impact-test', 'v1', now(),
                   'tests/impact.json', %s, 'validated')""",
        (snapshot_id, provider_id[0], DIGEST),
    )
    connection.execute(
        """INSERT INTO football.product_fixtures
               (fixture_id, competition_id, home_team_id, away_team_id,
                kickoff_at, status, forecast_availability, updated_at, identity_status)
           VALUES (%s, %s, %s, %s, %s, 'SCHEDULED', 'NOT_ENOUGH_HISTORY', now(), 'VERIFIED'),
                  (%s, %s, %s, %s, %s, 'SCHEDULED', 'NOT_ENOUGH_HISTORY', now(), 'VERIFIED')""",
        (
            affected_fid,
            comp_id,
            home_id,
            away_id,
            kickoff,
            target_fid,
            comp_id,
            home_id,
            away_id,
            now + timedelta(days=1),
        ),
    )

    # Fixture became eligible at t = now - 3 days.
    eligible_at = now - timedelta(days=3)
    connection.execute(
        """INSERT INTO football.product_match_history_decisions
               (fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                home_goals, away_goals, source_provider_code, source_snapshot_id,
                source_kickoff_precision, eligible, reason, source_known_at, decided_at)
           VALUES (%s, %s, %s, %s, %s, 1, 0, %s, %s, 'EXACT', true, 'eligible', %s, %s)""",
        (
            affected_fid,
            comp_id,
            home_id,
            away_id,
            kickoff,
            code,
            snapshot_id,
            eligible_at,
            eligible_at,
        ),
    )

    # Forecast 1: knowledge_cutoff BEFORE eligibility -> NOT_AFFECTED.
    # Forecast 2: knowledge_cutoff AFTER eligibility -> EXPOSED.
    f1, f2 = uuid4(), uuid4()
    connection.execute(
        """INSERT INTO football.product_forecasts
               (forecast_id, semantic_sha256, fixture_id, model_label, model_algorithm_version,
                model_artifact_sha256, created_at, football_cutoff, knowledge_cutoff,
                knowledge_mode, expected_home_goals, expected_away_goals,
                probabilities, score_matrix, payload_sha256, publication_mode,
                forecast_horizon, predictive_input_snapshot_sha256, context_snapshot_sha256,
                revision_reason_codes, new_information_ids)
           VALUES (%s, %s, %s, 'MVP_FORECAST', 'v1', %s, now(), %s, %s,
                   'bitemporal', 1.5, 1.0, '{}'::jsonb, '[]'::jsonb, %s,
                   'MVP_OWNER_AUTHORIZED', '24H', %s, %s, '["INITIAL_FORECAST"]', '[]'),
                  (%s, %s, %s, 'MVP_FORECAST', 'v1', %s, %s, %s, %s,
                   'bitemporal', 1.5, 1.0, '{}'::jsonb, '[]'::jsonb, %s,
                   'MVP_OWNER_AUTHORIZED', '24H', %s, %s, '["INITIAL_FORECAST"]', '[]')""",
        (
            f1,
            hashlib.sha256(b"f1").hexdigest(),
            target_fid,
            DIGEST,
            eligible_at - timedelta(days=1),
            eligible_at - timedelta(days=1),
            DIGEST,
            DIGEST,
            DIGEST,
            f2,
            hashlib.sha256(b"f2").hexdigest(),
            target_fid,
            DIGEST,
            now + timedelta(hours=13),
            now + timedelta(hours=12),
            now + timedelta(hours=12),
            DIGEST,
            hashlib.sha256(b"p2").hexdigest(),
            DIGEST,
        ),
    )

    inc_row = connection.execute(
        """INSERT INTO football.provider_integrity_incidents
               (provider_code, root_cause_key, scope_kind, scope_value,
                dedup_key, severity, policy_version)
           VALUES (%s, 'UPSTREAM_SCORE_BLOCK', 'PROVIDER', '*', 'ik1', 'HIGH', 1)
           RETURNING incident_id""",
        (code,),
    ).fetchone()
    assert inc_row is not None
    inc_id = UUID(str(inc_row[0]))
    append_incident_event(connection, inc_id, kind="DETECTED", actor="policy:v1", reason="detected")

    res = assess_impact(
        connection,
        provider_code=code,
        fixture_ids=[affected_fid],
        incident_id=inc_id,
    )
    assert res.status_counts == {"NOT_AFFECTED": 1, "EXPOSED": 1}
    assert res.subject_counts == {"FORECAST": 2}
