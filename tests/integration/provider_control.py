"""Test fixtures: providers admitted the way the provider control rollout admitted them.

From migration 20261205024733 every newly registered provider starts RESTRICTED with
canonical STAGING_ONLY and model input NONE, and no runtime path can raise it until
assessments exist (docs/architecture/provider-integrity-center.md). Production providers
received a baseline decision (CONDITIONAL, FULL/FULL) when the migration ran. A disposable
test database has no providers at that point, so it recreates that state:

* ``install_rollout_baseline`` adds a test-only trigger to a disposable database that gives
  every provider registered there the rollout baseline, so tests of other behaviour keep
  exercising canonical writes. A transaction that tests the new-provider rule opts out
  with ``SET LOCAL matchforge.test_provider_onboarding = 'strict'``. It is installed by
  ``conftest.py`` and by ``_migrate(url, "up")``; a database migrated to an earlier
  version (migration tests) never gets it.
* ``admit_provider`` registers one provider and gives it the baseline explicitly.
* ``install_test_seeds`` lets test *files* seed product fixtures and observations directly.
  From migration 20261214082708 the database refuses a fixture write that names no source.
  Application code stays refused in every integration test: ``mark_test_seeds`` marks only
  a statement whose immediate caller is a file under ``tests/``, and the replaced
  ``refuse_protected_write`` excuses only a marked statement. ``enforced()`` turns the
  marking off for a test of the refusal itself.

The first two append the decision with triggers suspended (``session_replication_role = replica``,
superuser only), exactly as the rollout appended it before the transition trigger existed.
Nothing here exists in an operating database.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from typing import Any

import psycopg
from football.product.domain import stable_id
from psycopg import Connection
from psycopg.pq import TransactionStatus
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


# Kept outside the football schema: V3 role provisioning hands every football routine to
# the non-superuser owner role, and this one must keep suspending triggers.
_TRIGGER = """
CREATE SCHEMA IF NOT EXISTS matchforge_test;
CREATE OR REPLACE FUNCTION matchforge_test.rollout_baseline() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, football SET session_replication_role = replica AS $test$
BEGIN
    IF current_setting('matchforge.test_provider_onboarding', true) = 'strict' THEN
        RETURN NULL;
    END IF;
    {baseline};
    RETURN NULL;
END
$test$;
DROP TRIGGER IF EXISTS zz_test_rollout_baseline ON football.providers;
CREATE TRIGGER zz_test_rollout_baseline AFTER INSERT ON football.providers
    FOR EACH ROW EXECUTE FUNCTION matchforge_test.rollout_baseline();
""".format(
    baseline=_BASELINE.strip()
    .replace("%(code)s", "NEW.code")
    .replace("%(evidence)s", '\'{"basis": "test rollout baseline trigger"}\'')
)


def install_rollout_baseline(connection: Connection[Any]) -> None:
    """Give every provider later registered in this disposable database the baseline."""
    with connection.transaction():
        connection.execute(_TRIGGER)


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


def rename_provider(connection: Connection[Any], old: str, new: str) -> None:
    """Give a test provider another code, as if it had been registered under it.

    Provider codes are immutable once the control ledger cites them, so the ledger rows
    move with the code while triggers are suspended (disposable databases only).
    """
    with connection.transaction():
        connection.execute("SET LOCAL session_replication_role = replica")
        connection.execute(
            "UPDATE football.provider_admission_decisions SET provider_code = %s "
            "WHERE provider_code = %s",
            (new, old),
        )
        connection.execute("UPDATE football.providers SET code = %s WHERE code = %s", (new, old))
        connection.execute("SET LOCAL session_replication_role = origin")


def last_effect(connection: Connection[Any]) -> int:
    """The newest effect journal entry, to read only the changes a step makes after it."""
    row = connection.execute("SELECT max(effect_id) FROM football.product_fixture_effects")
    found = row.fetchone()
    return int(found[0] or 0) if found else 0


def fixture_attributions(connection: Connection[Any], fixture_id: Any, after: int = 0) -> list[str]:
    """How the effect journal attributed each change to the fixture, oldest first."""
    return [
        row[0]
        for row in connection.execute(
            """SELECT attribution FROM football.product_fixture_effects
               WHERE fixture_id=%s AND effect_id>%s ORDER BY effect_id""",
            (fixture_id, after),
        ).fetchall()
    ]


_SEEDS = """
DO $install$ BEGIN
    IF to_regprocedure('football.refuse_protected_write(text)') IS NULL THEN RETURN; END IF;
    CREATE OR REPLACE FUNCTION football.refuse_protected_write(p_message text) RETURNS void
    LANGUAGE plpgsql SET search_path = pg_catalog, football AS $test$
    BEGIN
        IF current_setting('matchforge.test_seed', true) = 'on' THEN RETURN; END IF;
        RAISE EXCEPTION '%', p_message USING ERRCODE = 'check_violation';
    END
    $test$;
END $install$
"""
_SEEDED = re.compile(
    r"(INSERT\s+INTO|UPDATE|DELETE\s+FROM|TRUNCATE)\s+(TABLE\s+)?(football\.)?"
    r"(product_fixtures|product_team_match_history|product_provider_fixture_observations)\b",
    re.IGNORECASE,
)
_TESTS = str(Path(__file__).resolve().parents[1])
_PSYCOPG = str(Path(psycopg.__file__).resolve().parent)
_enforced = False


def install_test_seeds(connection: Connection[Any]) -> None:
    """Let statements marked as test seeds name no source in this disposable database."""
    with connection.transaction():
        connection.execute(_SEEDS)


@contextmanager
def enforced() -> Iterator[None]:
    """Hold the test file's own statements to the rule too."""
    global _enforced
    previous, _enforced = _enforced, True
    try:
        yield
    finally:
        _enforced = previous


def _called_from_tests() -> bool:
    frame = sys._getframe(2)
    while frame is not None and frame.f_code.co_filename.startswith(_PSYCOPG):
        frame = frame.f_back  # type: ignore[assignment]
    return frame is not None and frame.f_code.co_filename.startswith(_TESTS)


def mark_test_seeds() -> None:
    """Mark the protected-table statements that a test file itself executes."""

    def marking(original: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(original)
        def run(self: psycopg.Cursor[Any], query: Any, *args: Any, **kwargs: Any) -> Any:
            text = query if isinstance(query, str) else (
                query.decode() if isinstance(query, bytes) else query.as_string(self)
            )  # fmt: skip
            if _enforced or not _SEEDED.search(text) or not _called_from_tests():
                return original(self, query, *args, **kwargs)
            marker = psycopg.Cursor(self.connection)
            execute(marker, "SELECT set_config('matchforge.test_seed', 'on', false)")
            try:
                return original(self, query, *args, **kwargs)
            finally:
                if self.connection.info.transaction_status != TransactionStatus.INERROR:
                    execute(marker, "SELECT set_config('matchforge.test_seed', '', false)")

        return run

    execute = psycopg.Cursor.execute
    if hasattr(execute, "__wrapped__"):
        return
    psycopg.Cursor.execute = marking(execute)  # type: ignore[method-assign]
    psycopg.Cursor.executemany = marking(psycopg.Cursor.executemany)  # type: ignore[method-assign]


if __name__ == "__main__":  # For the Go database tests' disposable database.
    from tests.integration.database_isolation import IsolationPolicy, install

    # Only a database the harness proved disposable for this run can get the exemption.
    install(IsolationPolicy.from_environment())
    with psycopg.connect(sys.argv[1]) as target:
        install_test_seeds(target)
