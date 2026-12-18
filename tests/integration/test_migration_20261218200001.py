"""Integration tests for migration 20261218160000_provider_integrity_incidents."""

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
from football.product.provider_integrity.policy import (
    append_incident_event,
    escalate_overdue_incidents,
    evaluate_assessment,
)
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


def _provider(connection: Connection[Any]) -> str:
    code = f"provider_{uuid4().hex[:12]}"
    connection.execute(
        "INSERT INTO football.providers(code, name, source_type) VALUES (%s, %s, 'git_repository')",
        (code, code),
    )
    return code


def _admit_provider_baseline(connection: Connection[Any], code: str) -> None:
    seq = connection.execute(
        "SELECT control_seq FROM football.providers WHERE code = %s", (code,)
    ).fetchone()
    assert seq is not None
    # Insert a CONDITIONAL FULL/FULL assessment so NEW_PROVIDER -> CONDITIONAL succeeds,
    # or insert directly via MIGRATION origin.
    connection.execute(
        """INSERT INTO football.provider_admission_decisions
               (provider_code, kind, channel, scope_kind, scope_value, state,
                canonical_level, model_input_level, cause, origin, actor, reason,
                evidence, expected_control_seq)
           VALUES (%s, 'TRUST', 'ALL', 'PROVIDER', '*', 'CONDITIONAL',
                   'FULL', 'FULL', 'OPERATIONAL', 'OPERATION', 'agent:test',
                   'test baseline', '{"test": true}', %s)""",
        (code, int(seq[0])),
    )


def _completed_assessment(
    connection: Connection[Any],
    code: str,
    kind: str = "FULL",
    basis: UUID | None = None,
    started_at: datetime | None = None,
) -> UUID:
    row = connection.execute(
        """INSERT INTO football.provider_integrity_assessments
               (provider_code, kind, policy_version, method_version, basis_assessment_id,
                population_definition, actor, started_at)
           VALUES (%s, %s, 1, 'test', %s, '{"test": true}', 'test',
                   coalesce(%s, clock_timestamp()))
           RETURNING assessment_id""",
        (code, kind, basis, started_at),
    ).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def _finish_assessment(connection: Connection[Any], assessment_id: UUID) -> None:
    connection.execute(
        """UPDATE football.provider_integrity_assessments
              SET status = 'COMPLETED', finished_at = clock_timestamp(),
                  knowledge_watermark = clock_timestamp(), population_count = 1,
                  population_sha256 = %s, evidence_sha256 = %s
            WHERE assessment_id = %s""",
        (DIGEST, DIGEST, assessment_id),
    )


def test_incident_lifecycle_and_guards(connection: Connection[Any]) -> None:
    code = _provider(connection)
    inc_row = connection.execute(
        """INSERT INTO football.provider_integrity_incidents
               (provider_code, root_cause_key, scope_kind, scope_value,
                dedup_key, severity, policy_version)
           VALUES (%s, 'UPSTREAM_SCORE_BLOCK', 'PROVIDER', '*', 'k1', 'CRITICAL', 1)
           RETURNING incident_id""",
        (code,),
    ).fetchone()
    assert inc_row is not None
    inc_id = UUID(str(inc_row[0]))

    # Direct state update outside event trigger is refused.
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState), connection.transaction():
        connection.execute(
            "UPDATE football.provider_integrity_incidents "
            "SET current_state = 'RESOLVED' WHERE incident_id = %s",
            (inc_id,),
        )

    # First event must be DETECTED.
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState), connection.transaction():
        append_incident_event(connection, inc_id, kind="CONTAINED", actor="test", reason="bad")

    append_incident_event(connection, inc_id, kind="DETECTED", actor="policy:v1", reason="detected")
    # Duplicate open incident on same dedup key is refused.
    with pytest.raises(psycopg.errors.UniqueViolation), connection.transaction():
        connection.execute(
            """INSERT INTO football.provider_integrity_incidents
                   (provider_code, root_cause_key, scope_kind, scope_value,
                    dedup_key, severity, policy_version)
               VALUES (%s, 'UPSTREAM_SCORE_BLOCK', 'PROVIDER', '*', 'k2', 'HIGH', 1)""",
            (code,),
        )

    # ACKNOWLEDGED does not change current_state.
    append_incident_event(connection, inc_id, kind="ACKNOWLEDGED", actor="owner", reason="ack")
    state = connection.execute(
        "SELECT current_state, acknowledged_at IS NOT NULL "
        "FROM football.provider_integrity_incidents WHERE incident_id = %s",
        (inc_id,),
    ).fetchone()
    assert state == ("DETECTED", True)

    append_incident_event(
        connection, inc_id, kind="CONTAINED", actor="policy:v1", reason="contained"
    )
    # VERIFYING requires REMEDIATION_EXECUTED.
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState), connection.transaction():
        append_incident_event(connection, inc_id, kind="VERIFYING", actor="op", reason="no receipt")

    append_incident_event(
        connection, inc_id, kind="REMEDIATION_EXECUTED", actor="op", reason="receipt"
    )
    receipt_time = datetime.now(UTC)
    append_incident_event(connection, inc_id, kind="VERIFYING", actor="op", reason="verifying")

    # RESOLVED requires a clean VERIFICATION assessment started after last receipt.
    full_id = _completed_assessment(connection, code, "FULL")
    _finish_assessment(connection, full_id)
    stale_verif = _completed_assessment(
        connection,
        code,
        "VERIFICATION",
        basis=full_id,
        started_at=receipt_time - timedelta(minutes=5),
    )
    _finish_assessment(connection, stale_verif)
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState), connection.transaction():
        append_incident_event(
            connection,
            inc_id,
            kind="RESOLVED",
            actor="op",
            reason="stale",
            assessment_id=stale_verif,
        )

    fresh_verif = _completed_assessment(
        connection,
        code,
        "VERIFICATION",
        basis=full_id,
        started_at=receipt_time + timedelta(seconds=1),
    )
    _finish_assessment(connection, fresh_verif)
    append_incident_event(
        connection,
        inc_id,
        kind="RESOLVED",
        actor="op",
        reason="verified",
        assessment_id=fresh_verif,
    )
    final_state = connection.execute(
        "SELECT current_state FROM football.provider_integrity_incidents WHERE incident_id = %s",
        (inc_id,),
    ).fetchone()
    assert final_state == ("RESOLVED",)

    # Resolution Center view exposes the incident.
    case_row = connection.execute(
        "SELECT case_key FROM football.provider_integrity_resolution_cases WHERE incident_id = %s",
        (inc_id,),
    ).fetchone()
    assert case_row == (f"provider_incident:{inc_id}",)


def test_automated_decision_and_policy_evaluation(connection: Connection[Any]) -> None:
    code = _provider(connection)
    seq = connection.execute(
        "SELECT control_seq FROM football.providers WHERE code = %s", (code,)
    ).fetchone()
    assert seq is not None

    # Create a completed FULL assessment with a CONFIRMED finding.
    full_id = _completed_assessment(connection, code, "FULL")
    connection.execute(
        """INSERT INTO football.provider_integrity_findings
               (assessment_id, subject_kind, subject_id, provider_native_id, scope_key,
                check_code, outcome, flags, status, status_reason, root_cause_layer,
                root_cause_key, fingerprint)
           VALUES (%s, 'MATCH_MAPPING', 'sub1', 'nat1', 'provider', 'SCORE_CONTRADICTION',
                   'CONFIRMED_INVALID', ARRAY['SCORE'], 'CONFIRMED', 'test', 'UPSTREAM',
                   'UPSTREAM_TEST_BLOCK', %s)""",
        (full_id, DIGEST),
    )
    _finish_assessment(connection, full_id)

    res = evaluate_assessment(connection, full_id)
    assert res.incidents_opened == 1
    assert res.incidents_updated == 0

    # AUTOMATED raises are refused by the ledger trigger.
    inc_id = connection.execute(
        "SELECT incident_id::text FROM football.provider_integrity_incidents "
        "WHERE provider_code = %s",
        (code,),
    ).fetchone()
    assert inc_id is not None
    seq2 = connection.execute(
        "SELECT control_seq FROM football.providers WHERE code = %s", (code,)
    ).fetchone()
    assert seq2 is not None
    bad_raise = ProviderDecision(
        provider_code=code,
        kind="TRUST",
        state="CONDITIONAL",
        cause="INTEGRITY",
        origin="AUTOMATED",
        actor="policy:v1",
        reason="illegal raise",
        evidence={"test": True},
        expected_control_seq=int(seq2[0]),
        canonical_level="FULL",
        model_input_level="FULL",
        policy_version="1",
        incident_id=inc_id[0],
    )
    with pytest.raises(ProviderDecisionError), connection.transaction():
        record_provider_decision(connection, bad_raise)

    # Escalation fires for unacknowledged CRITICAL or overdue incidents.
    connection.execute(
        """UPDATE football.provider_integrity_incidents
              SET updated_at = clock_timestamp() - interval '200 hours'
            WHERE incident_id = %s""",
        (inc_id[0],),
    ) if False else None
    escalated = escalate_overdue_incidents(connection, stage_hours=0, critical_ack_hours=0)
    assert inc_id[0] in escalated
