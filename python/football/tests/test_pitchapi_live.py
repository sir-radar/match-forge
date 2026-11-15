"""PitchAPI live snapshot route: parsing, honesty about staleness and pacing."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from football.providers.pitchapi import (
    PitchApiClient,
    PitchApiHttpResponse,
    PitchApiLiveBudget,
    PitchApiPayloadError,
    PitchApiResponse,
    parse_pitchapi_live_snapshot,
)

NOW = datetime(2026, 11, 15, 16, 38, 16, tzinfo=UTC)


class StubTransport:
    def __init__(self, payload: Any) -> None:
        self.payload = json.dumps(payload).encode()
        self.urls: list[str] = []

    def get(self, url: str, **_: Any) -> PitchApiHttpResponse:
        self.urls.append(url)
        return PitchApiHttpResponse(self.payload, "application/json")


def _iso(moment: datetime) -> str:
    return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def snapshot(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "match_id": "m_B8x2K9",
        "status": "started",
        "live": True,
        "clock": {"period": "2H", "minute": 67, "added": 0, "display": "67'"},
        "score_home": 2,
        "score_away": 1,
        "home_team": {"id": "t_9aB2xQ", "name": "Home"},
        "away_team": {"id": "t_7YtX4q", "name": "Away"},
        "fetched_at": _iso(datetime.now(UTC) - timedelta(seconds=4)),
        "age_seconds": 4,
        "stale": False,
    }
    data.update(changes)
    return {"data": data}


def fetch(payload: dict[str, Any], match_id: str = "m_B8x2K9") -> PitchApiResponse:
    transport = StubTransport(payload)
    response = PitchApiClient("pk_test_key", transport=transport).live_match(match_id)
    assert transport.urls == [f"https://api.pitchapi.dev/v1/matches/{match_id}/live"]
    return response


def test_live_snapshot_keeps_clock_score_and_provider_snapshot_time() -> None:
    live = parse_pitchapi_live_snapshot(fetch(snapshot()))
    assert (live.status, live.minute, live.added_time, live.period) == ("LIVE", 67, 0, "2H")
    assert (live.home_score, live.away_score) == (2, 1)
    assert live.snapshot_at < live.observed_at
    assert not live.stale and live.age_seconds == 4


def test_goalless_live_score_is_a_score_and_null_is_not() -> None:
    goalless = parse_pitchapi_live_snapshot(fetch(snapshot(score_home=0, score_away=0)))
    assert (goalless.home_score, goalless.away_score) == (0, 0)
    unknown = parse_pitchapi_live_snapshot(fetch(snapshot(score_home=None, score_away=None)))
    assert (unknown.home_score, unknown.away_score) == (None, None)
    with pytest.raises(PitchApiPayloadError):
        parse_pitchapi_live_snapshot(fetch(snapshot(score_home=1, score_away=None)))


def test_stale_snapshot_keeps_its_original_time() -> None:
    taken = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=95)
    live = parse_pitchapi_live_snapshot(
        fetch(snapshot(stale=True, age_seconds=95, fetched_at=_iso(taken)))
    )
    assert live.stale
    assert live.snapshot_at == taken
    assert live.observed_at - live.snapshot_at >= timedelta(seconds=95)


def test_finished_and_half_time_snapshots() -> None:
    finished = parse_pitchapi_live_snapshot(fetch(snapshot(status="finished", live=False)))
    assert finished.status == "FINISHED"
    half = parse_pitchapi_live_snapshot(fetch(snapshot(clock={"period": "HT", "minute": 45})))
    assert half.status == "HALF_TIME"


@pytest.mark.parametrize(
    "changes",
    [
        {"live": False},  # stored record outside the live window
        {"match_id": "m_Zz9Zz9"},  # body names another match
        {"fetched_at": "2099-01-01T00:00:00Z"},
        {"live": "true"},
        {"age_seconds": -1},
        {"status": "mystery"},
    ],
)
def test_unverifiable_snapshots_are_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(PitchApiPayloadError):
        parse_pitchapi_live_snapshot(fetch(snapshot(**changes)))


def test_listing_rejects_the_undocumented_live_filter() -> None:
    client = PitchApiClient("pk_test_key", transport=StubTransport({"data": {"matches": []}}))
    with pytest.raises(ValueError):
        client.matches_by_date(NOW.date(), status="live")


def test_budget_enforces_ten_seconds_per_match_and_sixty_a_minute() -> None:
    budget = PitchApiLiveBudget()
    budget.record("m_B8x2K9", NOW)
    assert budget.wait_seconds("m_B8x2K9", NOW + timedelta(seconds=4)) == 6
    assert budget.wait_seconds("m_C8x2K9", NOW) == 0
    with pytest.raises(ValueError):
        budget.record("m_B8x2K9", NOW + timedelta(seconds=1))
    for index in range(59):
        budget.record(f"m_{index:02d}aaaa", NOW + timedelta(milliseconds=index))
    assert budget.wait_seconds("m_D8x2K9", NOW + timedelta(seconds=30)) == pytest.approx(30)
    assert budget.wait_seconds("m_D8x2K9", NOW + timedelta(seconds=61)) == 0
    with pytest.raises(ValueError):
        PitchApiLiveBudget(per_minute=61)
    with pytest.raises(ValueError):
        PitchApiLiveBudget(match_interval=timedelta(seconds=5))


def test_budget_honours_retry_after_for_the_whole_key() -> None:
    budget = PitchApiLiveBudget()
    budget.defer(NOW, "20")
    assert budget.wait_seconds("m_B8x2K9", NOW + timedelta(seconds=5)) == 15
    other = PitchApiLiveBudget()
    other.defer(NOW, None)
    assert other.wait_seconds("m_B8x2K9", NOW) == 60
