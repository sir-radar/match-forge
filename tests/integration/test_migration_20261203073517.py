"""Duplicate fixture rows remain visible and receive public score updates."""

from typing import Any
from uuid import UUID

import psycopg

from tests.integration.test_fixture_same_event import IPSWICH_A, SATURDAY, SPURS_A, _fixture, _seed
from tests.integration.test_migration_20261126114850 import _events, _score
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "20261202235747"
VERSION = "20261203073517"


def _visible_scores(
    connection: psycopg.Connection[Any], fixtures: list[UUID]
) -> list[tuple[UUID, int]]:
    return connection.execute(
        """SELECT fixture_id,home_score FROM football.product_visible_fixtures
           WHERE fixture_id=ANY(%s) ORDER BY fixture_id""",
        (fixtures,),
    ).fetchall()


def test_existing_fixture_writer_updates_both_visible_duplicates() -> None:
    with isolated_database(PREVIOUS) as url, psycopg.connect(url, autocommit=True) as connection:
        with connection.transaction():
            _seed(connection)
            representative = _fixture(
                connection, 1, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=True
            )
            duplicate = _fixture(
                connection, 2, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=True
            )
            connection.execute(
                """INSERT INTO football.fixture_identity_resolutions
                   (canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                    resolution_status,resolution_reason,evidence_json,evidence_sha256,
                    resolution_version,created_at)
                   VALUES (%s,%s,%s,'DUPLICATE_RESOLVED','fixture identity test','{}',%s,
                           'ProductFixtureSameEventV2',%s)""",
                (representative, duplicate, representative, "a" * 64, SATURDAY),
            )
        pair = [representative, duplicate]
        before_upgrade = _events(connection)[-1][0]
        _score(connection, pair, 0)
        assert {fixture for _, fixture, _ in _events(connection, before_upgrade)} == {
            representative
        }
        before = _events(connection)[-1][0]

        _migrate(url, "up-to", VERSION)
        assert _visible_scores(connection, pair) == [(representative, 0), (duplicate, 0)]
        assert connection.execute(
            "SELECT fixture_id FROM football.product_serving_fixtures WHERE fixture_id=ANY(%s)",
            (pair,),
        ).fetchall() == [(representative,)]
        _score(connection, pair, 1)
        assert _visible_scores(connection, pair) == [(representative, 1), (duplicate, 1)]
        assert {
            (fixture, tuple(changes)) for _, fixture, changes in _events(connection, before)
        } == {
            (representative, ("score",)),
            (duplicate, ("score",)),
        }

        before_rollback = _events(connection)[-1][0]
        _migrate(url, "down")
        _score(connection, pair, 2)
        assert {fixture for _, fixture, _ in _events(connection, before_rollback)} == {
            representative
        }
