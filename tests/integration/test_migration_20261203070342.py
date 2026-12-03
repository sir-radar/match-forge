"""Provider integrity assessment tables: append-only runs, guarded findings, own sync lane."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product.provider_integrity import policies
from psycopg import Connection
from psycopg.types.json import Jsonb

POLICY = policies.load_policy(Path(policies.POLICY_V1))
DIGEST = hashlib.sha256(b"x").hexdigest()


@pytest.fixture
def connection() -> Any:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        yield c


def _provider(connection: Connection[Any]) -> str:
    code = f"provider_{uuid4().hex}"
    connection.execute(
        "INSERT INTO football.providers(code,name,source_type) VALUES (%s,%s,'git_repository')",
        (code, code),
    )
    return code


def _assessment(connection: Connection[Any], code: str, kind: str = "FULL") -> UUID:
    row = connection.execute(
        """INSERT INTO football.provider_integrity_assessments
               (provider_code, kind, policy_version, method_version, population_definition, actor)
           VALUES (%s, %s, 1, 'test', '{"test": true}', 'test') RETURNING assessment_id""",
        (code, kind),
    ).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def _finding(connection: Connection[Any], assessment: UUID) -> None:
    connection.execute(
        """INSERT INTO football.provider_integrity_findings
               (assessment_id, subject_kind, subject_id, provider_native_id, scope_key,
                check_code, outcome, flags, status, status_reason, fingerprint)
           VALUES (%s, 'MATCH_MAPPING', 's', 'n', 'provider', 'SCORE_CONTRADICTION',
                   'SUSPECTED_INVALID', ARRAY['SCORE'], 'SUSPECTED', 'test', %s)""",
        (assessment, DIGEST),
    )


def _complete(connection: Connection[Any], assessment: UUID) -> None:
    connection.execute(
        """UPDATE football.provider_integrity_assessments
              SET status='COMPLETED', finished_at=clock_timestamp(),
                  knowledge_watermark=clock_timestamp(), population_count=1,
                  population_sha256=%s, evidence_sha256=%s
            WHERE assessment_id=%s""",
        (DIGEST, DIGEST, assessment),
    )


def test_policy_registers_once_and_never_changes(connection: Connection[Any]) -> None:
    assert policies.register(connection, POLICY) is True
    assert policies.register(connection, POLICY) is False
    assert policies.registered(connection, 1).sha256 == POLICY.sha256
    with pytest.raises(psycopg.Error), connection.transaction():
        connection.execute("UPDATE football.provider_integrity_policies SET body = body")
    with pytest.raises(psycopg.Error), connection.transaction():
        connection.execute("DELETE FROM football.provider_integrity_policies")
    changed = policies.Policy.of({**POLICY.body, "design": "changed"})
    with pytest.raises(policies.PolicyMismatchError):
        policies.register(connection, changed)


def test_findings_join_only_a_running_assessment_and_runs_finish_once(
    connection: Connection[Any],
) -> None:
    policies.register(connection, POLICY)
    code = _provider(connection)
    assessment = _assessment(connection, code)
    _finding(connection, assessment)
    # A completed run needs its watermark, population and evidence digests.
    with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
        connection.execute(
            """UPDATE football.provider_integrity_assessments
                  SET status='COMPLETED', finished_at=clock_timestamp() WHERE assessment_id=%s""",
            (assessment,),
        )
    _complete(connection, assessment)
    with pytest.raises(psycopg.Error, match="running"), connection.transaction():
        _finding(connection, assessment)
    with pytest.raises(psycopg.Error, match="finished"), connection.transaction():
        connection.execute(
            "UPDATE football.provider_integrity_assessments SET summary=%s WHERE assessment_id=%s",
            (Jsonb({"changed": True}), assessment),
        )
    for statement in (
        "DELETE FROM football.provider_integrity_assessments WHERE assessment_id=%s",
        "UPDATE football.provider_integrity_findings SET status='REFUTED' WHERE assessment_id=%s",
        "DELETE FROM football.provider_integrity_findings WHERE assessment_id=%s",
    ):
        with pytest.raises(psycopg.Error), connection.transaction():
            connection.execute(statement, (assessment,))


def test_running_identity_is_immutable_and_kinds_carry_their_basis(
    connection: Connection[Any],
) -> None:
    policies.register(connection, POLICY)
    code = _provider(connection)
    assessment = _assessment(connection, code)
    with pytest.raises(psycopg.Error, match="immutable"), connection.transaction():
        connection.execute(
            "UPDATE football.provider_integrity_assessments SET kind='TRIAL'"
            " WHERE assessment_id=%s",
            (assessment,),
        )
    with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
        _assessment(connection, code, "VERIFICATION")
    with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
        _assessment(connection, code, "TRIAL")
    with pytest.raises(psycopg.errors.ForeignKeyViolation), connection.transaction():
        _assessment(connection, f"missing_{uuid4().hex}")


def test_previous_sync_types_still_write_and_provider_integrity_has_its_own_lane(
    connection: Connection[Any],
) -> None:
    for sync_type in ("OPENFOOTBALL", "STATISTICS_RECOVERY", "PROVIDER_INTEGRITY"):
        connection.execute(
            "INSERT INTO football.product_sync_runs (sync_type, status) VALUES (%s, 'QUEUED')",
            (sync_type,),
        )
    lanes = dict(
        connection.execute(
            """SELECT t, football.sync_run_lanes(t, '{}'::jsonb) FROM unnest(ARRAY[
                   'PROVIDER_INTEGRITY','STATISTICS_RECOVERY','OPENFOOTBALL']) t"""
        ).fetchall()
    )
    assert lanes == {
        "PROVIDER_INTEGRITY": ["PROVIDER_INTEGRITY"],
        "STATISTICS_RECOVERY": ["STATISTICS"],
        "OPENFOOTBALL": ["BULK", "FORECASTS"],
    }
