"""Keep incomplete final observations without opening a false result quarantine."""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from football.product import fixture_reconciliation, operational_store
from football.product.operational_provider_sync import OperationalProviderSync

from tests.integration.test_operational_provider_sync import (
    _finished_with_history,
    _quarantine_state,
)
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261202232536"
VERSION = "20261202235747"


def test_scoreless_final_observations_are_retained_without_displacing_a_score(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with isolated_database(PREVIOUS) as url:
        with psycopg.connect(url) as connection, monkeypatch.context() as patch:
            # Seeding runs today's writer on the old schema: before fixture lineage
            # (20261206043000) every fixture served itself.
            patch.setattr(operational_store, "served_fixture_for", lambda _c, f, _k: f)
            patch.setattr(fixture_reconciliation, "consolidate_hidden_finals", lambda *_a, **_k: [])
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
