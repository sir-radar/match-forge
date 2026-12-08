"""#931: provider mapping does not depend on which provider listed a match first.

A native held before its fixture was admitted binds once another provider's admission
makes it resolvable; a refusal backs off until something changes; passes never overlap.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
from football.product.mapping_convergence import (
    CONVERGENCE_LOCK,
    _record_attempt,
    converge_all_providers,
    converge_provider_mappings,
)

from tests.integration.test_migration_20261202122241 import _decide
from tests.integration.test_soccerway_recovery import (
    connection,  # noqa: F401 - pytest fixture
    isolate_score_backfill,  # noqa: F401 - pytest fixture
)
from tests.integration.test_v3_held_mapping_reassessment import (
    _bindings,
    _hold,
    _prepared,
    _scalar,
    _state,
)


def _admitted_by_another_provider(db: psycopg.Connection[Any], fixture: Any) -> None:
    """The fixture changes after the native's hold, as when another provider admits it."""
    db.execute(
        "UPDATE football.product_fixtures SET updated_at=clock_timestamp() WHERE fixture_id=%s",
        (fixture,),
    )
    db.commit()


def test_held_native_binds_after_another_provider_admits_its_fixture(
    connection: psycopg.Connection[Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    sync, fixtures, rows = _prepared(connection, tmp_path)
    target = fixtures[-1]
    providers = """SELECT count(DISTINCT provider_id) FROM football.match_provider_mappings
                   WHERE match_id=%s AND valid_to IS NULL"""
    before = _scalar(connection, providers, target)
    native = _hold(sync, "held-before-admission", rows[-1])
    _admitted_by_another_provider(connection, target)

    # The provider-agnostic pass reaches it without a provider-specific hook.
    result = converge_all_providers(connection, tmp_path)["providers"]["soccerway"]
    assert (result["proposed"], result["bound"], result["declined"]) == (1, 1, 0)
    assert _bindings(connection, native) == [(target,)]
    assert _state(connection, native) == ("ACCEPTED", target)
    # The existing provider keeps its mapping; the fixture gains one more provider.
    assert _scalar(connection, providers, target) == before + 1
    assert _scalar(connection, "SELECT count(*) FROM football.product_fixtures") == len(fixtures)

    # Replay is idempotent: the bound native is never proposed again.
    decisions = "SELECT count(*) FROM football.product_provider_mapping_decisions"
    recorded = _scalar(connection, decisions)
    assert converge_provider_mappings(sync)["proposed"] == 0
    assert _scalar(connection, decisions) == recorded


def test_a_refusal_backs_off_until_its_fixture_changes(
    connection: psycopg.Connection[Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    sync, fixtures, rows = _prepared(connection, tmp_path)
    native = _hold(sync, "held-refused", rows[-1])
    # A refused attempt was recorded after the fixture's last change.
    _record_attempt(sync, native, "RESOLVER_DECLINED")
    connection.execute(
        """UPDATE football.product_provider_refresh_state
           SET next_attempt_at=clock_timestamp()-interval '1 second'
           WHERE resource_name=%s""",
        (f"convergence:{native}",),
    )
    connection.commit()
    assert converge_provider_mappings(sync)["proposed"] == 0
    # Another provider admits or corrects the fixture: the native is due again.
    _admitted_by_another_provider(connection, fixtures[-1])
    result = converge_provider_mappings(sync)
    assert (result["proposed"], result["bound"]) == (1, 1)
    assert (
        _scalar(
            connection,
            """SELECT failed_requests FROM football.product_provider_refresh_state
           WHERE resource_name=%s""",
            f"convergence:{native}",
        )
        == 0
    )


def test_a_concurrent_pass_is_skipped(
    connection: psycopg.Connection[Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    other = psycopg.connect(connection.info.dsn, password=connection.info.password)
    try:
        other.execute("SELECT pg_advisory_lock(hashtextextended(%s,0))", (CONVERGENCE_LOCK,))
        assert converge_all_providers(connection, tmp_path)["skipped"] == "CONCURRENT_PASS"
    finally:
        other.close()
    assert "providers" in converge_all_providers(connection, tmp_path)


def test_suspended_provider_is_not_converged(
    connection: psycopg.Connection[Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    sync, fixtures, rows = _prepared(connection, tmp_path)
    native = _hold(sync, "held-suspended", rows[-1])
    _admitted_by_another_provider(connection, fixtures[-1])
    _decide(connection, "soccerway", "SUSPENDED")
    connection.commit()
    assert converge_provider_mappings(sync)["skipped"].startswith("CANONICAL_")
    assert _bindings(connection, native) == []
