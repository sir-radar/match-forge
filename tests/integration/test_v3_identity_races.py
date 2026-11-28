"""R03: concurrent first-seen admission through the real sync code leaves one identity."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from football.product.api_football import ApiResponse
from football.product.football_data_org import FootballDataResponse
from football.product.sync import ProductSync

from tests.integration.test_team_identity_correction import isolated_database

RACERS = 4
OBSERVED = datetime(2026, 9, 1, tzinfo=UTC)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[tuple[str, UUID]]:
    with isolated_database() as url, psycopg.connect(url) as setup:
        sync = ProductSync(setup, cast(Any, object()), tmp_path / "setup", tmp_path / "unused")
        response = ApiResponse("/leagues", OBSERVED, b'{"response":[]}', (), None)
        snapshot = sync._record_response("competitions", response)
        setup.commit()
        yield url, snapshot


def _race(url: str, tmp_path: Path, admit: Callable[[ProductSync], UUID]) -> list[UUID]:
    barrier = threading.Barrier(RACERS, timeout=30)

    def racer(index: int) -> UUID:
        with psycopg.connect(url) as connection:
            sync = ProductSync(
                connection, cast(Any, object()), tmp_path / f"r{index}", tmp_path / "unused"
            )
            connection.execute("SELECT 1")
            barrier.wait()
            admitted = admit(sync)
            connection.commit()
            return admitted

    with ThreadPoolExecutor(max_workers=RACERS) as pool:
        return list(pool.map(racer, range(RACERS)))


def _count(url: str, query: str, *params: Any) -> int:
    with psycopg.connect(url) as connection:
        row = connection.execute(query, params).fetchone()
    assert row is not None
    return int(row[0])


def test_raced_first_seen_competition_admits_one_mapping(
    database: tuple[str, UUID], tmp_path: Path
) -> None:
    url, snapshot = database
    admitted = _race(url, tmp_path, lambda sync: sync._competition_id("r03-9001", snapshot))
    assert len(set(admitted)) == 1
    assert (
        _count(
            url,
            "SELECT count(*) FROM football.competition_provider_mappings"
            " WHERE provider_competition_id = %s AND valid_to IS NULL",
            "r03-9001",
        )
        == 1
    )


def test_raced_first_seen_team_admits_one_mapping_and_alias(
    database: tuple[str, UUID], tmp_path: Path
) -> None:
    url, snapshot = database
    row = {"id": 779001, "name": "Race Rovers"}
    admitted = _race(url, tmp_path, lambda sync: sync._team_id(row, "England", snapshot, OBSERVED))
    assert len(set(admitted)) == 1
    assert (
        _count(
            url,
            "SELECT count(*) FROM football.team_provider_mappings"
            " WHERE provider_team_id = %s AND valid_to IS NULL",
            "779001",
        )
        == 1
    )
    assert (
        _count(
            url,
            "SELECT count(*) FROM football.product_team_aliases WHERE provider_team_id = %s",
            "779001",
        )
        == 1
    )


def test_raced_fallback_admissions_leave_one_mapping_each(
    database: tuple[str, UUID], tmp_path: Path
) -> None:
    url, snapshot = database
    with psycopg.connect(url) as setup:
        sync = ProductSync(setup, cast(Any, object()), tmp_path / "setup2", tmp_path / "unused")
        competition = sync._competition_id("r03-39", snapshot)
        fallback = FootballDataResponse("/competitions", OBSERVED, b'{"competitions":[]}', ())
        fallback_snapshot = sync._record_fallback_response("competitions", fallback)
        setup.commit()

    def admit(sync: ProductSync) -> UUID:
        sync._fallback_competition_mapping("R03PL", competition, fallback_snapshot, OBSERVED)
        team = {"id": 66001, "name": "Fallback FC"}
        return sync._fallback_team_id(team, fallback_snapshot, OBSERVED)

    assert len(set(_race(url, tmp_path, admit))) == 1
    for table, column, native in (
        ("competition_provider_mappings", "provider_competition_id", "R03PL"),
        ("team_provider_mappings", "provider_team_id", "66001"),
    ):
        query = f"SELECT count(*) FROM football.{table} WHERE {column} = %s AND valid_to IS NULL"
        assert _count(url, query, native) == 1, table
