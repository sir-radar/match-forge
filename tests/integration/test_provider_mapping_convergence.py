"""#931: provider mapping does not depend on which provider listed a match first.

A Soccerway native held before its fixture was admitted binds once another provider's
admission makes it resolvable; a refusal is not replayed until something changes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
from football.product.mapping_convergence import converge_provider_mappings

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

    # Held after the fixture's last change: the decision is current, nothing is due.
    assert converge_provider_mappings(sync)["proposed"] == 0
    assert _bindings(connection, native) == []

    _admitted_by_another_provider(connection, target)
    result = converge_provider_mappings(sync)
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
