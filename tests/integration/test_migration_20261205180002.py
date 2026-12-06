"""Duplicate-resolution cycles are broken once and can never form again.

Two copies that name each other as representative are both hidden from serving. The
migration keeps the final copy, then the newest decision's representative, as the one
that serves; a copy resolved into a cycle member keeps its row. Afterwards the database
skips any write that would close a cycle, including the reactivation of an old row.
"""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg

from tests.integration.test_team_identity_correction import isolated_database

BEFORE = "20261205180001"
VERSION = "20261205180002"
COMPETITION, SEASON = UUID(int=81300), UUID(int=81301)
HOME, AWAY = UUID(int=81302), UUID(int=81303)
# NEWER_A -> NEWER_B is the newer decision; both final, so NEWER_B serves.
NEWER_A, NEWER_B = UUID(int=81310), UUID(int=81311)
# FINAL_C <-> PENDING_D: the newer decision names the scheduled copy, the final one serves.
FINAL_C, PENDING_D = UUID(int=81312), UUID(int=81313)
CHAINED_E, LATER_F = UUID(int=81314), UUID(int=81315)
KICKOFF = datetime(2026, 10, 3, 14, tzinfo=UTC)
CREATED = datetime(2026, 11, 20, tzinfo=UTC)


def _goose(url: str, *arguments: str) -> None:
    subprocess.run(
        ["goose", "-dir", "infrastructure/migrations", "postgres", url, *arguments],
        check=True,
        capture_output=True,
        timeout=120,
    )


def _resolve(c: psycopg.Connection, member: UUID, representative: UUID, days: int) -> None:
    c.execute(
        """INSERT INTO football.fixture_identity_resolutions (
             canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
             resolution_status,resolution_reason,evidence_json,evidence_sha256,
             resolution_version,active,created_at)
           VALUES (%s,%s,%s,'DUPLICATE_RESOLVED','test','{}'::jsonb,%s,'test',true,%s)""",
        (representative, member, representative, "e" * 64, CREATED + timedelta(days=days)),
    )


def _seed(c: psycopg.Connection) -> None:
    c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (COMPETITION,))
    c.execute(
        "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)", (SEASON, COMPETITION)
    )
    c.execute(
        """INSERT INTO football.product_competitions (competition_id,name,country,continent,
               competition_type,season_label,availability_status,source_roles,updated_at)
           VALUES (%s,'Liga','Spain','Europe','LEAGUE','2026','NOT_ENOUGH_HISTORY',
                   '{}'::jsonb,%s)""",
        (COMPETITION, KICKOFF),
    )
    for team in (HOME, AWAY):
        c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
        c.execute(
            "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,'Club',%s)",
            (team, KICKOFF),
        )
    for fixture in (NEWER_A, NEWER_B, FINAL_C, PENDING_D, CHAINED_E, LATER_F):
        final = fixture != PENDING_D
        c.execute(
            "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
            (fixture, COMPETITION, SEASON),
        )
        c.execute(
            """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
                   away_team_id,kickoff_at,status,home_score,away_score,
                   forecast_availability,updated_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'NOT_ENOUGH_HISTORY',%s)""",
            (
                fixture,
                COMPETITION,
                HOME,
                AWAY,
                KICKOFF,
                "FINISHED" if final else "SCHEDULED",
                1 if final else None,
                0 if final else None,
                KICKOFF,
            ),
        )
    _resolve(c, NEWER_B, NEWER_A, 0)
    _resolve(c, NEWER_A, NEWER_B, 1)
    _resolve(c, PENDING_D, FINAL_C, 0)
    _resolve(c, FINAL_C, PENDING_D, 1)
    _resolve(c, CHAINED_E, NEWER_A, 0)


def _active(c: psycopg.Connection) -> set[tuple[UUID, UUID]]:
    return set(
        c.execute(
            """SELECT member_fixture_id,representative_fixture_id
               FROM football.fixture_identity_resolutions
               WHERE active AND resolution_status='DUPLICATE_RESOLVED'"""
        ).fetchall()
    )


AFTER = {(NEWER_A, NEWER_B), (PENDING_D, FINAL_C), (CHAINED_E, NEWER_A)}


def test_cycles_are_broken_and_cannot_form_again() -> None:
    with isolated_database(BEFORE) as url:
        with psycopg.connect(url) as c:
            _seed(c)
        _goose(url, "up-to", VERSION)
        with psycopg.connect(url) as c:
            assert _active(c) == AFTER
            # Closing a cycle is skipped, directly or through a chain.
            _resolve(c, NEWER_B, NEWER_A, 2)
            _resolve(c, NEWER_B, CHAINED_E, 2)
            # Reactivating the retired half of a cycle is skipped as well.
            c.execute(
                """UPDATE football.fixture_identity_resolutions SET active=true
                   WHERE member_fixture_id=%s""",
                (FINAL_C,),
            )
            assert _active(c) == AFTER
            # Writes that close no cycle are unaffected.
            _resolve(c, LATER_F, NEWER_B, 2)
            assert _active(c) == AFTER | {(LATER_F, NEWER_B)}
        _goose(url, "down-to", BEFORE)
        _goose(url, "up-to", VERSION)
        with psycopg.connect(url) as c:
            assert _active(c) == AFTER | {(LATER_F, NEWER_B)}
