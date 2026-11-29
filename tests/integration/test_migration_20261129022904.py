"""R09_STATS: retained Football-Data statistics become typed observations.

The scoped worker publishes through the owner routine without a table grant; only
qualified bindings publish; missing stays missing (zero is a value); the availability
time is the acquisition time of the bytes; a re-run and a later identical download
write nothing; the rows are append-only; lineage from another provider is refused.
"""

from __future__ import annotations

import hashlib
import os
import secrets
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from football.product.fixture_statistics import publish_football_data_statistics
from football.product.football_data_uk import parse_csv_resource
from football.product.historical_backfill import HistoricalBackfillStore
from football.product.historical_manifest import publish_manifest
from football.product.identity_admission import admit_provider_mappings
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from scripts import v3_roles
from tests.integration.test_team_identity_correction import isolated_database

PREFIX = f"mf_s{os.getpid()}_"
PATH = "mmz4281/1617/E0.csv"
HEADER = "Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,Referee,HC,AC,HY,AY,HR,AR\n"
ROWS = (
    "E0,01/10/2016,Stat Home,Stat Away,2,1,M Dean,7,3,2,1,0,1\n"
    # Zero corners are a value; blank cards and referee are missing, never zero.
    "E0,08/10/2016,Zero Home,Zero Away,0,0,,0,0,,,,\n"
    # One side missing publishes nothing for that metric.
    "E0,15/10/2016,Half Home,Half Away,1,1,,4,,1,2,0,0\n"
)


def _resource(
    connection: psycopg.Connection[Any],
    store: HistoricalBackfillStore,
    root: Path,
    payload: bytes,
    acquired_at: datetime,
    path: str = PATH,
) -> tuple[Any, list[Any]]:
    digest = hashlib.sha256(payload).hexdigest()
    manifest = publish_manifest(
        root,
        provider="football_data_uk",
        source_identity=f"https://www.football-data.co.uk/{path}",
        source_revision=digest,
        acquired_at=acquired_at,
        resources=[(path, f"football_data_uk/2016-2017/{digest}.csv", payload)],
    )
    snapshot = store.ensure_snapshot(
        source_identity=f"https://www.football-data.co.uk/{path}",
        source_revision=digest,
        acquired_at=acquired_at,
        manifest_path=manifest,
    )
    store.record_resource(
        snapshot_id=snapshot,
        provider_path=path,
        payload=payload,
        media_type="text/csv",
        acquired_at=acquired_at,
    )
    return snapshot, parse_csv_resource(payload, source_path=path, season="2016-2017")


@pytest.fixture
def scoped(tmp_path: Path) -> Iterator[tuple[str, str, Path, datetime]]:
    """An isolated migrated database with one imported, admitted Football-Data season
    and the V3 scoped roles; yields the bootstrap URL and the worker URL."""
    passwords = {
        n: secrets.token_hex(16) for n, s in v3_roles.load_matrix()["roles"].items() if s["login"]
    }
    acquired = datetime(2026, 11, 20, 3, tzinfo=UTC)
    with isolated_database() as url:
        with psycopg.connect(url) as c:
            store = HistoricalBackfillStore(
                c, "football_data_uk", "Football-Data.co.uk", "test-fd-stats", data_root=tmp_path
            )
            snapshot, matches = _resource(c, store, tmp_path, (HEADER + ROWS).encode(), acquired)
            for match in matches:
                assert store.import_match(match, snapshot, acquired) == "inserted"
            c.commit()
            admit_provider_mappings(c, tmp_path, "football_data_uk", snapshot)
            c.commit()
        matrix = v3_roles.load_matrix()
        with psycopg.connect(url, autocommit=True) as admin:
            bootstrap = str(admin.execute("SELECT current_user").fetchone()[0])  # type: ignore[index]
            v3_roles.run(admin, v3_roles.provision_statements(matrix, PREFIX, bootstrap, passwords))
            # Definer-only (direct_writes false): no runtime holds a table write grant.
            assert admin.execute(
                "SELECT has_table_privilege(%s, 'football.fixture_statistic_observations',"
                " 'INSERT')",
                (f"{PREFIX}matchforge_worker",),
            ).fetchone() == (False,)
        worker = make_conninfo(
            url, user=f"{PREFIX}matchforge_worker", password=passwords["matchforge_worker"]
        )
        try:
            yield url, worker, tmp_path, acquired
        finally:
            with psycopg.connect(url, autocommit=True) as admin:
                v3_roles.run(admin, v3_roles.rollback_statements(matrix, PREFIX, bootstrap))


def _observations(url: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(url) as c:
        return c.execute(
            """SELECT h.home_goals, o.metric, o.home_value, o.away_value, o.text_value,
                      o.definition, o.period, o.known_at, o.original
               FROM football.fixture_statistic_observations o
               JOIN football.product_team_match_history h ON h.fixture_id = o.fixture_id
               ORDER BY h.kickoff_at, o.metric"""
        ).fetchall()


def test_worker_publishes_qualified_statistics_idempotently(
    scoped: tuple[str, str, Path, datetime],
) -> None:
    url, worker, root, acquired = scoped
    with psycopg.connect(worker) as c:
        assert c.execute("SELECT current_user").fetchone()[0].endswith("matchforge_worker")  # type: ignore[index]
        first = publish_football_data_statistics(c, root)
    assert first["bindings"] == {"QUALIFIED": 3}
    assert first["observations_written"] == 7
    assert first["metrics"]["corners"] == {"OFFERED": 2, "PARTIAL": 1}
    assert first["metrics"]["yellow_cards"] == {"MISSING": 1, "OFFERED": 2}
    rows = _observations(url)
    assert [(r[0], r[1], r[2], r[3], r[4]) for r in rows] == [
        (2, "corners", 7, 3, None),
        (2, "red_cards", 0, 1, None),
        (2, "referee", None, None, "M Dean"),
        (2, "yellow_cards", 2, 1, None),
        (0, "corners", 0, 0, None),
        (1, "red_cards", 0, 0, None),
        (1, "yellow_cards", 1, 2, None),
    ]
    assert {r[7] for r in rows} == {acquired}
    assert {r[6] for r in rows} == {"FULL_MATCH"}
    with psycopg.connect(url) as c:
        assert c.execute(
            "SELECT DISTINCT capture_state FROM football.fixture_statistic_observations"
        ).fetchall() == [("FINAL",)]
    assert rows[0][5] == "football_data_uk:HC/AC" and rows[0][8] == {"HC": "7", "AC": "3"}
    with psycopg.connect(worker) as c:
        again = publish_football_data_statistics(c, root)
    assert again["observations_offered"] == 7 and again["observations_written"] == 0
    assert len(_observations(url)) == len(rows)


def test_a_later_identical_download_keeps_the_first_known_time(
    scoped: tuple[str, str, Path, datetime],
) -> None:
    url, worker, root, acquired = scoped
    with psycopg.connect(worker) as c:
        publish_football_data_statistics(c, root)
    later = datetime(2026, 11, 27, 3, tzinfo=UTC)
    corrected = (HEADER + ROWS.replace(",7,3,2,1,0,1", ",8,3,2,1,0,1")).encode()
    with psycopg.connect(url) as c:
        store = HistoricalBackfillStore(
            c, "football_data_uk", "Football-Data.co.uk", "test-fd-stats", data_root=root
        )
        snapshot, matches = _resource(c, store, root, corrected, later)
        for match in matches:
            store.import_match(match, snapshot, later)
        c.commit()
    with psycopg.connect(worker) as c:
        report = publish_football_data_statistics(c, root)
    # Only the changed corner count is new evidence, known from the later download.
    assert report["observations_written"] == 1
    with psycopg.connect(url) as c:
        known = c.execute(
            """SELECT home_value, known_at FROM football.fixture_statistic_observations
               WHERE metric = 'corners' AND home_value IN (7, 8) ORDER BY known_at"""
        ).fetchall()
    assert known == [(7, acquired), (8, later)]


def test_unqualified_bindings_publish_nothing(scoped: tuple[str, str, Path, datetime]) -> None:
    url, worker, root, _ = scoped
    with psycopg.connect(url) as c:
        # A score that disagrees with qualified history means a wrong binding.
        c.execute(
            """INSERT INTO football.product_match_history_decisions (
                   fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                   home_goals, away_goals, source_provider_code, source_snapshot_id,
                   source_kickoff_precision, eligible, reason, source_known_at)
               SELECT fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                      home_goals + 1, away_goals, source_provider_code, source_snapshot_id,
                      source_kickoff_precision, true, 'test', source_known_at
               FROM football.product_match_history_decisions WHERE home_goals = 2"""
        )
        c.execute(
            """INSERT INTO football.product_match_history_decisions (
                   fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                   home_goals, away_goals, source_provider_code, source_snapshot_id,
                   source_kickoff_precision, eligible, reason, source_known_at)
               SELECT fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                      home_goals, away_goals, source_provider_code, source_snapshot_id,
                      source_kickoff_precision, false, 'test', source_known_at
               FROM football.product_match_history_decisions WHERE home_goals = 0"""
        )
        c.commit()
    with psycopg.connect(worker) as c:
        report = publish_football_data_statistics(c, root)
    assert report["bindings"] == {"BINDING_MISMATCH": 1, "QUALIFIED": 1, "UNQUALIFIED": 1}
    assert {r[0] for r in _observations(url)} == {1}


def test_rows_are_append_only_and_lineage_must_match_the_provider(
    scoped: tuple[str, str, Path, datetime],
) -> None:
    url, worker, root, _ = scoped
    with psycopg.connect(worker) as c:
        publish_football_data_statistics(c, root)
    with psycopg.connect(url) as c:
        with pytest.raises(psycopg.Error):
            c.execute("UPDATE football.fixture_statistic_observations SET home_value = 0")
        c.rollback()
        with pytest.raises(psycopg.Error):
            c.execute("DELETE FROM football.fixture_statistic_observations")
        c.rollback()
        row = c.execute(
            """SELECT fixture_id, provider_match_id, source_snapshot_id, source_resource_id
               FROM football.fixture_statistic_observations LIMIT 1"""
        ).fetchone()
        assert row is not None
    forged = [
        {
            "fixture_id": str(row[0]),
            "provider_code": "fotmob",
            "provider_match_id": row[1],
            "metric": "corners",
            "period": "FULL_MATCH",
            "capture_state": "FINAL",
            "definition": "fotmob:corners",
            "home_value": 1,
            "away_value": 1,
            "text_value": None,
            "original": {},
            "source_snapshot_id": str(row[2]),
            "source_resource_id": str(row[3]),
            "resource_observation_id": None,
            "parser_version": "forged",
        }
    ]
    with psycopg.connect(worker) as c, pytest.raises(psycopg.errors.RaiseException):
        c.execute("SELECT football.publish_fixture_statistic_observations(%s)", (Jsonb(forged),))
