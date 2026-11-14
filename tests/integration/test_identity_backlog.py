from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import psycopg
import pytest
from football.product import identity_evidence as evidence
from football.product.identity_backlog import build
from psycopg import Connection

from tests.integration.test_operational_provider_sync import seed_reviewed_operational_fixture

DATABASE_URL = os.environ["TEST_DATABASE_URL"]


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    with (
        psycopg.connect(DATABASE_URL) as database_connection,
        database_connection.transaction(force_rollback=True),
    ):
        yield database_connection


def _identity_state(connection: Connection[Any]) -> tuple[Any, ...]:
    row = connection.execute(
        """SELECT (SELECT count(*) FROM football.team_provider_mappings),
                  (SELECT count(*) FROM football.competition_provider_mappings),
                  (SELECT count(*) FROM football.product_identity_admissions),
                  (SELECT count(*) FROM football.fixture_identity_resolutions),
                  (SELECT count(*) FROM football.product_team_match_history)"""
    ).fetchone()
    assert row is not None
    return tuple(row)


def test_backlog_is_read_only_and_plans_only_evidence_backed_bindings(
    connection: Connection[Any], tmp_path: Path
) -> None:
    seed_reviewed_operational_fixture(connection, tmp_path)
    before = _identity_state(connection)

    result = build(connection, "pitchapi", [])

    assert _identity_state(connection) == before
    # Trusted mappings are anchors, never scoring targets.
    assert result["team_evidence"] == []
    assert {"plan", "blocked", "duplicate_worklist", "summary"} <= result.keys()
    for request in result["plan"]:
        assert request["action"] == "RESOLVE_DUPLICATE"
        assert all(item["change"] != "NEW" for item in request["binds"])


def test_one_anchored_exact_kickoff_match_is_evidence_but_never_admits(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, fixture_id, _, snapshot_id, live, _, _ = seed_reviewed_operational_fixture(
        connection, tmp_path
    )
    # Same name, kickoff and trusted opponent under a different, unmapped provider ID.
    twin = replace(live, provider_match_id="m_Twin01", provider_home_team_id="t_Twin01")
    assert sync._store_observation(twin, snapshot_id, None)
    observations = evidence.load_observations(connection, "pitchapi")
    mappings = evidence.load_team_mappings(connection, "pitchapi")
    competitions = evidence.load_competition_mappings(connection, "pitchapi")
    index = evidence.load_fixture_index(connection, observations)
    anchors = {
        key: item.canonical_id
        for key, rows in mappings.items()
        for item in rows
        if item.current and item.trusted
    }
    assert {"t_Home01", "t_Away01"} <= anchors.keys()

    found = evidence.collect_team_evidence(
        "t_Twin01",
        [item for item in observations if item.provider_match_id == "m_Twin01"],
        index,
        anchors,
        {},
        {key: value.canonical_id for key, value in competitions.items()},
    )

    assert [item.fixture_id for item in found.supports] == [fixture_id]
    support = found.supports[0]
    assert support.anchored and support.side == "HOME"
    assert support.target == anchors["t_Home01"]
    candidate = evidence.ProviderMapping(
        "t_Twin01", fixture_id, anchors["t_Home01"], False, True, "deterministic", True
    )
    assert evidence.classify(candidate, found)["reason"] == "INSUFFICIENT_REPEATED_EVIDENCE"
