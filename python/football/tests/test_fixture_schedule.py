import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

from football.product.fixture_schedule import (
    fixture_schedule_candidates,
    record_fixture_mapping_decision,
    regular_round,
    retained_api_football_schedule,
    retained_fotmob_schedule,
    schedule_context,
)

KICKOFF = datetime(2026, 11, 15, 11, tzinfo=UTC)
OCCURRENCE = (UUID(int=1), UUID(int=2), UUID(int=3), UUID(int=4))


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None


class _Connection:
    """Answers each statement with the next prepared result and records the calls."""

    def __init__(self, *results: list[tuple[Any, ...]]) -> None:
        self.results = list(results)
        self.calls: list[tuple[str, Any]] = []

    def execute(self, sql: str, params: Any = None) -> _Result:
        self.calls.append((sql, params))
        return _Result(self.results.pop(0))

    @contextmanager
    def cursor(self) -> Iterator["_Cursor"]:
        yield _Cursor(self)


class _Cursor:
    def __init__(self, connection: _Connection) -> None:
        self.connection = connection
        self.last = _Result([])

    def execute(self, sql: str, params: Any = None) -> _Result:
        self.last = self.connection.execute(sql, params)
        return self.last

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.last.fetchone()


class _Verifier:
    def __init__(self, payload: bytes | Exception) -> None:
        self.value = payload

    def payload(self, _provider: str, _record: tuple[Any, ...]) -> bytes:
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


def _record(resource: str = "fixtures-2026-11-15") -> tuple[Any, ...]:
    return (
        "manifest",
        "m" * 64,
        resource,
        "revision",
        "git",
        UUID(int=9),
        "/fixtures",
        "a" * 64,
        10,
        KICKOFF - timedelta(days=1),
    )


def _api_row(status: str = "NS") -> dict[str, Any]:
    return {
        "fixture": {"id": 1576537, "date": KICKOFF.isoformat(), "status": {"short": status}},
        "league": {"id": 95, "season": 2026, "round": "Regular Season - 11"},
        "teams": {"home": {"id": 10}, "away": {"id": 11}},
    }


def test_regular_round_accepts_only_ascii_league_round_numbers() -> None:
    assert regular_round("Regular Season - 11") == "11"
    assert regular_round("11") == "11"
    assert regular_round(None) is None
    assert regular_round("Quarter-finals") is None
    assert regular_round("١١") is None


def test_schedule_context_uses_native_competition_and_ordered_teams() -> None:
    row = SimpleNamespace(
        provider_match_id="1",
        provider_competition_id="2",
        provider_home_team_id="3",
        provider_away_team_id="4",
    )
    assert schedule_context(cast(Any, row)) == ("1", "2", "3", "4")


def test_candidates_drop_other_rounds_unless_the_kickoff_matches() -> None:
    same_round, other_round, same_time = (UUID(int=value) for value in (10, 11, 12))
    connection = _Connection(
        [
            (same_round, KICKOFF + timedelta(hours=3), "Regular Season - 11"),
            (other_round, KICKOFF + timedelta(hours=3), "12"),
            (same_time, KICKOFF, "12"),
        ]
    )
    found = fixture_schedule_candidates(
        cast(Any, connection), OCCURRENCE, KICKOFF, "Regular Season - 11"
    )
    assert [row[0] for row in found] == [same_round, same_time]
    assert len(connection.calls) == 1
    assert connection.calls[0][1][5] == ["11", "Regular Season - 11"]


def test_candidates_skip_meetings_the_same_provider_identifies_separately() -> None:
    moved, same_time, same_round, other_provider = (UUID(int=value) for value in (20, 21, 22, 23))
    rows = [
        (moved, KICKOFF + timedelta(hours=20), None),
        (same_time, KICKOFF, None),
        (same_round, KICKOFF + timedelta(hours=4), "11"),
        (other_provider, KICKOFF + timedelta(hours=4), None),
    ]
    connection = _Connection(rows, [(moved,), (same_time,), (same_round,)])
    found = fixture_schedule_candidates(
        cast(Any, connection), OCCURRENCE, KICKOFF, "11", native=("api_football", "1576537")
    )
    assert [row[0] for row in found] == [same_time, same_round, other_provider]
    assert connection.calls[1][1] == ("api_football", [row[0] for row in rows], "1576537")

    # Without round evidence only an exact kickoff keeps a same-provider candidate.
    connection = _Connection(rows, [(moved,), (same_time,), (same_round,)])
    found = fixture_schedule_candidates(
        cast(Any, connection), OCCURRENCE, KICKOFF, None, native=("api_football", "1576537")
    )
    assert [row[0] for row in found] == [same_time, other_provider]


def test_candidates_do_not_query_mappings_without_candidates() -> None:
    connection = _Connection([])
    assert (
        fixture_schedule_candidates(
            cast(Any, connection), OCCURRENCE, KICKOFF, native=("fotmob", "5888114")
        )
        == []
    )
    assert len(connection.calls) == 1


def test_retained_api_football_schedule_reads_one_verified_scheduled_row() -> None:
    payload = json.dumps({"response": [_api_row(), {**_api_row(), "fixture": {"id": 2}}]})
    connection = _Connection([_record()])
    found = retained_api_football_schedule(
        cast(Any, connection), cast(Any, _Verifier(payload.encode())), UUID(int=9), "1576537"
    )
    assert found is not None
    assert found.native_context == ("1576537", "95", "10", "11")
    assert (found.kickoff, found.season, found.round_name) == (KICKOFF, "2026", "11")
    assert found.sha256 == "a" * 64


def test_retained_api_football_schedule_rejects_unproven_inputs() -> None:
    finished = json.dumps({"response": [_api_row("FT")]}).encode()
    scheduled = json.dumps({"response": [_api_row()]}).encode()
    cases: list[tuple[list[tuple[Any, ...]], _Verifier]] = [
        ([_record()], _Verifier(finished)),
        ([_record(), _record()], _Verifier(scheduled)),
        ([], _Verifier(scheduled)),
        ([_record()], _Verifier(OSError("missing"))),
        ([_record()], _Verifier(b"{}")),
    ]
    for records, verifier in cases:
        assert (
            retained_api_football_schedule(
                cast(Any, _Connection(records)), cast(Any, verifier), UUID(int=9), "1576537"
            )
            is None
        )


def test_retained_fotmob_schedule_rejects_unmatched_league_resources(tmp_path: Path) -> None:
    league = {"details": {"id": 186, "selectedSeason": "2026/2027"}}
    for resource, payload in (
        ("league-185-2026/2027", league),
        ("matches-2026-11-15", []),
        ("league-185-2026/2027", {"details": {}}),
    ):
        connection = _Connection([_record(resource)])
        assert (
            retained_fotmob_schedule(
                cast(Any, connection),
                tmp_path,
                UUID(int=9),
                "5888114",
                verifier=cast(Any, _Verifier(json.dumps(payload).encode())),
            )
            is None
        )


def test_mapping_decision_is_recorded_once_per_semantic_evidence() -> None:
    inserted, existing = UUID(int=30), UUID(int=31)
    arguments: tuple[Any, ...] = (
        "api_football",
        "1576537",
        KICKOFF,
        UUID(int=9),
        UUID(int=5),
        "REVIEW_REQUIRED",
        "nearby verified fixture requires occurrence evidence",
        {"kickoff_at": KICKOFF.isoformat()},
    )
    connection = _Connection([(inserted,)])
    assert record_fixture_mapping_decision(cast(Any, connection), *arguments) == inserted
    replay = _Connection([], [(existing,)])
    assert record_fixture_mapping_decision(cast(Any, replay), *arguments) == existing
    assert replay.calls[0][1][0] == connection.calls[0][1][0]
    assert json.loads(connection.calls[0][1][6]) == {"kickoff_at": KICKOFF.isoformat()}
