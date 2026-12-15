"""Migration 20261213114007: an assessed, owner-approved new provider can be admitted."""

from __future__ import annotations

import os
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product.provider_admission import (
    ProviderDecision,
    ProviderDecisionError,
    provider_permission,
    record_provider_decision,
)
from psycopg import Connection

CODE = "soccervital"


@pytest.fixture
def connection() -> Any:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        # The migration registered SoccerVital as a new provider: staging only.
        assert provider_permission(c, CODE, "CANONICAL").level == "STAGING_ONLY"
        yield c


def _assessment(c: Connection[Any], finding: str | None = None, **changes: Any) -> str:
    c.execute(
        """INSERT INTO football.provider_integrity_policies (version, sha256, body)
           VALUES (1, %s, '{"version": 1}') ON CONFLICT DO NOTHING""",
        ("a" * 64,),
    )
    c.execute(
        """INSERT INTO football.providers (id, code, name, source_type)
           VALUES (gen_random_uuid(), 'another_source', 'Another source', 'manual')"""
    )
    values = {"provider": CODE, "kind": "FULL", "verified": 250, "age": "1 hour", **changes}
    stored = c.execute(
        """INSERT INTO football.provider_integrity_assessments (provider_code, kind,
               policy_version, method_version, population_definition, actor, started_at)
           VALUES (%(provider)s, %(kind)s, 1, 'test/v1', '{"provider": "test"}', 'agent:test',
                   now() - %(age)s::interval - interval '1 minute')
           RETURNING assessment_id""",
        values,
    ).fetchone()
    assert stored is not None
    if finding is not None:
        c.execute(
            """INSERT INTO football.provider_integrity_findings (assessment_id, subject_kind,
                   subject_id, provider_native_id, scope_key, check_code, outcome, flags, status,
                   status_reason, fingerprint)
               VALUES (%s, 'PROVIDER_RECORD', '1', '1', 'PROVIDER', 'RESULT_CONTRADICTED',
                       'SUSPECTED_INVALID', '{SCORE}', %s, 'test', %s)""",
            (stored[0], finding, "c" * 64),
        )
    c.execute(
        """UPDATE football.provider_integrity_assessments
              SET status = 'COMPLETED', population_count = 300, population_sha256 = %(sha)s,
                  evidence_sha256 = %(sha)s, knowledge_watermark = now(),
                  summary = jsonb_build_object('verified', %(verified)s::int),
                  finished_at = now() - %(age)s::interval
            WHERE assessment_id = %(id)s""",
        {**values, "sha": "b" * 64, "id": stored[0]},
    )
    return str(stored[0])


def _admit(c: Connection[Any], assessment: str | None, **changes: Any) -> None:
    seq = c.execute("SELECT control_seq FROM football.providers WHERE code=%s", (CODE,)).fetchone()
    assert seq is not None
    values: dict[str, Any] = {
        "provider_code": CODE,
        "kind": "TRUST",
        "state": "CONDITIONAL",
        "cause": "OPERATIONAL",
        "actor": "agent:test",
        "reason": "Admitted after its assessment",
        "evidence": {"owner_decision": "test owner decision"},
        "expected_control_seq": seq[0],
        "canonical_level": "FULL",
        "model_input_level": "FULL",
        "assessment_id": assessment,
        **changes,
    }
    record_provider_decision(c, ProviderDecision(**values))


def test_a_clean_recent_assessment_and_owner_decision_admit_the_provider(
    connection: Connection[Any],
) -> None:
    assessment = _assessment(connection, "REFUTED")
    _admit(connection, assessment)
    for operation in ("CANONICAL", "MODEL_INPUT"):
        assert provider_permission(connection, CODE, operation).level == "FULL"
    recorded = connection.execute(
        "SELECT assessment_id FROM football.provider_admission_decisions "
        "WHERE provider_code=%s ORDER BY control_seq DESC LIMIT 1",
        (CODE,),
    ).fetchone()
    assert recorded == (UUID(assessment),)
    # Once admitted, a decision cites no assessment; lowering it stays possible.
    with pytest.raises(ProviderDecisionError, match="admits a new provider"):
        _admit(connection, assessment)
    _admit(connection, None, state="RESTRICTED", canonical_level="STAGING_ONLY",
           model_input_level="NONE")  # fmt: skip
    assert provider_permission(connection, CODE, "CANONICAL").level == "STAGING_ONLY"


@pytest.mark.parametrize(
    ("assessment", "decision", "finding"),
    [
        (None, {}, None),
        ({"verified": 99}, {}, None),
        ({"age": "8 days"}, {}, None),
        ({"kind": "INCREMENTAL"}, {}, None),
        ({"provider": "another_source"}, {}, None),
        ({}, {}, "SUSPECTED"),
        ({}, {}, "DISPUTED"),
        ({}, {"evidence": {"owner_decision": " "}}, None),
        ({}, {"evidence": {"note": "nobody approved this"}}, None),
        ({}, {"cause": "LICENSING"}, None),
    ],
)
def test_anything_less_keeps_the_provider_staging_only(
    connection: Connection[Any],
    assessment: dict[str, Any] | None,
    decision: dict[str, Any],
    finding: str | None,
) -> None:
    identity = None if assessment is None else _assessment(connection, finding, **assessment)
    with pytest.raises(ProviderDecisionError):
        _admit(connection, identity, **decision)
    assert provider_permission(connection, CODE, "CANONICAL").level == "STAGING_ONLY"


def test_republished_feeds_never_corroborate_each_other(connection: Connection[Any]) -> None:
    def same(first: str, second: str) -> bool:
        row = connection.execute(
            "SELECT football.same_provider_feed(%s,%s)", (first, second)
        ).fetchone()
        assert row is not None
        return bool(row[0])

    assert same("soccervital", "api_football") and same("flashscore", "soccerway")
    assert not same("soccervital", "soccerway") and not same("api_football", "pitchapi")
