"""Integration tests for migration 20261218200002_provider_integrity_recurrence_guard."""

from __future__ import annotations

import hashlib
import os
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product.provider_integrity.policy import append_incident_event
from football.product.provider_integrity.recurrence import (
    RECURRENCE_SQLSTATE,
    check_assessment_recurrence,
    register_fingerprints,
)
from psycopg import Connection

DIGEST = hashlib.sha256(b"recurrence-test").hexdigest()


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


def test_recurrence_registration_check_and_history_guard(connection: Connection[Any]) -> None:
    code = f"provider_{uuid4().hex[:12]}"
    connection.execute(
        "INSERT INTO football.providers (code, name, source_type) "
        "VALUES (%s, %s, 'git_repository')",
        (code, code),
    )
    comp_id = uuid4()
    home_id = uuid4()
    away_id = uuid4()
    fixture_id = uuid4()
    snapshot_id = uuid4()
    provider_id = connection.execute(
        "SELECT id FROM football.providers WHERE code = %s", (code,)
    ).fetchone()
    assert provider_id is not None

    connection.execute("INSERT INTO football.competitions (id) VALUES (%s)", (comp_id,))
    connection.execute(
        "INSERT INTO football.teams (id) VALUES (%s), (%s)",
        (home_id, away_id),
    )
    season_id = uuid4()
    connection.execute(
        "INSERT INTO football.seasons (id, competition_id) VALUES (%s, %s)",
        (season_id, comp_id),
    )
    connection.execute(
        "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s, %s, %s)",
        (fixture_id, comp_id, season_id),
    )
    connection.execute(
        """INSERT INTO football.product_competitions
               (competition_id, name, country, continent, competition_type,
                season_label, availability_status, source_roles, updated_at)
           VALUES (%s, 'Test League', 'England', 'Europe', 'LEAGUE',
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
           VALUES (%s, %s, 'recurrence-test', 'v1', now(),
                   'tests/recurrence.json', %s, 'validated')""",
        (snapshot_id, provider_id[0], DIGEST),
    )
    connection.execute(
        """INSERT INTO football.product_fixtures
               (fixture_id, competition_id, home_team_id, away_team_id,
                kickoff_at, status, forecast_availability, updated_at, identity_status)
           VALUES (%s, %s, %s, %s, '2025-11-10T15:00:00Z',
                   'SCHEDULED', 'NOT_ENOUGH_HISTORY', now(), 'VERIFIED')""",
        (fixture_id, comp_id, home_id, away_id),
    )

    inc_row = connection.execute(
        """INSERT INTO football.provider_integrity_incidents
               (provider_code, root_cause_key, scope_kind, scope_value,
                dedup_key, severity, policy_version)
           VALUES (%s, 'UPSTREAM_SCORE_BLOCK', 'PROVIDER', '*', 'rk1', 'CRITICAL', 1)
           RETURNING incident_id""",
        (code,),
    ).fetchone()
    assert inc_row is not None
    inc_id = UUID(str(inc_row[0]))
    append_incident_event(connection, inc_id, kind="DETECTED", actor="policy:v1", reason="detected")

    assess_row = connection.execute(
        """INSERT INTO football.provider_integrity_assessments
               (provider_code, kind, policy_version, method_version, population_definition, actor)
           VALUES (%s, 'FULL', 1, 'test', '{"test": true}', 'test')
           RETURNING assessment_id""",
        (code,),
    ).fetchone()
    assert assess_row is not None
    assess_id = UUID(str(assess_row[0]))

    connection.execute(
        """INSERT INTO football.provider_integrity_findings
               (assessment_id, subject_kind, subject_id, fixture_id, provider_native_id,
                scope_key, check_code, outcome, flags, field, stored_value, status,
                status_reason, root_cause_layer, root_cause_key, fingerprint)
           VALUES (%s, 'MATCH_MAPPING', %s, %s, 'nat1', 'provider', 'SCORE_CONTRADICTION',
                   'CONFIRMED_INVALID', ARRAY['SCORE'], 'score', '[9, 9]', 'CONFIRMED',
                   'test', 'UPSTREAM', 'UPSTREAM_SCORE_BLOCK', %s)""",
        (assess_id, str(fixture_id), fixture_id, DIGEST),
    )
    connection.execute(
        """UPDATE football.provider_integrity_assessments
              SET status = 'COMPLETED', finished_at = clock_timestamp(),
                  knowledge_watermark = clock_timestamp(), population_count = 1,
                  population_sha256 = %s, evidence_sha256 = %s
            WHERE assessment_id = %s""",
        (DIGEST, DIGEST, assess_id),
    )

    registered = register_fingerprints(connection, incident_id=inc_id)
    assert registered == 1

    # History write matching the registered fingerprint (day, teams, [9, 9]) is refused with MFP12.
    with pytest.raises(psycopg.errors.Error) as exc_info, connection.transaction():
        connection.execute(
            """INSERT INTO football.product_team_match_history
                   (fixture_id, competition_id, home_team_id, away_team_id,
                    kickoff_at, home_goals, away_goals, source_provider_code, source_snapshot_id)
               VALUES (%s, %s, %s, %s, '2025-11-10T15:00:00Z', 9, 9, %s, %s)""",
            (fixture_id, comp_id, home_id, away_id, code, snapshot_id),
        )
    assert exc_info.value.sqlstate == RECURRENCE_SQLSTATE

    # Assessment recurrence check records RECURRENCE_DETECTED and suspends the provider.
    rec_res = check_assessment_recurrence(connection, assess_id)
    assert rec_res.matched_fingerprints == 1
    assert rec_res.incidents_reopened_or_notified == 1
    assert rec_res.suspensions_recorded == 1
    state = connection.execute(
        "SELECT state FROM football.provider_admission_current "
        "WHERE provider_code = %s AND kind = 'TRUST' AND scope_kind = 'PROVIDER'",
        (code,),
    ).fetchone()
    assert state == ("SUSPENDED",)
