"""Contextual work wakes only when alias or season evidence changes."""

from datetime import timedelta

import psycopg
from football.product.external_prediction_matching import POLICY_VERSION

from tests.integration.test_external_contextual_matching import (
    assert_identity_resolution_wakes_prediction,
    decisions,
    imported,
    pick,
    refresh_generation,
    settle,
)
from tests.integration.test_external_contextual_matching import (
    database as database_fixture,
)
from tests.integration.test_live_context import AWAY, FIXTURE, KICKOFF, SEASON

database = database_fixture


def test_alias_update_queues_affected_days_and_reuses_existing_worker(database):
    affected = imported(database, pick(away_team="Alternate"), KICKOFF - timedelta(hours=1))
    distant_day = KICKOFF.date() + timedelta(days=10)
    distant = imported(
        database,
        pick(
            source_page="https://example.test/contextual-distant",
            away_team="Alternate",
            prediction_date=distant_day,
            original_date_text=distant_day.strftime("%d %b %Y"),
        ),
        KICKOFF - timedelta(hours=1),
    )
    with psycopg.connect(database) as c:
        c.execute(
            """INSERT INTO football.product_team_aliases
               (provider_code,provider_team_id,normalized_name,team_id)
               VALUES ('fotmob','test-away-alias','old away',%s)""",
            (AWAY,),
        )
    settle(database)
    assert decisions(database, affected)[-1]["classification"] != "CONTEXTUAL_MATCH"
    affected_before, distant_before = (
        refresh_generation(database, prediction) for prediction in (affected, distant)
    )
    with psycopg.connect(database) as c:
        c.execute("UPDATE football.product_team_aliases SET normalized_name=normalized_name")
    settle(database)
    assert refresh_generation(database, affected) == affected_before
    with psycopg.connect(database) as c:
        c.execute(
            "UPDATE football.product_team_aliases SET normalized_name='alternate' "
            "WHERE provider_team_id='test-away-alias'"
        )
    settle(database)
    assert decisions(database, affected)[-1]["fixture_id"] == FIXTURE
    assert refresh_generation(database, distant) == distant_before


def test_season_update_rechecks_an_explicit_edition_without_requeueing_noops(database):
    year = KICKOFF.year
    prediction = imported(
        database, pick(competition=f"Test League {year}/{year + 1}"), KICKOFF - timedelta(hours=1)
    )
    settle(database)
    assert decisions(database, prediction)[-1]["reason"] == "COMPETITION_SEASON_UNCONFIRMED"
    before = refresh_generation(database, prediction)
    with psycopg.connect(database) as c:
        c.execute("UPDATE football.seasons SET start_date=start_date")
    settle(database)
    assert refresh_generation(database, prediction) == before
    with psycopg.connect(database) as c:
        c.execute(
            "UPDATE football.seasons SET start_date=%s,end_date=%s WHERE id=%s",
            (KICKOFF.date(), KICKOFF.date().replace(year=year + 1), SEASON),
        )
    settle(database)
    assert decisions(database, prediction)[-1]["fixture_id"] == FIXTURE


def test_current_unmatched_policy_without_candidates_wakes_on_resolution(database):
    # The current policy's own non-match (V4 became legacy when V5 replaced it). It is not
    # a legacy decision, so the finalized pick is re-evaluated, its settlement unchanged.
    assert_identity_resolution_wakes_prediction(
        database, POLICY_VERSION.rsplit("_", 1)[1], finalized_held=False
    )
