"""Gate 4: PitchAPI live polling against a reviewed, verified binding."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product.history_requests import HistoryDeferred
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import SyncCounts
from football.providers.pitchapi import PitchApiResponse
from psycopg import Connection

from tests.integration.test_operational_provider_sync import (
    DATABASE_URL,
    seed_reviewed_operational_fixture,
)


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    with (
        psycopg.connect(DATABASE_URL) as database_connection,
        database_connection.transaction(force_rollback=True),
    ):
        yield database_connection


SCORE = "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s"


class LiveClient:
    """Serves one live snapshot per call, or raises."""

    def __init__(self, data: dict[str, Any] | Exception) -> None:
        self.data = data
        self.calls: list[str] = []

    def live_match(self, match_id: str) -> PitchApiResponse:
        self.calls.append(match_id)
        if isinstance(self.data, Exception):
            raise self.data
        raw = json.dumps({"data": self.data}).encode()
        return PitchApiResponse(
            path=f"/v1/matches/{match_id}/live",
            fetched_at=datetime.fromisoformat(self.data["fetched_at"]) + timedelta(seconds=3),
            sha256=hashlib.sha256(raw).hexdigest(),
            raw=raw,
            data=self.data,
        )


def live_payload(kickoff: datetime, **changes: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "match_id": "m_Test01",
        "status": "started",
        "live": True,
        "clock": {"period": "1H", "minute": 31, "added": 0},
        "score_home": 2,
        "score_away": 0,
        "home_team": {"id": "t_Home01", "name": "Operational Home"},
        "away_team": {"id": "t_Away01", "name": "Operational Away"},
        "fetched_at": (kickoff + timedelta(minutes=32)).isoformat(),
        "age_seconds": 4,
        "stale": False,
    }
    payload.update(changes)
    return payload


def bound_live_binding(
    connection: Connection[Any], tmp_path: Path
) -> tuple[OperationalProviderSync, UUID, datetime]:
    sync, fixture_id, _, snapshot_id, live, kickoff, _ = seed_reviewed_operational_fixture(
        connection, tmp_path
    )
    bound = replace(live, observed_at=kickoff + timedelta(minutes=22))
    sync._ingest_observations([bound], snapshot_id, SyncCounts(), create_missing=False)
    return sync, fixture_id, kickoff


def reopen_live_interval(connection: Connection[Any]) -> None:
    connection.execute(
        "UPDATE football.product_provider_refresh_state SET next_attempt_at=clock_timestamp(),"
        "last_attempt_at=clock_timestamp()-interval '2 minutes' "
        "WHERE provider_code='pitchapi' AND resource_name='live-m_Test01'"
    )


def test_polls_only_qualified_in_play_bindings_and_publishes(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, fixture_id, kickoff = bound_live_binding(connection, tmp_path)
    now = kickoff + timedelta(minutes=33)
    assert [t.provider_match_id for t in sync.qualified_live_targets(now, 10)] == ["m_Test01"]
    # After the in-play window the fixture belongs to result recovery.
    assert sync.qualified_live_targets(kickoff + timedelta(hours=3), 10) == []

    client = LiveClient(live_payload(kickoff))
    result = sync.poll_pitchapi_live(client, now, enabled=True)  # type: ignore[arg-type]

    assert client.calls == ["m_Test01"]
    assert (result["accepted"], result["refused"]) == (1, 0)
    assert result["requests"] == result["successful"] == 1
    assert connection.execute(SCORE, (fixture_id,)).fetchone() == ("LIVE", 2, 0)
    assert connection.execute(
        """SELECT observed_at,match_minute FROM football.product_provider_fixture_observations
           WHERE provider_code='pitchapi' AND canonical_fixture_id=%s AND home_score=2""",
        (fixture_id,),
    ).fetchone() == (kickoff + timedelta(minutes=32), 31)
    # Delivery reuses the P04 committed-event log: the publish staged a fixture-day
    # SSE event in the same transaction, with no PitchAPI-specific channel.
    assert connection.execute(
        """SELECT count(*) > 0 FROM football.product_events
           WHERE entity_type='fixture' AND entity_id=%s AND scope='fixtures:2026-10-09'
             AND 'live' = ANY(changes)""",
        (fixture_id,),
    ).fetchone() == (True,)
    # The 10-second per-match interval holds across runs.
    again = sync.poll_pitchapi_live(client, now, enabled=True)  # type: ignore[arg-type]
    assert again["requests"] == 0 and client.calls == ["m_Test01"]


def test_switch_off_sends_nothing(connection: Connection[Any], tmp_path: Path) -> None:
    sync, _, kickoff = bound_live_binding(connection, tmp_path)
    client = LiveClient(live_payload(kickoff))
    result = sync.poll_pitchapi_live(
        client,  # type: ignore[arg-type]
        kickoff + timedelta(minutes=33),
        enabled=False,
    )
    assert client.calls == [] and result["enabled"] is False and result["requests"] == 0


def test_refuses_other_teams_and_older_stale_snapshots(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, fixture_id, kickoff = bound_live_binding(connection, tmp_path)
    now = kickoff + timedelta(minutes=33)
    before = connection.execute(SCORE, (fixture_id,)).fetchone()
    swapped = live_payload(
        kickoff,
        home_team={"id": "t_Away01", "name": "x"},
        away_team={"id": "t_Home01", "name": "y"},
    )
    result = sync.poll_pitchapi_live(LiveClient(swapped), now, enabled=True)  # type: ignore[arg-type]
    assert result["refusal_reasons"] == {"TEAM_MISMATCH": 1}
    assert connection.execute(SCORE, (fixture_id,)).fetchone() == before

    reopen_live_interval(connection)
    # A stale snapshot older than the bound observation keeps its own time and loses.
    stale = live_payload(
        kickoff,
        score_home=0,
        clock={"period": "1H", "minute": 10, "added": 0},
        fetched_at=(kickoff + timedelta(minutes=11)).isoformat(),
        stale=True,
        age_seconds=1300,
    )
    result = sync.poll_pitchapi_live(LiveClient(stale), now, enabled=True)  # type: ignore[arg-type]
    assert result["stale_snapshots"] == 1, result
    assert result["max_snapshot_age_seconds"] == 1300
    assert result["canonical_updates"] == 0
    assert connection.execute(SCORE, (fixture_id,)).fetchone() == before


def test_retry_after_stops_the_run(connection: Connection[Any], tmp_path: Path) -> None:
    sync, _, kickoff = bound_live_binding(connection, tmp_path)
    client = LiveClient(HistoryDeferred("PROVIDER_RETRY_AFTER", kickoff))
    result = sync.poll_pitchapi_live(
        client,  # type: ignore[arg-type]
        kickoff + timedelta(minutes=33),
        enabled=True,
    )
    assert (result["rate_limited"], result["accepted"]) == (1, 0)
    assert connection.execute(
        "SELECT last_error FROM football.product_provider_refresh_state "
        "WHERE provider_code='pitchapi' AND resource_name='live-m_Test01'"
    ).fetchone() == ("PROVIDER_RETRY_AFTER",)


def _fotmob_live(
    connection: Connection[Any], tmp_path: Path, fixture_id: UUID, kickoff: datetime, at: datetime
) -> None:
    """A FotMob in-play observation bound to the fixture, last fetched at ``at``."""
    from football.providers.pitchapi import PitchApiFixture

    snapshot = connection.execute(
        "SELECT source_snapshot_id FROM football.product_provider_fixture_observations "
        "WHERE canonical_fixture_id=%s LIMIT 1",
        (fixture_id,),
    ).fetchone()[0]
    row = PitchApiFixture(
        provider_match_id="fm_live_1",
        provider_competition_id="47",
        provider_home_team_id="1",
        provider_away_team_id="2",
        home_team_name="Operational Home",
        away_team_name="Operational Away",
        kickoff_at=kickoff,
        status="LIVE",
        provider_status="1st half",
        home_score=1,
        away_score=0,
        minute=25,
        added_time=None,
        period=None,
        source_updated_at=None,
        observed_at=at,
    )
    fotmob = OperationalProviderSync(connection, tmp_path, provider_code="fotmob")
    assert fotmob._store_observation(row, snapshot, fixture_id)


def test_fallback_skips_matches_fotmob_covers_and_polls_when_it_goes_stale(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, fixture_id, kickoff = bound_live_binding(connection, tmp_path)
    now = kickoff + timedelta(minutes=33)
    _fotmob_live(connection, tmp_path, fixture_id, kickoff, now - timedelta(seconds=60))

    client = LiveClient(live_payload(kickoff))
    fresh = sync.poll_pitchapi_live(client, now, enabled=True)  # type: ignore[arg-type]
    assert client.calls == []
    assert (fresh["mode"], fresh["skipped_fotmob_fresh"], fresh["requests"]) == ("fallback", 1, 0)

    # The same FotMob fetch is now older than the fallback threshold.
    later = now + timedelta(minutes=5)
    stale = sync.poll_pitchapi_live(client, later, enabled=True)  # type: ignore[arg-type]
    assert client.calls == ["m_Test01"]
    assert stale["fallback_reasons"] == {"PRIMARY_STALE": 1}
    assert stale["accepted"] == 1


def test_all_mode_polls_matches_fotmob_covers(connection: Connection[Any], tmp_path: Path) -> None:
    sync, fixture_id, kickoff = bound_live_binding(connection, tmp_path)
    now = kickoff + timedelta(minutes=33)
    _fotmob_live(connection, tmp_path, fixture_id, kickoff, now - timedelta(seconds=60))
    client = LiveClient(live_payload(kickoff))
    result = sync.poll_pitchapi_live(client, now, enabled=True, mode="all")  # type: ignore[arg-type]
    assert client.calls == ["m_Test01"]
    assert (result["skipped_fotmob_fresh"], result["fallback_reasons"]) == (0, {})


def test_fallback_polls_when_fotmob_has_not_reported_play_after_kickoff(
    connection: Connection[Any], tmp_path: Path
) -> None:
    sync, fixture_id, kickoff = bound_live_binding(connection, tmp_path)
    now = kickoff + timedelta(minutes=10)
    _fotmob_live(connection, tmp_path, fixture_id, kickoff, now - timedelta(seconds=30))
    connection.execute(
        "UPDATE football.product_provider_fixture_observations SET canonical_status='SCHEDULED',"
        "home_score=NULL,away_score=NULL WHERE provider_code='fotmob' AND provider_match_id=%s",
        ("fm_live_1",),
    )
    targets = sync.qualified_live_targets(now, 10)
    assert [t.fallback_reason for t in targets] == ["PRIMARY_NOT_PLAYING_AFTER_KICKOFF"]
