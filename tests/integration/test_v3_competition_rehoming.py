"""V3 R08_ID COMP-01: moving a redirected competition copy's fixtures to its root.

A crosswalked copy's product fixture and history rows move to the root in a
journaled batch, the copy is retired and leaves the public competition list, the
moved fixture is queued for the same-event resolver, and everything moves back on
reversal; the redirect itself is reversible only after its moves are.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest
from football.product import competition_redirects, competition_rehoming
from football.product.fixture_reconciliation import reconcile_product_fixtures
from psycopg.errors import RaiseException

from tests.integration.test_team_merge import COMPETITION, SEASON, _fixture_id
from tests.integration.test_team_merge_apply import connection as connection  # noqa: F401
from tests.integration.test_v3_competition_redirects import COPY, _copy

MOVED = _fixture_id("operational", 0)


def _competition(c: psycopg.Connection[Any], table: str) -> Any:
    row = c.execute(
        f"SELECT competition_id FROM football.{table} WHERE fixture_id=%s", (MOVED,)
    ).fetchone()
    assert row is not None
    return row[0]


def _retired(c: psycopg.Connection[Any]) -> bool:
    row = c.execute("SELECT football.product_competition_retired(%s)", (COPY,)).fetchone()
    assert row is not None
    return bool(row[0])


def test_a_redirected_copy_moves_to_its_root_retires_and_reverses(
    connection: psycopg.Connection[Any],
) -> None:
    _copy(connection)
    competition_redirects.record(connection, competition_redirects.plan(connection))
    connection.commit()
    assert _competition(connection, "product_fixtures") == COPY

    totals = competition_rehoming.run(connection, timedelta(minutes=5))

    assert (totals["fixtures"], totals["history"], totals["retired"]) == (1, 1, 1)
    assert _competition(connection, "product_fixtures") == COMPETITION
    assert _competition(connection, "product_team_match_history") == COMPETITION
    assert _retired(connection)
    assert connection.execute(
        """SELECT count(*) FROM football.competition_fixture_moves
           WHERE fixture_id=%s AND reversed_at IS NULL""",
        (MOVED,),
    ).fetchone() == (2,)
    # Nothing is left to move: a second run does nothing.
    assert competition_rehoming.run(connection, timedelta(minutes=5))["fixtures"] == 0
    redirect = connection.execute(
        "SELECT redirect_id FROM football.competition_identity_redirects"
    ).fetchone()
    assert redirect is not None
    with pytest.raises(RaiseException, match="rehoming of this redirect first"):
        connection.execute(
            "SELECT football.reverse_competition_redirect(%s,'test')", (redirect[0],)
        )
    connection.rollback()
    for statement in (
        "DELETE FROM football.competition_fixture_moves",
        "TRUNCATE football.competition_retirements",
    ):
        with pytest.raises(RaiseException, match="append-only"):
            connection.execute(statement)
        connection.rollback()

    moved_back = connection.execute(
        "SELECT football.reverse_competition_rehoming(%s,100)", (redirect[0],)
    ).fetchone()
    connection.commit()
    assert moved_back == (2,)
    assert _competition(connection, "product_fixtures") == COPY
    assert _competition(connection, "product_team_match_history") == COPY
    assert not _retired(connection)
    assert connection.execute(
        "SELECT football.reverse_competition_redirect(%s,'test')", (redirect[0],)
    ).fetchone() == (True,)
    connection.commit()


def test_a_fixture_waiting_in_the_same_event_queue_is_left_for_later(
    connection: psycopg.Connection[Any],
) -> None:
    _copy(connection)
    competition_redirects.record(connection, competition_redirects.plan(connection))
    connection.execute(
        "INSERT INTO football.fixture_same_event_pending (fixture_id) VALUES (%s)"
        " ON CONFLICT DO NOTHING",
        (MOVED,),
    )
    connection.commit()
    totals = competition_rehoming.run(connection, timedelta(minutes=5))
    assert (totals["fixtures"], totals["retired"]) == (0, 0)
    assert _competition(connection, "product_fixtures") == COPY
    assert not _retired(connection)


@pytest.mark.parametrize(("neighbors", "deferred"), [(50, 0), (100, 2)])
def test_rehoming_respects_expanded_neighborhoods(
    connection: psycopg.Connection[Any], neighbors: int, deferred: int
) -> None:
    _copy(connection)
    second = _fixture_id("operational", 1)
    connection.execute(
        "UPDATE football.product_fixtures SET competition_id=%s WHERE fixture_id=%s",
        (COPY, second),
    )
    connection.execute(
        "UPDATE football.product_team_match_history SET competition_id=%s WHERE fixture_id=%s",
        (COPY, second),
    )
    # Distinct kickoff groups share a rehoming chunk. Each group must still be
    # examined with all of its fixtures when it fits the resolver's limit.
    connection.execute(
        """WITH seeds AS MATERIALIZED (
               SELECT uuidv7() AS fixture_id,f.kickoff_at,f.home_team_id,f.away_team_id
               FROM football.product_fixtures f CROSS JOIN generate_series(1,%s)
               WHERE f.fixture_id=ANY(%s::uuid[])
           ), new_matches AS (
               INSERT INTO football.matches (id,competition_id,season_id)
               SELECT fixture_id,%s,%s FROM seeds RETURNING id
           )
           INSERT INTO football.product_fixtures (
               fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,
               status,forecast_availability,updated_at
           )
           SELECT s.fixture_id,%s,s.home_team_id,s.away_team_id,s.kickoff_at,
                  'SCHEDULED','NOT_ENOUGH_HISTORY',clock_timestamp()
           FROM seeds s JOIN new_matches m ON m.id=s.fixture_id""",
        (neighbors, [MOVED, second], COMPETITION, SEASON, COMPETITION),
    )
    competition_redirects.record(connection, competition_redirects.plan(connection))
    connection.commit()

    totals = competition_rehoming.run(connection, timedelta(minutes=5))

    assert (totals["fixtures"], totals["history"], totals["retired"]) == (2, 2, 1)
    assert totals["reconciliation_deferred"] == deferred
    assert connection.execute(
        """SELECT count(*) FROM football.competition_fixture_moves
           WHERE fixture_id=ANY(%s::uuid[]) AND reversed_at IS NULL""",
        ([MOVED, second],),
    ).fetchone() == (4,)
    assert _retired(connection)
    if deferred:
        assert connection.execute(
            "SELECT count(*) FROM football.fixture_same_event_pending "
            "WHERE fixture_id=ANY(%s::uuid[])",
            ([MOVED, second],),
        ).fetchone() == (deferred,)
        reconcile_product_fixtures(connection)
        connection.commit()
        assert connection.execute(
            "SELECT count(*) FROM football.fixture_same_event_pending "
            "WHERE fixture_id=ANY(%s::uuid[])",
            ([MOVED, second],),
        ).fetchone() == (0,)
    assert competition_rehoming.run(connection, timedelta(minutes=5))["fixtures"] == 0
