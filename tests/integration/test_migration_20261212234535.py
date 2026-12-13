"""Migration 20261212234535: canonical_competition_aliases, its guard and refresh triggers."""

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product.external_prediction_recovery import settle_pending_predictions
from psycopg import Connection

from tests.integration.test_external_contextual_matching import imported, pick
from tests.integration.test_live_context import COMPETITION, KICKOFF, _seed_fixture
from tests.integration.test_team_identity_correction import isolated_database

VERSION = "20261212234535"
INSERT = """INSERT INTO football.canonical_competition_aliases
    (competition_id,alias_name,normalized_name,country_key,alias_kind,provider_code,confidence,
     provenance,recorded_by)
    VALUES (%s,'Test Liga','test liga','test',%s,%s,'CONFIRMED','test','test:migration')
    RETURNING alias_id"""


@pytest.fixture
def connection() -> Any:
    with isolated_database(VERSION) as url:
        with psycopg.connect(url) as c:
            _seed_fixture(c)
        imported(url, pick(), KICKOFF - timedelta(days=1))
        with psycopg.connect(url) as c:
            yield c


def _queued(c: Connection[Any]) -> bool:
    found = c.execute(
        "DELETE FROM football.external_context_pending_days WHERE kickoff_day=%s RETURNING 1",
        (KICKOFF.date(),),
    ).fetchone()
    return found is not None


def _refused(c: Connection[Any], error: type[Exception], sql: str, params: tuple[Any, ...]) -> None:
    with pytest.raises(error), c.transaction():
        c.execute(sql, params)


def test_aliases_are_unique_retired_only_and_wake_predictions(connection: Connection[Any]) -> None:
    c = connection
    _queued(c)
    row = c.execute(INSERT, (COMPETITION, "RENAME", None)).fetchone()
    assert row is not None
    alias: UUID = row[0]
    assert _queued(c)

    # One active name per country and source; another source may hold its own.
    _refused(c, psycopg.errors.UniqueViolation, INSERT, (COMPETITION, "RENAME", None))
    c.execute(INSERT, (COMPETITION, "PROVIDER_LABEL", "predictz"))
    _refused(c, psycopg.errors.CheckViolation, INSERT, (COMPETITION, "TRANSLATED", "other"))

    update = "UPDATE football.canonical_competition_aliases SET {} WHERE alias_id=%s"
    retire = "active=false,retired_at=clock_timestamp()"
    for change in ("alias_name='Other'", "provenance='x'", f"{retire},country_key='x'"):
        _refused(c, psycopg.errors.RaiseException, update.format(change), (alias,))
    _refused(c, psycopg.errors.CheckViolation, update.format(retire), (alias,))
    _refused(
        c,
        psycopg.errors.RaiseException,
        "DELETE FROM football.canonical_competition_aliases WHERE alias_id=%s",
        (alias,),
    )
    _queued(c)
    c.execute(update.format(f"{retire},retirement_reason='wrong competition'"), (alias,))
    assert _queued(c)
    # A retired name stays in the history and can be recorded again.
    c.execute(INSERT, (COMPETITION, "RENAME", None))
    _refused(
        c,
        psycopg.errors.RaiseException,
        update.format("active=true,retired_at=NULL,retirement_reason=NULL"),
        (alias,),
    )


def test_previous_build_writes_are_unchanged(connection: Connection[Any]) -> None:
    c = connection
    c.execute(
        "UPDATE football.product_competitions SET name='Test League 2' WHERE competition_id=%s",
        (COMPETITION,),
    )
    c.execute(
        """INSERT INTO football.canonical_team_aliases (team_id,alias_name,normalized_name,
               alias_kind,confidence,provenance,recorded_by)
           SELECT team_id,'Old Name','old name','CLUB_RENAME','CONFIRMED','test','test'
           FROM football.product_teams LIMIT 1"""
    )
    assert settle_pending_predictions(c, KICKOFF) >= 0
