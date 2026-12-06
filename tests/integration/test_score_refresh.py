"""Score refresh: result recovery scoped to one local matchday, on real PostgreSQL."""

import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from football.product.result_recovery import recover_api_football_results
from football.product.score_refresh import matchday_window, refresh_summary
from psycopg.conninfo import make_conninfo

from tests.integration.test_operational_recovery import (
    recovery_connection as recovery_connection,
)
from tests.integration.test_result_recovery import RETRYING, ApiFootballWorld

LAGOS = "Africa/Lagos"  # UTC+1, no daylight saving
# 23:50 UTC is 00:50 the next day in Lagos; 21:50 UTC is 22:50 the same day.
LATE = RETRYING
EVENING = RETRYING - timedelta(hours=2)


def _refresh(world: ApiFootballWorld, day: date) -> dict[str, object]:
    return recover_api_football_results(
        world.sync, world.refresh, limit=8, day=None, fixture_id=None,
        window=matchday_window(day, LAGOS),
    )  # fmt: skip


def _state_rows(connection: psycopg.Connection[Any]) -> list[tuple[Any, ...]]:
    rows = connection.execute(
        "SELECT fixture_id,purpose,outcome FROM football.product_result_recovery_state"
    ).fetchall()
    connection.commit()
    return rows


def test_matchday_window_follows_local_midnight_and_daylight_saving() -> None:
    start, end = matchday_window(date(2026, 12, 5), LAGOS)
    assert (start, end) == (
        datetime(2026, 12, 4, 23, tzinfo=UTC),
        datetime(2026, 12, 5, 23, tzinfo=UTC),
    )
    # Europe/London leaves summer time on 25 October 2026: that day has 25 hours.
    start, end = matchday_window(date(2026, 10, 25), "Europe/London")
    assert end - start == timedelta(hours=25)


def test_refresh_recovers_only_the_selected_local_matchday(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = ApiFootballWorld(
        recovery_connection,
        tmp_path,
        monkeypatch,
        {911: (EVENING, "NS"), 912: (LATE, "NS")},
    )
    evening, late = world.fixture(911), world.fixture(912)
    world.finish(911, 0, 0)  # a legitimate goalless draw
    world.finish(912, 3, 1)
    local_day = (EVENING + timedelta(hours=1)).date()

    first = _refresh(world, local_day)
    # Same UTC date, but 912 belongs to the next local day: it is neither selected
    # nor given a recovery state, though the provider's date response includes it.
    assert first["fixtures"] == {str(evening): "RECOVERED"}
    assert {row[0] for row in _state_rows(recovery_connection)} == {evening}
    score = recovery_connection.execute(
        "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (evening,),
    ).fetchone()
    assert score == ("FINISHED", 0, 0)
    window = matchday_window(local_day, LAGOS)
    summary = refresh_summary(recovery_connection, window, {"api_football": first}, {})
    assert summary["recovered_fixtures"] == [str(evening)]
    assert summary["fixture_states"] == {str(evening): "VERIFIED"}
    assert summary["status"] == "COMPLETED"

    # A repeated refresh selects nothing: a recovered result is not rechecked for
    # corrections and no request is spent.
    calls = len(world.calls)
    again = _refresh(world, local_day)
    assert again["selected_dates"] == 0 and len(world.calls) == calls

    # The next local day recovers the late fixture.
    nxt = _refresh(world, local_day + timedelta(days=1))
    assert nxt["fixtures"] == {str(late): "RECOVERED"}


def test_refresh_of_a_future_matchday_selects_nothing(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upcoming = (datetime.now(UTC) + timedelta(days=2)).replace(microsecond=0)
    world = ApiFootballWorld(recovery_connection, tmp_path, monkeypatch, {921: (upcoming, "NS")})
    result = _refresh(world, (upcoming + timedelta(hours=1)).date())
    assert result["selected_dates"] == 0 and world.calls == []
    summary = refresh_summary(
        recovery_connection, matchday_window((upcoming + timedelta(hours=1)).date(), LAGOS), {}, {}
    )
    assert summary["fixture_states"] == {str(world.fixture(921)): "UPCOMING"}


def test_cli_score_refresh_runs_without_failing_on_absent_providers(
    recovery_connection: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    from football.product import cli

    for name in ("FOTMOB", "PITCHAPI"):
        monkeypatch.setenv(f"MATCHFORGE_{name}_ENABLED", "false")
    monkeypatch.setenv("MATCHFORGE_SOCCERWAY_ENABLED", "false")
    monkeypatch.delenv("API_FOOTBALL_API_KEY", raising=False)
    url = make_conninfo(os.environ["TEST_DATABASE_URL"], dbname=recovery_connection.info.dbname)
    argv = ["--database-url", url, "recover-results", "--matchday", "2026-11-29"]
    assert cli.main([*argv, "--timezone", LAGOS]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert (summary["scope"], summary["status"], summary["recovered"]) == (
        "SCORE_REFRESH",
        "COMPLETED",
        0,
    )
    assert summary["window_start"] == "2026-11-28T23:00:00+00:00"
    assert cli.main([*argv, "--timezone", "Mars/Base"]) == 1
    assert cli.main([*argv, "--timezone", LAGOS, "--date", "2026-11-29"]) == 1
