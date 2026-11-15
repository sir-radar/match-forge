"""Rivalry registry import, team bindings and fixture classification on PostgreSQL."""

from __future__ import annotations

import dataclasses
import json
import os
import urllib.error
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.rivalries import maintenance
from football.rivalries.bindings import refresh_bindings
from football.rivalries.discovery import (
    VERIFIER,
    Candidate,
    CandidateClub,
    auto_verify,
    store_candidates,
    venue_candidates,
)
from football.rivalries.linking import link_by_meetings
from football.rivalries.registry import DEFAULT_REGISTRY_PATH, import_registry, load_registry
from football.rivalries.study import run_if_due

ACTOR = "test:rivalries"
LEAGUE = UUID(int=9100)
CUP = UUID(int=9101)
FRIENDLIES = UUID(int=9102)
NPFL = UUID(int=9103)
SEASON = UUID(int=9110)
TEAMS: dict[str, tuple[UUID, str, str | None]] = {
    "arsenal": (UUID(int=9200), "Arsenal", "England"),
    "arsenal_alt": (UUID(int=9201), "Arsenal FC", None),  # second provider identity
    "spurs": (UUID(int=9202), "Tottenham Hotspur", "England"),
    "arsenal_w": (UUID(int=9203), "Arsenal W", "England"),
    "spurs_w": (UUID(int=9204), "Tottenham Hotspur W", "England"),
    "celtic": (UUID(int=9205), "Celtic", "Scotland"),
    "rangers": (UUID(int=9206), "Rangers", "Scotland"),
    "enyimba": (UUID(int=9207), "Enyimba", "Nigeria"),
    "enugu": (UUID(int=9208), "Rangers International", "Nigeria"),
    "remo": (UUID(int=9209), "Remo Stars", "Nigeria"),
    "shooting": (UUID(int=9210), "Shooting Stars", "Nigeria"),
    "chelsea": (UUID(int=9211), "Chelsea", "England"),
    # Registry names differ from these team names ("AC Sparta Prague", "FK Buducnost
    # Podgorica"); linking needs name variants plus a recorded meeting.
    "sparta": (UUID(int=9212), "Sparta Praha", "Czech-Republic"),
    "slavia": (UUID(int=9213), "Slavia Praha", None),
    "bohemians": (UUID(int=9214), "Bohemians Praha", "Czech-Republic"),
    "buducnost": (UUID(int=9215), "Buducnost Podgorica", "Montenegro"),
    "podgorica": (UUID(int=9216), "FK Podgorica", "Montenegro"),
    "sutjeska": (UUID(int=9217), "Sutjeska", "Montenegro"),
}
CZECH = UUID(int=9104)
MONTENEGRO = UUID(int=9105)


@pytest.fixture
def connection() -> Iterator[psycopg.Connection[Any]]:
    with (
        psycopg.connect(os.environ["DATABASE_URL"]) as conn,
        conn.transaction(force_rollback=True),
    ):
        _seed(conn)
        yield conn


def _seed(conn: psycopg.Connection[Any]) -> None:
    competitions = [
        (LEAGUE, "Premier League", "England", "LEAGUE"),
        (CUP, "FA Cup", "England", "CUP"),
        (FRIENDLIES, "Club Friendlies", "World", "LEAGUE"),
        (NPFL, "NPFL", "Nigeria", "LEAGUE"),
        (CZECH, "Czech Liga", "Czech-Republic", "LEAGUE"),
        (MONTENEGRO, "Prva Liga", "Montenegro", "LEAGUE"),
    ]
    for competition, name, country, kind in competitions:
        conn.execute("INSERT INTO football.competitions (id) VALUES (%s)", (competition,))
        conn.execute(
            """INSERT INTO football.product_competitions
               (competition_id,name,country,continent,competition_type,season_label,
                availability_status,source_roles,updated_at)
               VALUES (%s,%s,%s,'Europe',%s,'2030','NOT_ENOUGH_HISTORY','{}',clock_timestamp())""",
            (competition, name, country, kind),
        )
    conn.execute(
        "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)", (SEASON, LEAGUE)
    )
    for number, (team_id, name, team_country) in enumerate(TEAMS.values()):
        conn.execute("INSERT INTO football.teams (id) VALUES (%s)", (team_id,))
        conn.execute(
            "INSERT INTO football.product_teams (team_id,name,country,updated_at) "
            "VALUES (%s,%s,%s,clock_timestamp())",
            (team_id, name, team_country),
        )
        conn.execute(
            "INSERT INTO football.product_team_aliases "
            "(provider_code,provider_team_id,normalized_name,country,team_id) "
            "VALUES ('rivalry_test',%s,%s,%s,%s)",
            (str(number), name.casefold(), team_country, team_id),
        )
    # The country-less Arsenal identity earns England from its league fixtures.
    _fixture(conn, 1, LEAGUE, "arsenal_alt", "chelsea", datetime(2029, 9, 1, 15, tzinfo=UTC))


def _fixture(
    conn: psycopg.Connection[Any],
    number: int,
    competition: UUID,
    home: str,
    away: str,
    kickoff: datetime,
) -> UUID:
    fixture = UUID(int=9300 + number)
    conn.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (fixture, LEAGUE, SEASON),
    )
    conn.execute(
        """INSERT INTO football.product_fixtures
           (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,
            forecast_availability,updated_at, venue)
           VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',clock_timestamp(),%s)""",
        (fixture, competition, TEAMS[home][0], TEAMS[away][0], kickoff, f"{home} ground"),
    )
    return fixture


def _rivalry(conn: psycopg.Connection[Any], fixture: UUID) -> str | None:
    row = conn.execute(
        """SELECT r.name FROM football.product_fixtures f
           JOIN football.product_competitions c ON c.competition_id=f.competition_id
           LEFT JOIN LATERAL football.fixture_rivalry(
               f.home_team_id,f.away_team_id,f.kickoff_at,c.competition_type,c.name) r ON true
           WHERE f.fixture_id=%s""",
        (fixture,),
    ).fetchone()
    assert row is not None
    return None if row[0] is None else str(row[0])


def _prepare(conn: psycopg.Connection[Any]) -> None:
    import_registry(conn, load_registry(DEFAULT_REGISTRY_PATH))
    refresh_bindings(conn, ACTOR)


def test_fixtures_are_classified_by_canonical_team_in_either_order(
    connection: psycopg.Connection[Any],
) -> None:
    _prepare(connection)
    kickoff = datetime(2030, 3, 1, 15, tzinfo=UTC)
    cases = {
        ("arsenal", "spurs", LEAGUE): "North London derby",
        ("spurs", "arsenal", CUP): "North London derby",  # home/away reversed, cup
        ("spurs", "arsenal_alt", LEAGUE): "North London derby",  # other provider identity
        ("celtic", "rangers", LEAGUE): "Old Firm",
        ("enyimba", "enugu", NPFL): "Oriental derby",
        ("remo", "shooting", NPFL): "Southwest derby",
        ("arsenal", "spurs", FRIENDLIES): None,  # friendlies are out of scope
        ("arsenal_w", "spurs_w", LEAGUE): None,  # women's sides are not bound
        ("enugu", "rangers", LEAGUE): None,  # two different "Rangers"
        ("arsenal", "chelsea", LEAGUE): None,  # no reviewed rivalry
    }
    for number, ((home, away, competition), expected) in enumerate(cases.items(), start=10):
        fixture = _fixture(connection, number, competition, home, away, kickoff)
        assert _rivalry(connection, fixture) == expected, (home, away, competition)


def test_validity_period_and_review_status_gate_classification(
    connection: psycopg.Connection[Any],
) -> None:
    _prepare(connection)
    before = _fixture(connection, 30, NPFL, "remo", "shooting", datetime(2003, 6, 1, tzinfo=UTC))
    current = _fixture(connection, 31, NPFL, "remo", "shooting", datetime(2030, 6, 1, tzinfo=UTC))
    assert _rivalry(connection, before) is None  # Remo Stars was founded in 2004
    assert _rivalry(connection, current) == "Southwest derby"
    connection.execute(
        "UPDATE football.rivalry_definitions SET review_status='DISABLED',reviewed_by='admin:t' "
        "WHERE name='Southwest derby'"
    )
    assert _rivalry(connection, current) is None


def test_admin_decisions_survive_reimport_and_rebinding(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    _prepare(connection)
    connection.execute(
        "UPDATE football.rivalry_definitions SET review_status='DISABLED',reviewed_by='admin:t',"
        "reviewed_at=clock_timestamp() WHERE rivalry_id='old-firm'"
    )
    connection.execute(
        "UPDATE football.rivalry_team_bindings SET status='REJECTED',method='ADMIN' "
        "WHERE team_id=%s",
        (TEAMS["arsenal_alt"][0],),
    )
    document = json.loads(DEFAULT_REGISTRY_PATH.read_bytes())
    document["registry_version"] = "2099-01-01.1"
    for item in document["rivalries"]:
        item["summary"] = item["summary"] + " Updated."
    path = tmp_path / "registry.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    summary = import_registry(connection, load_registry(path))
    assert "old-firm" in summary.kept_admin_decision
    assert summary.updated == len(document["rivalries"]) - len(summary.kept_admin_decision)
    assert import_registry(connection, load_registry(path)).already_imported
    bindings = refresh_bindings(connection, ACTOR)
    assert bindings.bound == 0
    status = connection.execute(
        "SELECT status FROM football.rivalry_team_bindings WHERE team_id=%s",
        (TEAMS["arsenal_alt"][0],),
    ).fetchone()
    assert status == ("REJECTED",)
    events = connection.execute(
        "SELECT count(*) FROM football.rivalry_events WHERE subject_id='old-firm'"
    ).fetchone()
    assert events == (1,)  # imported once; the later file never touched it


def test_stale_automatic_binding_is_retired(connection: psycopg.Connection[Any]) -> None:
    _prepare(connection)
    connection.execute(
        "UPDATE football.product_teams SET name='Arsenal Tula',country='Russia' WHERE team_id=%s",
        (TEAMS["arsenal"][0],),
    )
    connection.execute(
        "UPDATE football.product_team_aliases SET normalized_name='arsenal tula' WHERE team_id=%s",
        (TEAMS["arsenal"][0],),
    )
    assert refresh_bindings(connection, ACTOR).unbound_stale == 1


def test_events_are_append_only(connection: psycopg.Connection[Any]) -> None:
    _prepare(connection)
    with pytest.raises(psycopg.errors.RaiseException), connection.transaction():
        connection.execute("DELETE FROM football.rivalry_events")


def test_verification_needs_a_linked_reference(connection: psycopg.Connection[Any]) -> None:
    _prepare(connection)
    with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
        connection.execute(
            "UPDATE football.rivalry_definitions SET source_references="
            '\'[{"kind":"METADATA","detail":"shared venue"}]\' WHERE rivalry_id=\'old-firm\''
        )


def test_shared_venue_nominates_a_candidate_only(connection: psycopg.Connection[Any]) -> None:
    _prepare(connection)
    connection.execute(
        "DELETE FROM football.rivalry_definitions WHERE rivalry_id='north-london-derby'"
    )
    for number in range(5):
        for team, opponent in (("arsenal", "chelsea"), ("spurs", "chelsea")):
            fixture = _fixture(
                connection,
                40 + number * 2 + (team == "spurs"),
                LEAGUE,
                team,
                opponent,
                datetime(2029, 1, 1 + number, tzinfo=UTC),
            )
            connection.execute(
                "UPDATE football.product_fixtures SET venue='Shared Ground' WHERE fixture_id=%s",
                (fixture,),
            )
    candidates = venue_candidates(connection, date(2030, 1, 1))
    assert [c.reason for c in candidates] == ["SHARED_HOME_VENUE"]
    [rivalry_id] = store_candidates(connection, candidates, ACTOR)
    row = connection.execute(
        "SELECT review_status,origin FROM football.rivalry_definitions WHERE rivalry_id=%s",
        (rivalry_id,),
    ).fetchone()
    assert row == ("CANDIDATE", "DISCOVERY")
    fixture = _fixture(connection, 60, LEAGUE, "arsenal", "spurs", datetime(2030, 1, 5, tzinfo=UTC))
    assert _rivalry(connection, fixture) is None


def test_maintenance_survives_a_discovery_outage(
    connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable(timeout: float = 90.0) -> bytes:
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(maintenance, "fetch_wikidata", unavailable)
    request = maintenance.MaintenanceRequest(DEFAULT_REGISTRY_PATH, tmp_path, discover=None)
    now = datetime.now(UTC)
    result = maintenance.run_maintenance(connection, request, now)
    assert result["status"] == "COMPLETED_WITH_ERRORS"
    assert result["import"]["inserted"] > 0 and result["bindings"]["bound"] > 0
    assert result["discovery"]["errors"] == ["wikidata: <urlopen error offline>"]
    # A failed discovery is retried on the next pass; a completed one waits a week.
    assert maintenance.run_maintenance(connection, request, now)["discovery"]["errors"]
    monkeypatch.setattr(maintenance, "fetch_wikidata", lambda: b'{"results":{"bindings":[]}}')
    assert maintenance.run_maintenance(connection, request, now)["status"] == "COMPLETED"
    assert "discovery" not in maintenance.run_maintenance(connection, request, now)


def _table_digests(connection: psycopg.Connection[Any]) -> dict[str, str]:
    tables = [
        row[0]
        for row in connection.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='football' "
            "AND tablename NOT LIKE 'rivalry\\_%' ORDER BY tablename"
        )
    ]
    digests = {}
    for table in tables:
        row = connection.execute(
            f"SELECT md5(coalesce(string_agg(t::text, '|' ORDER BY t::text), '')) "
            f"FROM football.{table} t"
        ).fetchone()
        assert row is not None
        digests[table] = str(row[0])
    return digests


def test_maintenance_never_writes_outside_the_registry(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    """Forecasts, features, fixtures and every other table are byte-identical."""
    before = _table_digests(connection)
    request = maintenance.MaintenanceRequest(DEFAULT_REGISTRY_PATH, tmp_path, discover=False)
    result = maintenance.run_maintenance(connection, request)
    assert result["bindings"]["bound"] > 0
    assert _table_digests(connection) == before


def _linked(conn: psycopg.Connection[Any], team: str) -> str | None:
    row = conn.execute(
        "SELECT method FROM football.rivalry_team_bindings WHERE team_id=%s AND status='ACTIVE'",
        (TEAMS[team][0],),
    ).fetchone()
    return None if row is None else str(row[0])


def test_name_variants_link_through_a_recorded_meeting(
    connection: psycopg.Connection[Any],
) -> None:
    _prepare(connection)
    kickoff = datetime(2029, 10, 1, 15, tzinfo=UTC)
    _fixture(connection, 70, CZECH, "sparta", "slavia", kickoff)
    _fixture(connection, 71, MONTENEGRO, "buducnost", "sutjeska", kickoff)
    _fixture(connection, 72, MONTENEGRO, "podgorica", "sutjeska", kickoff)
    assert _linked(connection, "sparta") is None  # registry says "AC Sparta Prague"
    first = link_by_meetings(connection, ACTOR)
    assert first.linked >= 4
    for team in ("sparta", "slavia", "buducnost", "sutjeska"):
        assert _linked(connection, team) == "NAME_VARIANT_MEETING", team
    # The city alone does not identify a club when another team carries it.
    assert _linked(connection, "podgorica") is None
    assert _linked(connection, "bohemians") is None
    derby = _fixture(connection, 73, CZECH, "slavia", "sparta", datetime(2030, 3, 1, tzinfo=UTC))
    assert _rivalry(connection, derby) == "Prague derby"
    again = link_by_meetings(connection, ACTOR)
    assert again.linked == 0 and again.suggestions == first.suggestions


def test_name_variant_without_a_meeting_becomes_one_review_suggestion(
    connection: psycopg.Connection[Any],
) -> None:
    _prepare(connection)
    link_by_meetings(connection, ACTOR)
    link_by_meetings(connection, ACTOR)
    rows = connection.execute(
        "SELECT reason, explanation FROM football.rivalry_link_suggestions WHERE team_id=%s",
        (TEAMS["sparta"][0],),
    ).fetchall()
    assert [row[0] for row in rows] == ["NO_RECORDED_MEETING"]
    assert "Link it if it is the same club" in rows[0][1]
    connection.execute(
        "INSERT INTO football.rivalry_team_bindings "
        "(club_key,team_id,status,method,evidence,decided_by) "
        "SELECT club_key,team_id,'REJECTED','ADMIN','{}','owner' "
        "FROM football.rivalry_link_suggestions WHERE team_id=%s",
        (TEAMS["sparta"][0],),
    )
    link_by_meetings(connection, ACTOR)
    remaining = connection.execute(
        "SELECT count(*) FROM football.rivalry_link_suggestions WHERE team_id=%s",
        (TEAMS["sparta"][0],),
    ).fetchone()
    assert remaining == (0,)  # a decided team is never suggested again


def _with_article(candidate: Candidate, url: str) -> Candidate:
    return dataclasses.replace(candidate, articles=(url,))


def _candidate_for(conn: psycopg.Connection[Any], rivalry_id: str) -> Candidate:
    row = conn.execute(
        """SELECT d.name, d.club_a, d.club_b, r->>'id'
           FROM football.rivalry_definitions d,
                jsonb_array_elements(d.source_references) r
           WHERE d.rivalry_id=%s AND r->>'kind'='WIKIDATA'""",
        (rivalry_id,),
    ).fetchone()
    assert row is not None
    clubs = tuple(CandidateClub(key, key, "x", (key,), None, None) for key in row[1:3])
    return Candidate(row[0], (clubs[0], clubs[1]), (), "WIKIDATA_RIVALRY_ITEM", source_id=row[3])


def test_auto_verification_needs_a_dedicated_article(
    connection: psycopg.Connection[Any],
) -> None:
    _prepare(connection)
    ids = [
        row[0]
        for row in connection.execute(
            """SELECT rivalry_id FROM football.rivalry_definitions
               WHERE review_status='CANDIDATE' AND source_references @> '[{"kind":"WIKIDATA"}]'
               ORDER BY rivalry_id LIMIT 3"""
        )
    ]
    with_article, without, decided = ids
    connection.execute(
        "UPDATE football.rivalry_definitions SET reviewed_by='owner' WHERE rivalry_id=%s",
        (decided,),
    )
    article = "https://pl.wikipedia.org/wiki/Derby"
    candidates = [
        _with_article(_candidate_for(connection, with_article), article),
        _candidate_for(connection, without),
        _with_article(_candidate_for(connection, decided), article),
    ]
    assert auto_verify(connection, candidates, date(2026, 11, 15)) == [with_article]
    rows = dict(
        (row[0], row[1:])
        for row in connection.execute(
            "SELECT rivalry_id, review_status, reviewed_by, review_hint, source_references "
            "FROM football.rivalry_definitions WHERE rivalry_id = ANY(%s)",
            (ids,),
        )
    )
    assert rows[with_article][:2] == ("VERIFIED", VERIFIER)
    assert any(ref.get("url") == article for ref in rows[with_article][3])
    assert rows[without][0] == "CANDIDATE" and "reliable source" in rows[without][2]
    assert rows[decided][:2] == ("CANDIDATE", "owner")


def test_registry_retires_entries_a_newer_file_drops(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    _prepare(connection)
    document = json.loads(DEFAULT_REGISTRY_PATH.read_bytes())
    document["registry_version"] = "2099-01-01.1"
    document["rivalries"] = [
        item
        for item in document["rivalries"]
        if item["rivalry_id"] not in {"old-firm", "north-london-derby"}
    ]
    connection.execute(
        "UPDATE football.rivalry_definitions SET reviewed_by='owner' "
        "WHERE rivalry_id='north-london-derby'"
    )
    path = tmp_path / "registry.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    summary = import_registry(connection, load_registry(path))
    assert summary.retired == ["old-firm"]
    statuses = dict(
        connection.execute(
            "SELECT rivalry_id, review_status FROM football.rivalry_definitions "
            "WHERE rivalry_id IN ('old-firm','north-london-derby')"
        ).fetchall()
    )
    assert statuses == {"old-firm": "DISABLED", "north-london-derby": "VERIFIED"}


def test_study_reruns_only_after_meaningful_growth(
    connection: psycopg.Connection[Any],
) -> None:
    _prepare(connection)
    assert run_if_due(connection, ACTOR)["status"] == "RECORDED"
    assert run_if_due(connection, ACTOR)["status"] == "SKIPPED"
