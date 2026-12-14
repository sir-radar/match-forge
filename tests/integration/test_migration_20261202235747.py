"""Keep incomplete final observations without opening a false result quarantine."""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from football.product import fixture_reconciliation, operational_identity, operational_store
from football.product.operational_provider_sync import OperationalProviderSync

from tests.integration.test_operational_provider_sync import (
    _finished_with_history,
    _quarantine_state,
)
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261202232536"
VERSION = "20261202235747"
# This schema predates football.season_redirects (20261207183414); with no redirects
# every season is its own root, which the current fixture-identity code reads.
SEASON_ROOT = """CREATE FUNCTION football.product_season_root(season uuid)
RETURNS uuid LANGUAGE sql STABLE AS $$ SELECT season $$"""
# It also predates provider_may_write_fixture (20261214054255), which the current writers
# consult; every provider of this test may write.
MAY_WRITE = """CREATE FUNCTION football.provider_may_write_fixture(p_code text, p_match uuid,
    p_snapshot uuid) RETURNS boolean LANGUAGE sql STABLE AS $$ SELECT true $$"""


def test_scoreless_final_observations_are_retained_without_displacing_a_score(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # This schema predates product_fixture_successors (20261206043000). With no
    # successors, routing returns the fixture itself and nothing is consolidated.
    monkeypatch.setattr(operational_store, "served_fixture_for", lambda _c, fixture, _k: fixture)
    monkeypatch.setattr(fixture_reconciliation, "consolidate_hidden_finals", lambda *_a, **_k: [])
    # It also predates the kickoff correction ledger (20261206120004) the official
    # kickoff guard reads; this test records no official kickoff decision.
    monkeypatch.setattr(operational_identity, "conflicts_with_official_kickoff", lambda *_a: False)
    with isolated_database(PREVIOUS) as url:
        with psycopg.connect(url) as connection:
            connection.execute(SEASON_ROOT)
            connection.execute(MAY_WRITE)
            _, fixture_id, snapshot_id, finished = _finished_with_history(connection, tmp_path)
            assert _quarantine_state(connection, fixture_id) == (False, True)
        _migrate(url, "up-to", VERSION)
        with psycopg.connect(url) as connection:
            sync = OperationalProviderSync(
                connection, tmp_path, provider_code="pitchapi", minimum_interval_seconds=0
            )
            # The existing provider writer still admits this observation shape.
            scoreless = replace(
                finished,
                home_score=None,
                away_score=None,
                source_updated_at=None,
                observed_at=finished.observed_at + timedelta(minutes=10),
            )
            assert sync._store_observation(scoreless, snapshot_id, fixture_id)
            assert _quarantine_state(connection, fixture_id) == (False, True)

            revised = replace(
                finished,
                away_score=3,
                source_updated_at=None,
                observed_at=finished.observed_at + timedelta(minutes=20),
            )
            assert sync._store_observation(revised, snapshot_id, fixture_id)
            assert _quarantine_state(connection, fixture_id) == (True, False)

            refreshed = replace(scoreless, observed_at=finished.observed_at + timedelta(minutes=30))
            assert not sync._store_observation(refreshed, snapshot_id, fixture_id)
            assert connection.execute(
                "SELECT disagreeing_finals -> 0 ->> 'away' FROM football.product_result_disputes "
                "WHERE fixture_id=%s",
                (fixture_id,),
            ).fetchone() == ("3",)
            assert _quarantine_state(connection, fixture_id) == (True, False)
