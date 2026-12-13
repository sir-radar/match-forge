"""Fixture context lists a side's pending and next fixtures across its merge members."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

SURVIVOR, ABSORBED, OPPONENT, OTHER = (UUID(int=n) for n in range(8200, 8204))
COMPETITION, SEASON = UUID(int=8300), UUID(int=8400)
TARGET, PENDING, NEXT = (UUID(int=n) for n in range(8500, 8503))


@pytest.fixture
def connection() -> Iterator[psycopg.Connection[Any]]:
    with (
        psycopg.connect(os.environ["DATABASE_URL"]) as conn,
        conn.transaction(force_rollback=True),
    ):
        for team, name in (
            (SURVIVOR, "Survivor"),
            (ABSORBED, "Absorbed"),
            (OPPONENT, "Opponent"),
            (OTHER, "Other"),
        ):
            conn.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
            conn.execute(
                "INSERT INTO football.product_teams (team_id,name,updated_at) "
                "VALUES (%s,%s,clock_timestamp())",
                (team, name),
            )
        conn.execute("INSERT INTO football.competitions (id) VALUES (%s)", (COMPETITION,))
        conn.execute(
            """INSERT INTO football.product_competitions
               (competition_id,name,country,continent,competition_type,season_label,
                availability_status,source_roles,updated_at,metadata_status)
               VALUES (%s,'League','Testland','Europe','LEAGUE','2026','NOT_ENOUGH_HISTORY',
                       '{}',clock_timestamp(),'VERIFIED')""",
            (COMPETITION,),
        )
        conn.execute(
            "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)",
            (SEASON, COMPETITION),
        )
        now = conn.execute("SELECT statement_timestamp()").fetchone()[0]  # type: ignore[index]
        for fixture, home, away, kickoff in (
            (TARGET, SURVIVOR, OPPONENT, now + timedelta(days=3)),
            # Played two days ago under the absorbed team, result still awaited.
            (PENDING, ABSORBED, OTHER, now - timedelta(days=2)),
            (NEXT, ABSORBED, OTHER, now + timedelta(days=10)),
        ):
            conn.execute(
                "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
                (fixture, COMPETITION, SEASON),
            )
            conn.execute(
                """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
                       away_team_id,kickoff_at,status,result_score_basis,forecast_availability,
                       updated_at,identity_status)
                   VALUES (%s,%s,%s,%s,%s,'SCHEDULED','UNKNOWN','NOT_ENOUGH_HISTORY',%s,
                           'VERIFIED')""",
                (fixture, COMPETITION, home, away, kickoff, now - timedelta(hours=1)),
            )
        yield conn


def _decide(c: psycopg.Connection[Any], reverses: UUID | None = None) -> UUID:
    row = c.execute(
        """INSERT INTO football.product_team_merge_decisions
               (disposition,survivor_team_id,absorbed_team_id,evidence,evidence_sha256,
                approval_reference,reverses_decision_id)
           VALUES (%s,%s,%s,%s,%s,'test',%s) RETURNING decision_id""",
        (
            "REVERSED" if reverses else "MERGED",
            SURVIVOR,
            ABSORBED,
            Jsonb({"contract": "ProductTeamMergeV1", "gate": {"passed": True}, "thresholds": {}}),
            "b" * 64,
            reverses,
        ),
    ).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def _context(c: psycopg.Connection[Any]) -> tuple[list[str], str | None, dict[str, Any]]:
    """The survivor's pending fixtures and next fixture in the target's v2 context."""
    row = c.execute(
        "SELECT football.public_context_source_v2(%s), football.public_context_source(%s)",
        (TARGET, TARGET),
    ).fetchone()
    assert row is not None
    v2, v1 = row
    pending = [p["fixture_id"] for p in v2["pending_results"] if p["team_id"] == str(SURVIVOR)]
    upcoming = {u["team_id"]: u for u in v2["upcoming"]}
    v1_upcoming = {u["team_id"]: u for u in v1["upcoming"]}
    # A side with no merge lists exactly what public_context_source lists.
    assert upcoming[str(OPPONENT)] == v1_upcoming[str(OPPONENT)]
    return pending, upcoming[str(SURVIVOR)]["fixture_id"], v1_upcoming[str(SURVIVOR)]


def _queued(c: psycopg.Connection[Any]) -> int:
    row = c.execute(
        """SELECT generation-completed_generation
           FROM football.product_context_report_refresh_work WHERE fixture_id=%s""",
        (TARGET,),
    ).fetchone()
    return 0 if row is None else int(row[0])


def test_context_lists_merged_teams_fixtures_and_drops_them_on_reversal(
    connection: psycopg.Connection[Any],
) -> None:
    assert _context(connection)[:2] == ([], None)
    before = _queued(connection)

    merge = _decide(connection)
    pending, upcoming, v1_upcoming = _context(connection)
    assert (pending, upcoming) == ([str(PENDING)], str(NEXT))
    # public_context_source is unchanged for N-1 readers and published reports.
    assert v1_upcoming["fixture_id"] is None
    # The survivor's coming fixture is queued for a context rebuild.
    assert _queued(connection) > before

    queued = _queued(connection)
    _decide(connection, reverses=merge)
    assert _context(connection)[:2] == ([], None)
    assert _queued(connection) > queued
