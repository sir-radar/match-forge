"""Integration tests for migration 20261218200004_provider_integrity_reinstatement."""

from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product.provider_admission import (
    ProviderDecision,
    ProviderDecisionError,
    record_provider_decision,
)
from football.product.provider_integrity.policy import append_incident_event
from psycopg import Connection

DIGEST = hashlib.sha256(b"x").hexdigest()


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


def _completed_assessment(connection: Connection[Any], code: str, kind: str, basis: UUID | None = None) -> UUID:
    row = connection.execute(
        """INSERT INTO football.provider_integrity_assessments
               (provider_code, kind, policy_version, method_version, source_revision,
                basis_assessment_id, population_definition, actor, started_at)
           VALUES (%s, %s, 1, 'test', %s, %s, '{"test": true}', 'test', clock_timestamp())
           RETURNING assessment_id""",
        (code, kind, "rev1" if kind == "TRIAL" else None, basis),
    ).fetchone()
    assert row is not None
    assessment_id = UUID(str(row[0]))
    connection.execute(
        """UPDATE football.provider_integrity_assessments
              SET status = 'COMPLETED', finished_at = clock_timestamp(),
                  knowledge_watermark = clock_timestamp(), population_count = 1,
                  population_sha256 = %s, evidence_sha256 = %s
            WHERE assessment_id = %s""",
        (DIGEST, DIGEST, assessment_id),
    )
    return assessment_id


def _setup_held_provider(connection: Connection[Any]) -> tuple[str, UUID, int]:
    code = f"provider_{uuid4().hex[:12]}"
    connection.execute(
        "INSERT INTO football.providers(code, name, source_type) VALUES (%s, %s, 'git_repository')",
        (code, code),
    )
    seq = int(connection.execute("SELECT control_seq FROM football.providers WHERE code = %s", (code,)).fetchone()[0])
    connection.execute(
        """INSERT INTO football.provider_admission_decisions
               (provider_code, kind, channel, scope_kind, scope_value, state,
                canonical_level, model_input_level, cause, origin, actor, reason,
                evidence, expected_control_seq)
           VALUES (%s, 'TRUST', 'ALL', 'PROVIDER', '*', 'CONDITIONAL',
                   'FULL', 'FULL', 'OPERATIONAL', 'OPERATION', 'agent:test',
                   'baseline', '{"test": true}', %s)""",
        (code, seq),
    )
    seq = int(connection.execute("SELECT control_seq FROM football.providers WHERE code = %s", (code,)).fetchone()[0])
    inc_id = UUID(
        str(
            connection.execute(
                """INSERT INTO football.provider_integrity_incidents
                       (provider_code, root_cause_key, scope_kind, scope_value, dedup_key, severity, policy_version)
                   VALUES (%s, 'TZ_SHIFT', 'PROVIDER', '*', %s, 'HIGH', 1)
                   RETURNING incident_id""",
                (code, f"dedup_{uuid4().hex[:8]}"),
            ).fetchone()[0]
        )
    )
    append_incident_event(connection, inc_id, kind="DETECTED", actor="policy:v1", reason="detected")
    dec = record_provider_decision(
        connection,
        ProviderDecision(
            provider_code=code,
            kind="TRUST",
            channel="ALL",
            scope_kind="PROVIDER",
            scope_value="*",
            state="SUSPENDED",
            canonical_level="NONE",
            model_input_level="NONE",
            cause="INTEGRITY",
            origin="AUTOMATED",
            actor="agent:test",
            reason="auto hold",
            evidence={"test": True},
            expected_control_seq=seq,
            policy_version="1",
            incident_id=str(inc_id),
        ),
    )
    return code, inc_id, dec.control_seq


def test_reinstatement_requires_resolved_incidents_trial_and_confirmation(connection: Connection[Any]) -> None:
    code, inc_id, seq = _setup_held_provider(connection)
    trial_id = _completed_assessment(connection, code, "TRIAL")
    conf_id = UUID(
        str(
            connection.execute(
                """INSERT INTO football.owner_confirmations
                       (subject_kind, subject_sha256, provider_code, control_seq, shown, session_expires_at)
                   VALUES ('REINSTATEMENT', %s, %s, %s, '{"ok": true}', %s)
                   RETURNING confirmation_id""",
                (DIGEST, code, seq, datetime.now(UTC) + timedelta(hours=1)),
            ).fetchone()[0]
        )
    )

    # Fails while incident is still open
    with pytest.raises(ProviderDecisionError, match="RESOLVED"), connection.transaction():
        record_provider_decision(
            connection,
            ProviderDecision(
                provider_code=code,
                kind="TRUST",
                channel="ALL",
                scope_kind="PROVIDER",
                scope_value="*",
                state="CONDITIONAL",
                canonical_level="FULL",
                model_input_level="FULL",
                cause="OPERATIONAL",
                origin="OPERATION",
                actor="agent:owner_test",
                reason="reinstate",
                evidence={"test": True},
                expected_control_seq=seq,
                assessment_id=str(trial_id),
                owner_confirmation_id=str(conf_id),
            ),
        )

    # Resolve the incident
    append_incident_event(connection, inc_id, kind="CONTAINED", actor="owner:test", reason="contained")
    full_id = _completed_assessment(connection, code, "FULL")
    ver_id = _completed_assessment(connection, code, "VERIFICATION", basis=full_id)
    append_incident_event(
        connection, inc_id, kind="RESOLVED", actor="owner:test", reason="resolved", assessment_id=ver_id
    )

    # Succeeds once incident resolved + TRIAL assessment + unused confirmation
    reinstated = record_provider_decision(
        connection,
        ProviderDecision(
            provider_code=code,
            kind="TRUST",
            channel="ALL",
            scope_kind="PROVIDER",
            scope_value="*",
            state="CONDITIONAL",
            canonical_level="FULL",
            model_input_level="FULL",
            cause="OPERATIONAL",
            origin="OPERATION",
            actor="agent:owner_test",
            reason="reinstate after trial",
            evidence={"test": True},
            expected_control_seq=seq,
            assessment_id=str(trial_id),
            owner_confirmation_id=str(conf_id),
        ),
    )
    state = connection.execute(
        "SELECT state FROM football.provider_admission_decisions WHERE decision_id = %s",
        (reinstated.decision_id,),
    ).fetchone()
    assert state is not None and state[0] == "CONDITIONAL"


def test_assess_registered_provider_persists_completed_assessment(connection: Connection[Any]) -> None:
    from pathlib import Path

    from football.product.provider_integrity import policies, providers

    repo_root = Path(__file__).resolve().parents[2]
    policy = policies.load_policy(repo_root / policies.POLICY_V1)
    code = f"provider_{uuid4().hex[:12]}"
    connection.execute(
        "INSERT INTO football.providers(code, name, source_type) VALUES (%s, %s, 'http_api')",
        (code, code),
    )
    result = providers.assess_registered_provider(
        connection, code, policy, actor="agent:audit_test"
    )
    row = connection.execute(
        """SELECT status, provider_code, kind, population_count,
                  health->'provider'->>'health', health->'provider'->>'rule',
                  summary->>'input_status', summary->'data_sources'
             FROM football.provider_integrity_assessments
            WHERE assessment_id = %s""",
        (result["assessment_id"],),
    ).fetchone()
    assert row is not None
    assert row[0] == "COMPLETED"
    assert row[1] == code
    assert row[2] == "FULL"
    assert row[3] == 0
    assert row[4] == "INSUFFICIENT_EVIDENCE"
    assert row[5] == "NO_ASSESSABLE_RECORDS"
    assert row[6] == "NO_ASSESSABLE_RECORDS"
    assert row[7] == []


def test_list_registered_providers_filters_uuid_test_artifacts(
    connection: Connection[Any],
) -> None:
    from football.product.provider_integrity import providers

    artifact_code = f"provider_{uuid4().hex}"
    real_code = f"audit_real_{uuid4().hex[:8]}"
    connection.execute(
        "INSERT INTO football.providers(code, name, source_type) VALUES (%s, %s, 'git_repository')",
        (artifact_code, artifact_code),
    )
    connection.execute(
        "INSERT INTO football.providers(code, name, source_type) VALUES (%s, %s, 'http_api')",
        (real_code, real_code),
    )
    default_list = providers.list_registered_providers(connection)
    assert real_code in default_list
    assert artifact_code not in default_list
    full_list = providers.list_registered_providers(connection, include_test_artifacts=True)
    assert artifact_code in full_list
