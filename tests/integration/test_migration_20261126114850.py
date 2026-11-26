"""Public score events follow the fixtures that serving exposes."""

from typing import Any
from uuid import UUID

import psycopg

from tests.integration.test_fixture_same_event import (
    IPSWICH_A,
    IPSWICH_B,
    SATURDAY,
    SPURS_A,
    SPURS_B,
    _fixture,
    _seed,
)
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261125000459"
VERSION = "20261126114850"
SCOPE = "fixtures:2026-11-21"


def _score(connection: psycopg.Connection[Any], fixtures: list[UUID], home_score: int) -> None:
    """The same canonical fixture write used by the previous live ingestion build."""
    with connection.transaction():
        connection.execute(
            """UPDATE football.product_fixtures
               SET status='LIVE', home_score=%s, away_score=0
               WHERE fixture_id=ANY(%s)""",
            (home_score, fixtures),
        )


def _events(
    connection: psycopg.Connection[Any], after: int = 0
) -> list[tuple[int, UUID, list[str]]]:
    return connection.execute(
        """SELECT stream_offset, entity_id, changes FROM football.product_events
           WHERE scope=%s AND stream_offset>%s ORDER BY stream_offset""",
        (SCOPE, after),
    ).fetchall()


def test_previous_fixture_writer_ignores_hidden_score_events_after_migration() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as connection:
        with connection.transaction():
            _seed(connection)
            visible = _fixture(
                connection, 1, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=True
            )
            hidden = _fixture(
                connection, 2, SPURS_B, IPSWICH_B, SATURDAY, score=None, verified=False
            )
            connection.execute(
                """INSERT INTO football.fixture_identity_resolutions
                   (canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                    resolution_status,resolution_reason,evidence_json,evidence_sha256,
                    resolution_version,created_at)
                   VALUES (%s,%s,%s,'DUPLICATE_RESOLVED','fixture identity test','{}',%s,
                           'ProductFixtureSameEventV2',%s)""",
                (visible, hidden, visible, "a" * 64, SATURDAY),
            )
        initial_offset = _events(connection)[-1][0]
        _score(connection, [visible, hidden], 0)
        previous = _events(connection, initial_offset)
        assert {fixture for _, fixture, _ in previous} == {visible, hidden}
        before = previous[-1][0]

        _migrate(url, "up-to", VERSION)
        _score(connection, [visible, hidden], 1)
        assert connection.execute(
            """SELECT fixture_id,home_score FROM football.product_fixtures
               WHERE fixture_id=ANY(%s) ORDER BY fixture_id""",
            ([visible, hidden],),
        ).fetchall() == [(visible, 1), (hidden, 1)]
        assert _events(connection, before) == [(before + 1, visible, ["score"])]

        connection.execute(
            "UPDATE football.product_fixtures SET venue='Away ground' WHERE fixture_id=%s",
            (hidden,),
        )
        assert _events(connection, before + 1) == [(before + 2, hidden, ["details"])]

        connection.execute(
            "UPDATE football.fixture_identity_resolutions SET active=false "
            "WHERE member_fixture_id=%s",
            (hidden,),
        )
        restored = _events(connection, before + 2)
        assert {(fixture, tuple(changes)) for _, fixture, changes in restored} == {
            (visible, ("identity",)),
            (hidden, ("identity",)),
        }
        _score(connection, [hidden], 2)
        assert _events(connection, before + 4) == [(before + 5, hidden, ["score"])]

        connection.execute(
            "UPDATE football.fixture_identity_resolutions SET active=true "
            "WHERE member_fixture_id=%s",
            (hidden,),
        )
        before_rollback = _events(connection)[-1][0]
        _migrate(url, "down")
        _score(connection, [hidden], 3)
        assert _events(connection, before_rollback) == [(before_rollback + 1, hidden, ["score"])]
