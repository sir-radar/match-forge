"""V3 R08_ID COMP-01: competition identity redirects and root-aware team gates.

A superseded competition copy whose provider mappings were all crosswalked to one
verified successor is redirected to it. The ledger is append-only, one level and
reversible, and the team merge gate pairs one match stored under the copy and
under its root.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product import competition_redirects
from football.product import team_identity_reconciliation as reconciliation
from football.product.team_merge import preview
from psycopg.errors import RaiseException

from tests.integration.test_team_identity_correction import isolated_database
from tests.integration.test_team_merge import (
    COMPETITION,
    HIST_PROVIDER,
    HISTORICAL,
    KICKOFF,
    OPERATIONAL,
    SNAPSHOT,
    _fixture_id,
)
from tests.integration.test_team_merge_apply import connection as connection  # noqa: F401

COPY = UUID(int=9800)  # a superseded provisional edition of the test league


def _copy(c: psycopg.Connection[Any]) -> None:
    c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (COPY,))
    c.execute(
        """INSERT INTO football.product_competitions (competition_id,name,country,continent,
               competition_type,season_label,availability_status,source_roles,updated_at,
               metadata_status)
           VALUES (%s,'Test League','Test','Other','UNKNOWN','Unknown','NOT_ENOUGH_HISTORY',
                   '{}'::jsonb,%s,'PROVISIONAL')""",
        (COPY, KICKOFF),
    )
    switched = KICKOFF - timedelta(days=10)
    for competition, start, end, method in (
        (COPY, KICKOFF - timedelta(days=40), switched, "deterministic"),
        (COMPETITION, switched, None, "explicit_crosswalk"),
    ):
        c.execute(
            """INSERT INTO football.competition_provider_mappings (competition_id,provider_id,
                   provider_competition_id,valid_from,valid_to,first_seen_at,last_seen_at,
                   mapping_method,mapping_confidence,source_snapshot_id)
               VALUES (%s,%s,'group-1',%s,%s,%s,%s,%s,1,%s)""",
            (competition, HIST_PROVIDER, start, end, start, start, method, SNAPSHOT),
        )
    # The operational copy of match 0 was stored under the superseded edition.
    for table in ("product_fixtures", "product_team_match_history"):
        c.execute(
            f"UPDATE football.{table} SET competition_id=%s WHERE fixture_id=%s",
            (COPY, _fixture_id("operational", 0)),
        )
    c.commit()


def _root(c: psycopg.Connection[Any], competition: UUID) -> UUID:
    row = c.execute("SELECT football.product_competition_root(%s)", (competition,)).fetchone()
    assert row is not None
    return row[0]


def test_a_crosswalked_copy_redirects_to_its_successor_and_reverses(
    connection: psycopg.Connection[Any],
) -> None:
    _copy(connection)
    planned = competition_redirects.plan(connection)
    assert [(r.competition, r.root, r.rule) for r in planned] == [
        (COPY, COMPETITION, competition_redirects.CROSSWALK_RULE)
    ]
    assert competition_redirects.record(connection, planned) == 1
    connection.commit()
    assert _root(connection, COPY) == COMPETITION
    assert _root(connection, COMPETITION) == COMPETITION
    # Recorded once: the next plan finds nothing new.
    assert competition_redirects.plan(connection) == []
    for statement, message in (
        ("DELETE FROM football.competition_identity_redirects", "append-only"),
        ("TRUNCATE football.competition_identity_redirects", "append-only"),
        (
            f"SELECT football.record_competition_redirect('{COMPETITION}','{COPY}',"
            "'crosswalk_successor_v1','{}'::jsonb,repeat('0',64))",
            "no chains",
        ),
    ):
        with pytest.raises(RaiseException, match=message):
            connection.execute(statement)
        connection.rollback()
    redirect = connection.execute(
        "SELECT redirect_id FROM football.competition_identity_redirects"
    ).fetchone()
    assert redirect is not None
    connection.execute(
        "SELECT football.reverse_competition_redirect(%s,'test reversal')", (redirect[0],)
    )
    assert _root(connection, COPY) == COPY
    connection.rollback()


def test_the_merge_gate_pairs_a_match_stored_under_a_copy_and_its_root(
    connection: psycopg.Connection[Any],
) -> None:
    _copy(connection)
    before = preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]
    assert len(before["pairs"]) == 3
    assert reconciliation._same_day(connection, (HISTORICAL, OPERATIONAL))
    competition_redirects.record(connection, competition_redirects.plan(connection))
    connection.commit()
    after = preview(connection, OPERATIONAL, HISTORICAL, 3)["evidence"]
    assert len(after["pairs"]) == 4 and after["gate"]["passed"], after["gate"]
    assert {pair["competition_id"] for pair in after["pairs"]} == {str(COMPETITION)}
    assert not reconciliation._same_day(connection, (HISTORICAL, OPERATIONAL))


def _season(competition: UUID) -> UUID:
    return UUID(int=competition.int + 50)


def _league(c: psycopg.Connection[Any], competition: UUID, name: str, teams: list[UUID]) -> None:
    c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (competition,))
    c.execute(
        "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)",
        (_season(competition), competition),
    )
    c.execute(
        """INSERT INTO football.product_competitions (competition_id,name,country,continent,
               competition_type,season_label,availability_status,source_roles,updated_at)
           VALUES (%s,%s,'Germany','Europe','LEAGUE','2025-26','NOT_ENOUGH_HISTORY',
                   '{}'::jsonb,%s)""",
        (competition, name, KICKOFF),
    )
    for n, team in enumerate(teams):
        c.execute("INSERT INTO football.teams (id) VALUES (%s) ON CONFLICT DO NOTHING", (team,))
        c.execute(
            "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,%s,%s)",
            (team, f"Club {n}", KICKOFF),
        )
    rounds = [(h, a) for h in range(4) for a in range(4) if h != a]
    for index, (home, away) in enumerate(rounds):
        fixture = UUID(int=competition.int * 100 + index)
        c.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
            (fixture, competition, _season(competition)),
        )
        c.execute(
            """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
                   away_team_id,kickoff_at,status,home_score,away_score,
                   forecast_availability,updated_at)
               VALUES (%s,%s,%s,%s,%s,'FINISHED',%s,0,'NOT_ENOUGH_HISTORY',%s)""",
            (
                fixture,
                competition,
                teams[home],
                teams[away],
                KICKOFF + timedelta(days=7 * index),
                index % 3,
                KICKOFF,
            ),
        )


def test_a_season_named_copy_aligns_by_schedule_and_proposes_its_team_pairs() -> None:
    root, copy = UUID(int=9900), UUID(int=9901)
    clubs = [UUID(int=9910 + n) for n in range(4)]
    copies = [UUID(int=9920 + n) for n in range(4)]
    with isolated_database() as url, psycopg.connect(url) as c:
        _league(c, root, "Bundesliga", clubs)
        _league(c, copy, "Germany | Bundesliga 2025/26", copies)
        # The root has one more match, so it is the root.
        extra = UUID(int=root.int * 100 + 99)
        c.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
            (extra, root, _season(root)),
        )
        c.execute(
            """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
                   away_team_id,kickoff_at,status,forecast_availability,updated_at)
               VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',%s)""",
            (extra, root, clubs[0], clubs[1], KICKOFF + timedelta(days=200), KICKOFF),
        )
        c.commit()
        (redirect,) = competition_redirects.plan(c)
        assert (redirect.competition, redirect.root, redirect.rule) == (
            copy,
            root,
            competition_redirects.SCHEDULE_RULE,
        )
        competition_redirects.record(c, [redirect])
        c.commit()
        assert sorted(competition_redirects.team_pairs(c)) == sorted(
            zip(copies, clubs, strict=True)
        )


def _split_and_date_only(c: psycopg.Connection[Any], root: UUID, copy: UUID, club: UUID) -> UUID:
    """The root's club 0 is split over two IDs; the copy knows only match dates."""
    twin = UUID(int=club.int + 1000)
    c.execute("INSERT INTO football.teams (id) VALUES (%s)", (twin,))
    c.execute(
        "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,'Club 0',%s)",
        (twin, KICKOFF),
    )
    c.execute(
        """UPDATE football.product_fixtures SET home_team_id=%s
           WHERE competition_id=%s AND home_team_id=%s
             AND fixture_id IN (SELECT fixture_id FROM football.product_fixtures
                  WHERE competition_id=%s AND home_team_id=%s ORDER BY kickoff_at OFFSET 1)""",
        (twin, root, club, root, club),
    )
    c.execute(
        """UPDATE football.product_fixtures
           SET kickoff_at=((kickoff_at AT TIME ZONE 'UTC')::date + 1)::timestamp AT TIME ZONE 'UTC'
                          - interval '1 microsecond'
           WHERE competition_id=%s""",
        (copy,),
    )
    return twin


def test_a_root_takes_further_copies_with_split_clubs_and_date_only_kickoffs() -> None:
    """#910: a league already the root of one redirect still receives its other
    season-named copies; a date-only copy aligns at the root's kickoff that day; a club
    the root still splits over several IDs reaches team identity as a group."""
    root, first, second = UUID(int=9700), UUID(int=9701), UUID(int=9702)
    clubs = [UUID(int=9710 + n) for n in range(4)]
    with isolated_database() as url, psycopg.connect(url) as c:
        _league(c, root, "Bundesliga", clubs)
        _league(c, first, "Germany | Bundesliga 2025/26", [UUID(int=9720 + n) for n in range(4)])
        _league(c, second, "Bundesliga 2025/26", [UUID(int=9730 + n) for n in range(4)])
        twin = _split_and_date_only(c, root, second, clubs[0])
        extra = UUID(int=root.int * 100 + 99)
        c.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
            (extra, root, _season(root)),
        )
        c.execute(
            """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
                   away_team_id,kickoff_at,status,forecast_availability,updated_at)
               VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',%s)""",
            (extra, root, clubs[1], clubs[2], KICKOFF + timedelta(days=200), KICKOFF),
        )
        c.commit()
        planned = {r.competition: r for r in competition_redirects.plan(c)}
        assert {(k, r.root) for k, r in planned.items()} == {(first, root), (second, root)}
        # One copy at a time, as the standing worker records them across cycles.
        competition_redirects.record(c, [planned[first]])
        c.commit()
        (again,) = competition_redirects.plan(c)
        assert (again.competition, again.root) == (second, root)
        assert again.evidence["team_groups"][str(UUID(int=9730))] == sorted(
            [str(clubs[0]), str(twin)]
        )
        competition_redirects.record(c, [again])
        c.commit()
        assert competition_redirects.plan(c) == []
        pairs = set(competition_redirects.team_pairs(c))
        assert {(UUID(int=9730), clubs[0]), (UUID(int=9730), twin)} <= pairs
        assert (UUID(int=9720), twin) in pairs or (UUID(int=9720), clubs[0]) in pairs


def test_a_renamed_copy_in_local_time_aligns_with_a_provisional_synced_root() -> None:
    """#910 F12: a season-named copy whose name shares nothing with its league (and
    whose country is often ``World``) is proposed by the schedule it shares with a
    synced league; times its importer stored as local wall-clock time align through
    the zone that explains them; the root's provisional fixtures are evidence."""
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    root, copy = UUID(int=9600), UUID(int=9601)
    provider, snapshot = UUID(int=9640), UUID(int=9641)
    with isolated_database() as url, psycopg.connect(url) as c:
        _league(c, root, "Ligue 1", [UUID(int=9610 + n) for n in range(4)])
        _league(c, copy, "Championnat National 2024/25", [UUID(int=9620 + n) for n in range(4)])
        c.execute(
            "UPDATE football.product_fixtures SET identity_status='PROVISIONAL' "
            "WHERE competition_id=%s",
            (root,),
        )
        # Algiers is UTC+1 all year: the importer wrote 14:30 local as 14:30 UTC.
        c.execute(
            "UPDATE football.product_fixtures SET kickoff_at=kickoff_at + interval '1 hour' "
            "WHERE competition_id=%s",
            (copy,),
        )
        c.execute(
            """INSERT INTO football.providers (id,code,name,source_type)
               VALUES (%s,'soccerway','Soccerway','http_api')""",
            (provider,),
        )
        c.execute(
            """INSERT INTO football.source_snapshots (id,provider_id,source_identity,
                   source_revision,acquired_at,manifest_path,manifest_sha256,status)
               VALUES (%s,%s,'redirect-test','v1',%s,'tests/redirect.json',%s,'validated')""",
            (snapshot, provider, KICKOFF, "d" * 64),
        )
        c.execute(
            """INSERT INTO football.competition_provider_mappings (competition_id,provider_id,
                   provider_competition_id,valid_from,first_seen_at,last_seen_at,
                   mapping_method,mapping_confidence,source_snapshot_id)
               VALUES (%s,%s,'dz-ligue-1',%s,%s,%s,'deterministic',1,%s)""",
            (root, provider, KICKOFF, KICKOFF, KICKOFF, snapshot),
        )
        c.commit()
        (redirect,) = competition_redirects.plan(c)
        assert (redirect.competition, redirect.root) == (copy, root)
        zone = ZoneInfo(redirect.evidence["kickoff_slip_zone"])
        for day in (datetime(2024, 9, 14, tzinfo=UTC), datetime(2024, 12, 1, tzinfo=UTC)):
            assert day.astimezone(zone).utcoffset() == timedelta(hours=1)
        assert redirect.evidence["alignment"]["aligned_fixtures"] >= 5
