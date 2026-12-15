"""Rivalry automation without a database: name variants, the city guard, the study
statistics and the maintenance order. Integration tests cover the SQL itself."""

import random
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import football.rivalries.linking as linking
import football.rivalries.maintenance as maintenance
import football.rivalries.study as study
import pytest
from football.rivalries.linking import (
    Candidate,
    TargetClub,
    link_by_meetings,
    name_fits,
    with_spellings,
    words,
)
from football.rivalries.study import Row, bootstrap, calibration, summarize, verdict
from psycopg import Connection

SPARTA, SLAVIA, PODGORICA, BUDUCNOST, SUTJESKA = (UUID(int=n) for n in range(1, 6))


class Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None

    def __iter__(self) -> Iterator[tuple[Any, ...]]:
        return iter(self.rows)


class FakeConnection:
    """Answers SQL by the first matching fragment and records writes."""

    def __init__(self, answers: list[tuple[str, Callable[[], list[tuple[Any, ...]]]]]) -> None:
        self.answers = answers
        self.writes: list[tuple[str, Any]] = []

    def execute(self, sql: str, params: Any = None) -> Result:
        if sql.lstrip().startswith(("INSERT", "DELETE", "UPDATE")):
            self.writes.append((sql, params))
            return Result([])
        for fragment, answer in self.answers:
            if fragment in sql:
                return Result(answer())
        raise AssertionError(f"unexpected query: {sql[:80]}")

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield

    def typed(self) -> Connection[Any]:
        return cast(Connection[Any], self)


def _club(key: str, name: str, country: str, rivals: set[str]) -> tuple[Any, ...]:
    return (key, name, country, [name], list(rivals))


def _linking_connection(bound: list[tuple[UUID, str]]) -> FakeConnection:
    clubs = [
        _club("sparta", "AC Sparta Prague", "Czech-Republic", {"slavia"}),
        _club("slavia", "SK Slavia Prague", "Czech-Republic", {"sparta"}),
        _club("buducnost", "FK Buducnost Podgorica", "Montenegro", {"sutjeska"}),
    ]
    teams = [
        (SPARTA, "Sparta Praha", "Czech-Republic", None, None),
        (SLAVIA, "Slavia Praha", None, "slavia praha", None),
        (PODGORICA, "FK Podgorica", "Montenegro", None, None),
        (BUDUCNOST, "Buducnost Podgorica", "Montenegro", None, None),
        (SUTJESKA, "Sutjeska", "Montenegro", None, None),
    ]
    meetings = [
        (UUID(int=100), SPARTA, SLAVIA),
        (UUID(int=101), PODGORICA, SUTJESKA),
        (UUID(int=102), BUDUCNOST, SUTJESKA),
    ]
    state = {"bound": list(bound)}

    def active() -> list[tuple[Any, ...]]:
        return [(team, club) for team, club in state["bound"]]

    connection = FakeConnection(
        [
            (
                "FROM football.rivalry_clubs c",
                lambda: [c for c in clubs if c[0] not in {b[1] for b in state["bound"]}],
            ),
            ("LEFT JOIN football.product_team_aliases a", lambda: teams),
            ("CROSS JOIN LATERAL (VALUES", lambda: [(SLAVIA, "Czech-Republic")]),
            (
                "SELECT team_id, club_key FROM football.rivalry_team_bindings "
                "WHERE status='ACTIVE'",
                active,
            ),
            ('SELECT club_key, team_id FROM football.rivalry_team_bindings"', lambda: []),
            (
                "SELECT club_key, team_id FROM football.rivalry_team_bindings",
                lambda: [(c, t) for t, c in state["bound"]],
            ),
            ("product_competition_scope", lambda: meetings),
        ]
    )
    original = connection.execute

    def execute(sql: str, params: Any = None) -> Result:
        if "INSERT INTO football.rivalry_team_bindings" in sql:
            state["bound"].append((params[1], params[0]))
        return original(sql, params)

    connection.execute = execute  # type: ignore[method-assign]
    return connection


def test_name_variants_need_a_meeting_and_never_rely_on_a_city() -> None:
    connection = _linking_connection([(SUTJESKA, "sutjeska")])
    summary = link_by_meetings(connection.typed(), "test")
    links = {
        (params[0], params[1])
        for sql, params in connection.writes
        if "INSERT INTO football.rivalry_team_bindings" in sql
    }
    assert links == {("sparta", SPARTA), ("slavia", SLAVIA), ("buducnost", BUDUCNOST)}
    assert summary.linked == 3
    assert summary.as_dict()["rule"] == "name-variant-meeting-v1"


def test_spellings_and_distinctive_words() -> None:
    club = TargetClub(
        "sparta", "AC Sparta Prague", "Czech-Republic", (words("AC Sparta Prague"),), frozenset()
    )
    assert name_fits([words("Sparta Praha")], club) == frozenset({"sparta", "praha"})
    assert name_fits([words("FC")], club) is None  # no distinctive word
    assert name_fits([words("Bohemians Praha")], club) is None
    assert "praha" in with_spellings(frozenset({"prague"}))


def test_place_only_and_blocking_reasons() -> None:
    podgorica = Candidate(PODGORICA, "FK Podgorica", {words("FK Podgorica")}, {"Montenegro"})
    buducnost = Candidate(
        BUDUCNOST, "Buducnost Podgorica", {words("Buducnost Podgorica")}, {"Montenegro"}
    )
    shared = linking._shared_words({PODGORICA: podgorica, BUDUCNOST: buducnost})
    assert linking._place_only(frozenset({"podgorica"}), podgorica, shared)
    assert not linking._place_only(frozenset({"buducnost", "podgorica"}), buducnost, shared)
    club = TargetClub("buducnost", "FK Buducnost Podgorica", "Montenegro", (), frozenset())
    nowhere = Candidate(UUID(int=9), "Buducnost", set(), set())
    assert linking._country(club, nowhere) is None
    assert linking._country(club, Candidate(UUID(int=8), "x", set(), {"Serbia"})) is False
    reasons = [
        linking._blocking_reason(club, buducnost, {"a", "b"}, {}, None),
        linking._blocking_reason(club, buducnost, {"a"}, {BUDUCNOST: "other"}, None),
        linking._blocking_reason(club, nowhere, {"a"}, {}, None),
        linking._blocking_reason(club, buducnost, {"a"}, {}, None),
        linking._blocking_reason(club, buducnost, {"a"}, {}, UUID(int=1)),
    ]
    assert reasons == [
        "SEVERAL_CLUBS_MATCH",
        "TEAM_LINKED_ELSEWHERE",
        "NO_COUNTRY_EVIDENCE",
        "NO_RECORDED_MEETING",
        None,
    ]


def _rows(count: int, rivalry_every: int, excess: float) -> list[Row]:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = []
    for index in range(count):
        rivalry = index % rivalry_every == 0
        loss = 1.0 + (excess if rivalry else 0.0) + (index % 7) * 0.01
        rows.append(
            Row(
                (start + timedelta(hours=index)).isoformat(),
                f"c{index % 5}",
                rivalry,
                False,
                loss,
                loss / 2,
                0.35 + (index % 5) / 10,
                index % 2 == 0,
            )
        )
    return rows


def test_study_supports_a_consistent_excess_only_with_enough_fixtures() -> None:
    supported = summarize(_rows(1800, 3, 0.3))
    assert supported["rivalry"]["n"] == 600 and supported["verdict"] == "SUPPORTED"
    assert summarize(_rows(1800, 3, 0.0))["verdict"] == "NOT_SUPPORTED"
    small = summarize(_rows(60, 3, 0.3) + [Row("2026-01-01", "c0", False, True, 9, 9, 0.5, False)])
    assert small["verdict"] == "INSUFFICIENT_EVIDENCE"
    assert small["hindsight_rivalry"]["n"] == 1  # reported, never compared
    assert summarize([])["verdict"] == "INSUFFICIENT_EVIDENCE"


def test_study_building_blocks() -> None:
    rows = _rows(150, 3, 0.2)  # ten or more non-rivalry rows per competition
    assert [bin["n"] for bin in calibration(rows)] == [30, 30, 30, 30, 30]
    interval = bootstrap(rows, "log_loss", random.Random(1))["interval"]
    assert interval[0] <= interval[1]
    assert bootstrap([], "log_loss", random.Random(1)) == {"estimate": None, "interval": None}
    assert verdict({"rivalry": {"n": 0}, "halves": {}}) == "INSUFFICIENT_EVIDENCE"


def test_study_reruns_after_growth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(study, "load_rows", lambda connection: _rows(30, 3, 0.1))
    last: list[tuple[Any, ...]] = []
    connection = FakeConnection([("subject_type='STUDY'", lambda: last)])
    assert study.run_if_due(connection.typed(), "test")["status"] == "RECORDED"
    last.append((10,))
    assert study.run_if_due(connection.typed(), "test") == {
        "status": "SKIPPED",
        "rivalry_fixtures": 10,
        "next_run_at": 35,
    }


def test_maintenance_order_and_discovery_schedule(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[str] = []

    class Summary(dict[str, Any]):
        def as_dict(self) -> dict[str, Any]:
            return dict(self)

    def step(name: str, value: Any) -> Callable[..., Any]:
        def record(*args: Any) -> Any:
            calls.append(name)
            return value

        return record

    for attribute, name, value in [
        ("load_registry", "load", object()),
        ("import_registry", "import", Summary()),
        ("refresh_bindings", "bind", Summary()),
        ("link_by_meetings", "link", Summary()),
        ("link_same_identities", "identity", Summary()),
        ("run_if_due", "study", {}),
        ("fetch_wikidata", "fetch", b"{}"),
        ("auto_verify", "verify", ["x"]),
    ]:
        monkeypatch.setattr(maintenance, attribute, step(name, value))
    monkeypatch.setattr(maintenance, "retain_wikidata", lambda root, payload, day: "evidence")
    monkeypatch.setattr(maintenance, "parse_wikidata", lambda payload, day: [])
    monkeypatch.setattr(maintenance, "venue_candidates", lambda c, day: [])
    monkeypatch.setattr(maintenance, "store_candidates", lambda c, items, actor: [])
    now = datetime(2026, 11, 15, tzinfo=UTC)
    last = [(now - timedelta(days=8),)]
    connection = FakeConnection([("subject_type='DISCOVERY' AND action='COMPLETED'", lambda: last)])
    request = maintenance.MaintenanceRequest(tmp_path / "r.json", tmp_path)
    result = maintenance.run_maintenance(connection.typed(), request, now)
    assert calls == ["load", "import", "fetch", "verify", "bind", "link", "identity", "study"]
    assert result["status"] == "COMPLETED" and result["discovery"]["verified"] == ["x"]
    last[0] = (now - timedelta(days=1),)
    calls.clear()
    maintenance.run_maintenance(connection.typed(), request, now)
    assert "fetch" not in calls


ARSENAL, ARSENAL_W, STALE = UUID(int=11), UUID(int=12), UUID(int=13)


def test_binding_refresh_links_retires_and_respects_decisions() -> None:
    from football.rivalries.bindings import refresh_bindings

    connection = FakeConnection(
        [
            ("FROM football.rivalry_clubs", lambda: [("arsenal", "England", ["arsenal"])]),
            ('FROM football.product_teams"', lambda: []),
            (
                "SELECT team_id,name FROM football.product_teams",
                lambda: [(ARSENAL, "Arsenal"), (ARSENAL_W, "Arsenal W")],
            ),
            ("FROM football.product_team_aliases", lambda: [(ARSENAL_W, "arsenal", "England")]),
            ("t.team_id = ANY(%(teams)s)", lambda: [(ARSENAL, "England"), (ARSENAL_W, "England")]),
            (
                "SELECT club_key,team_id,status,method",
                lambda: [("arsenal", STALE, "ACTIVE", "NAME_COUNTRY")],
            ),
        ]
    )
    summary = refresh_bindings(connection.typed(), "test")
    inserted = [
        p for sql, p in connection.writes if "INSERT INTO football.rivalry_team_bindings" in sql
    ]
    assert [(p[0], p[1]) for p in inserted] == [("arsenal", ARSENAL)]  # never the women's side
    assert summary.bound == 1 and summary.unbound_stale == 1
    assert summary.as_dict()["rule"] == "name-country-v1"


def test_auto_verification_rule_and_hints() -> None:
    from football.rivalries.discovery import Candidate, CandidateClub, auto_verify

    def club(key: str) -> CandidateClub:
        return CandidateClub(key, key, "Poland", (key,), None, None)

    article = Candidate(
        "Derby",
        (club("a"), club("b")),
        (),
        "WIKIDATA_RIVALRY_ITEM",
        source_id="Q1",
        articles=("https://pl.wikipedia.org/wiki/Derby",),
    )
    connection = FakeConnection(
        [
            (
                "review_status = 'CANDIDATE' AND reviewed_by IS NULL",
                lambda: [
                    ("derby", "a", "b", [{"kind": "WIKIDATA", "id": "Q1"}]),
                    (
                        "other",
                        "a",
                        "c",
                        [{"kind": "WIKIDATA", "id": "Q1"}],
                    ),  # clubs differ: not this item
                    (
                        "listed",
                        "d",
                        "e",
                        [{"kind": "WIKIPEDIA", "url": "https://en.wikipedia.org/wiki/List"}],
                    ),
                ],
            )
        ]
    )
    assert auto_verify(connection.typed(), [article], datetime(2026, 11, 15).date()) == ["derby"]
    hints = [p[1] for sql, p in connection.writes if "review_hint=%s" in sql]
    assert hints == ["other", "listed"]
    assert any("AUTO_VERIFIED" in sql for sql, _ in connection.writes)
