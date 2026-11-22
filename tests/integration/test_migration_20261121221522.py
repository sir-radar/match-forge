"""Official-source registry upgrade (migration 20261121221522, issue #441).

The migration is declared DATA_MUTATION because it inserts the default
discovery-settings row while migrating. These tests prove that this insert is
the only data written, that existing sync runs and lanes are unchanged for the
previous build, and that the new runtime rules hold.
"""

from __future__ import annotations

import psycopg
import pytest
from psycopg.types.json import Jsonb

from tests.integration.test_external_prediction_recovery import report_database
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

__all__ = ["report_database"]

PREVIOUS = "20261121200007"
VERSION = "20261121221522"
# Every sync type the previous build writes, with and without a source.
PREVIOUS_TYPES = (
    "MVP_SYNC",
    "OPENFOOTBALL",
    "FOOTBALL_DATA_UK",
    "HISTORY_BACKFILL",
    "FORECAST_REFRESH",
    "CONTEXT_REPORTS",
    "PUBLIC_REPORTS",
    "EXTERNAL_PREDICTIONS",
    "EXTERNAL_PREDICTION_SETTLEMENT",
    "FOTMOB_SYNC",
    "PITCHAPI_SYNC",
    "ALL_DATA",
    "MANUAL_BACKUP",
    "STORAGE_LIFECYCLE",
    "RESULT_RECOVERY",
    "RIVALRY_MAINTENANCE",
)
PARAMETERS = ({}, {"source": "manual_import"}, {"source": ""})
# Finished runs hold no lane, so every type can be inserted side by side. Sync-run
# control triggers need each insert in its own transaction, hence autocommit.
RUN = """INSERT INTO football.product_sync_runs (sync_type, status, error_message, finished_at)
    VALUES (%s, 'FAILED', 'test run', clock_timestamp()) RETURNING run_id"""


def lanes(connection: psycopg.Connection) -> dict[tuple[str, str], list[str] | None]:
    return {
        (sync_type, str(parameters)): connection.execute(
            "SELECT football.sync_run_lanes(%s, %s)", (sync_type, Jsonb(parameters))
        ).fetchone()[0]
        for sync_type in PREVIOUS_TYPES
        for parameters in PARAMETERS
    }


def test_upgrade_writes_only_the_default_settings_row_and_keeps_previous_behaviour():
    with isolated_database(PREVIOUS) as url:
        with psycopg.connect(url, autocommit=True) as c:
            existing = [c.execute(RUN, (t,)).fetchone()[0] for t in ("MVP_SYNC", "FOTMOB_SYNC")]
            before = lanes(c)
            runs = c.execute("SELECT count(*) FROM football.product_sync_runs").fetchone()
        _migrate(url, "up-to", VERSION)
        with psycopg.connect(url, autocommit=True) as c:
            assert c.execute(
                "SELECT singleton, discovery_enabled, discovery_interval_hours,"
                " discovery_max_candidates, catalog_sha256, catalog_reconciled_at"
                " FROM football.official_source_settings"
            ).fetchall() == [(True, False, 168, 25, None, None)]
            for table in ("publishers", "scopes", "events", "snapshots"):
                assert c.execute(
                    f"SELECT count(*) FROM football.official_source_{table}"  # noqa: S608
                ).fetchone() == (0,)
            assert c.execute("SELECT count(*) FROM football.product_sync_runs").fetchone() == runs
            assert c.execute(
                "SELECT count(*) FROM football.product_sync_runs WHERE run_id = ANY(%s)",
                (existing,),
            ).fetchone() == (2,)
            # The previous build's sync types still insert and keep their lanes.
            for sync_type in PREVIOUS_TYPES:
                c.execute(RUN, (sync_type,))
            assert lanes(c) == before


def test_official_sources_runs_have_their_own_lanes(report_database):
    with psycopg.connect(report_database, autocommit=True) as c:
        c.execute(RUN, ("OFFICIAL_SOURCES",))
        lane = "SELECT football.sync_run_lanes('OFFICIAL_SOURCES', %s)"
        assert c.execute(lane, (Jsonb({"source": "fa", "official_scope": "wsl"}),)).fetchone() == (
            ["OFFICIAL_SOURCE:fa/wsl"],
        )
        assert c.execute(lane, (Jsonb({}),)).fetchone() == (["OFFICIAL_SOURCES:catalog"],)
        assert c.execute(lane, (Jsonb({"source_operation": "discovery"}),)).fetchone() == (
            ["OFFICIAL_SOURCES:discovery"],
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute(RUN, ("NOT_A_SYNC_TYPE",))


def test_settings_stay_a_singleton_and_events_are_append_only(report_database):
    with psycopg.connect(report_database) as c:
        with pytest.raises(psycopg.errors.UniqueViolation):
            c.execute("INSERT INTO football.official_source_settings DEFAULT VALUES")
        c.rollback()
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute("INSERT INTO football.official_source_settings (singleton) VALUES (false)")
        c.rollback()
        c.execute(
            "INSERT INTO football.official_source_events (publisher_code, action, actor, reason)"
            " VALUES ('fa', 'PROPOSED', 'owner', 'test')"
        )
        c.commit()
        for statement in (
            "UPDATE football.official_source_events SET reason = 'x'",
            "DELETE FROM football.official_source_events",
            "TRUNCATE football.official_source_events",
        ):
            with pytest.raises(psycopg.Error):
                c.execute(statement)
            c.rollback()
