"""Test fixture: a provider admitted the way the provider control rollout admitted them.

From migration 20261202232930 every newly registered provider starts RESTRICTED with
canonical STAGING_ONLY and model input NONE, and no runtime path can raise it until
assessments exist (docs/architecture/provider-integrity-center.md). Production providers
received a baseline decision (CONDITIONAL, FULL/FULL) when the migration ran. A disposable
test database has no providers at that point, so tests that exercise canonical writes
recreate that state here. The decision is appended with triggers suspended
(``session_replication_role = replica``, superuser only), exactly as the rollout appended
it before the transition trigger existed; nothing else changes.
"""

from __future__ import annotations

from typing import Any

from football.product.domain import stable_id
from psycopg import Connection
from psycopg.types.json import Jsonb

_BASELINE = """
WITH provider AS (
    SELECT code, control_seq FROM football.providers WHERE code = %(code)s FOR NO KEY UPDATE
), decision AS (
    INSERT INTO football.provider_admission_decisions (
        provider_code, kind, channel, scope_kind, scope_value, state, canonical_level,
        model_input_level, cause, origin, actor, reason, evidence, previous_decision_id,
        expected_control_seq, control_seq, effective_before, effective_after)
    SELECT provider.code, 'TRUST', 'ALL', 'PROVIDER', '*', 'CONDITIONAL', 'FULL', 'FULL',
           'BASELINE', 'MIGRATION', 'test:rollout-baseline',
           'Test fixture: admitted as at the provider control rollout.', %(evidence)s,
           (SELECT d.decision_id FROM football.provider_admission_decisions d
            WHERE d.provider_code = provider.code AND d.kind = 'TRUST'
              AND d.scope_kind = 'PROVIDER'
            ORDER BY d.control_seq DESC NULLS LAST, d.decided_at DESC LIMIT 1),
           provider.control_seq, nextval('football.provider_control_seq'),
           football.provider_permission_summary(provider.code),
           football.provider_permission_summary(provider.code, jsonb_build_object(
               'provider_code', provider.code, 'kind', 'TRUST', 'channel', 'ALL',
               'scope_kind', 'PROVIDER', 'scope_value', '*', 'state', 'CONDITIONAL',
               'canonical_level', 'FULL', 'model_input_level', 'FULL'))
    FROM provider
    RETURNING control_seq
)
UPDATE football.providers SET control_seq = decision.control_seq
FROM decision WHERE code = %(code)s
"""


def admit_provider(
    connection: Connection[Any],
    code: str,
    *,
    name: str | None = None,
    source_type: str = "manual",
    provider_id: Any = None,
) -> str:
    """Register ``code`` if needed and give it the rollout baseline; returns its id."""
    with connection.transaction():
        # A failure rolls the savepoint back, which also undoes this setting.
        connection.execute("SET LOCAL session_replication_role = replica")
        connection.execute(
            "INSERT INTO football.providers (id, code, name, source_type) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (code) DO NOTHING",
            (provider_id or stable_id("provider", code), code, name or code, source_type),
        )
        connection.execute(
            _BASELINE,
            {"code": code, "evidence": Jsonb({"basis": "test fixture rollout baseline"})},
        )
        connection.execute("SET LOCAL session_replication_role = origin")
    row = connection.execute("SELECT id::text FROM football.providers WHERE code = %s", (code,))
    found = row.fetchone()
    assert found is not None
    return str(found[0])
