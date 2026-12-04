"""The existing result worker sees only actionable fixtures after migration."""

from pathlib import Path

import psycopg
import pytest
from football.product.result_recovery import RecoveryRequest, due_fixtures

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_result_recovery import RETRYING, ApiFootballWorld
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261202235747"
VERSION = "20261204072253"


def test_recovery_reader_and_existing_ingestion_across_schema_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url) as connection:
        world = ApiFootballWorld(connection, tmp_path, monkeypatch, {931: (RETRYING, "PST")})
        fixture = world.fixture(931)
        request = RecoveryRequest(1, fixture_id=fixture)
        assert [row.fixture_id for row in due_fixtures(connection, "api_football", request)] == [
            fixture
        ]
        connection.commit()

        _migrate(url, "up-to", VERSION)
        assert due_fixtures(connection, "api_football", request) == []
        assert connection.execute(
            "SELECT recovery_reason FROM football.product_result_recovery_inventory "
            "WHERE fixture_id=%s",
            (fixture,),
        ).fetchone() == ("AWAITING_RESCHEDULE",)

        # The existing provider writer and exact result-recovery reader still work.
        scheduled = ApiFootballWorld(connection, tmp_path, monkeypatch, {932: (RETRYING, "NS")})
        pending = scheduled.fixture(932)
        assert [row.fixture_id for row in due_fixtures(connection, "api_football", request)] == []
        assert [
            row.fixture_id
            for row in due_fixtures(
                connection, "api_football", RecoveryRequest(1, fixture_id=pending)
            )
        ] == [pending]
