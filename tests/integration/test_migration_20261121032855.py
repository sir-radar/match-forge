"""Collection publication accounting restricts new writes, not previous builds (#437).

The release agent classifies the publication CHECK as BEHAVIOR_CHANGE. These
tests prove the declared compatibility: rows and inserts from the previous
build keep working, while new writes must carry an object or no publication.
"""

from __future__ import annotations

import psycopg
import pytest

from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREVIOUS = "202611200700"
PREVIOUS_BUILD_INSERT = """
    INSERT INTO football.external_prediction_collection_attempts
        (source_code, prediction_date, source_page, status, attempted, parsed)
    VALUES ('r2bet', DATE '2026-11-21', 'https://r2bet.com', 'COLLECTED', true, 0)
    RETURNING attempt_id
"""


def test_previous_build_rows_and_inserts_survive_the_publication_check() -> None:
    with isolated_database(PREVIOUS) as url:
        with psycopg.connect(url) as connection:
            existing = connection.execute(PREVIOUS_BUILD_INSERT).fetchone()
        _migrate(url, "up")
        with psycopg.connect(url) as connection:
            assert connection.execute(
                "SELECT publication, operational_error"
                " FROM football.external_prediction_collection_attempts WHERE attempt_id = %s",
                existing,
            ).fetchone() == (None, False)
            # A previous build that knows nothing of the new columns can still insert.
            added = connection.execute(PREVIOUS_BUILD_INSERT).fetchone()
            assert connection.execute(
                "SELECT publication, operational_error"
                " FROM football.external_prediction_collection_attempts WHERE attempt_id = %s",
                added,
            ).fetchone() == (None, False)


@pytest.mark.parametrize("publication", ['"published"', "[]", "1", "null"])
def test_publication_must_be_an_object_when_present(publication: str) -> None:
    with isolated_database() as url, psycopg.connect(url) as connection:
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(
                """INSERT INTO football.external_prediction_collection_attempts
                       (source_code, prediction_date, source_page, status, attempted, parsed,
                        publication)
                   VALUES ('r2bet', DATE '2026-11-21', 'https://r2bet.com', 'COLLECTED',
                           true, 0, %s::jsonb)""",
                (publication,),
            )


def test_object_publication_is_accepted() -> None:
    with isolated_database() as url, psycopg.connect(url) as connection:
        row = connection.execute(
            """INSERT INTO football.external_prediction_collection_attempts
                   (source_code, prediction_date, source_page, status, attempted, parsed,
                    publication, operational_error)
               VALUES ('r2bet', DATE '2026-11-21', 'https://r2bet.com', 'COLLECTED',
                       true, 0, '{"published": 0}'::jsonb, true)
               RETURNING publication, operational_error"""
        ).fetchone()
        assert row == ({"published": 0}, True)
