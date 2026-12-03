"""P03-02: fixture writes queue only the report and refresh work they can affect."""

from datetime import timedelta
from uuid import UUID

import psycopg
import pytest
from football.product.external_prediction_recovery import expand_context_pending_days

from tests.integration.test_external_contextual_matching import (
    _seed_fixture,
    database,  # noqa: F401  (pytest fixture)
    imported,
    pick,
    refresh_generation,
)
from tests.integration.test_live_context import (
    AWAY,
    COMPETITION,
    FIXTURE,
    HOME,
    KICKOFF,
    SEASON,
)
from tests.integration.test_team_identity_correction import isolated_database

EXTRA_FIXTURES = [UUID(int=8300 + index) for index in range(5)]
# 20261127041536 refuses rollback (settlement protections roll forward only), so the
# rollback rehearsal starts from the last version that can still go down.
BEFORE_ROLL_FORWARD_ONLY = "20261126114850"


@pytest.fixture
def rollbackable_database():
    with isolated_database(BEFORE_ROLL_FORWARD_ONLY) as url:
        with psycopg.connect(url) as c:
            _seed_fixture(c)
            c.execute(
                "UPDATE football.product_fixtures SET identity_status='VERIFIED' "
                "WHERE fixture_id=%s",
                (FIXTURE,),
            )
        yield url


def _pending_days(url: str) -> list:
    with psycopg.connect(url) as c:
        return [
            row[0]
            for row in c.execute(
                "SELECT kickoff_day FROM football.external_context_pending_days ORDER BY 1"
            )
        ]


def _performance_generation(url: str) -> int:
    with psycopg.connect(url) as c:
        row = c.execute(
            "SELECT generation FROM football.product_report_refresh_work "
            "WHERE report_kind='PERFORMANCE' AND scope_id=%s AND horizon='LATEST'",
            (COMPETITION,),
        ).fetchone()
        return row[0] if row else 0


def _insert_fixture(url: str, fixture: UUID, kickoff) -> None:
    # One committed statement per fixture, as the operational writer now does.
    with psycopg.connect(url) as c:
        c.execute(
            "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s,%s,%s)",
            (fixture, COMPETITION, SEASON),
        )
        c.execute(
            """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
            away_team_id,kickoff_at,status,forecast_availability,updated_at,identity_status)
            VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',clock_timestamp(),
            'PROVISIONAL')""",
            (fixture, COMPETITION, HOME, AWAY, kickoff),
        )


def test_fixture_inserts_on_one_day_expand_into_one_refresh(database):  # noqa: F811
    prediction = imported(
        database, pick(home_team="Nobody", away_team="Nowhere"), KICKOFF - timedelta(hours=5)
    )
    with psycopg.connect(database) as c:
        expand_context_pending_days(c)  # the seeded fixture's own day
    before = refresh_generation(database, prediction)
    for index, fixture in enumerate(EXTRA_FIXTURES):
        _insert_fixture(database, fixture, KICKOFF + timedelta(minutes=index))
    # Before P03 each insert bumped the prediction; now the day is recorded once.
    assert refresh_generation(database, prediction) == before
    assert _pending_days(database) == [KICKOFF.date()]
    with psycopg.connect(database) as c:
        assert expand_context_pending_days(c) == 1
        assert expand_context_pending_days(c) == 0
    assert refresh_generation(database, prediction) == before + 1
    assert _pending_days(database) == []


def test_pending_day_outside_the_window_queues_nothing(database):  # noqa: F811
    prediction = imported(
        database, pick(home_team="Nobody", away_team="Nowhere"), KICKOFF - timedelta(hours=5)
    )
    with psycopg.connect(database) as c:
        expand_context_pending_days(c)  # the seeded fixture's own day
    before = refresh_generation(database, prediction)
    _insert_fixture(database, EXTRA_FIXTURES[0], KICKOFF + timedelta(days=3))
    with psycopg.connect(database) as c:
        assert expand_context_pending_days(c) == 0
    assert refresh_generation(database, prediction) == before


def test_identity_change_records_old_and_new_days_only(database):  # noqa: F811
    _insert_fixture(database, EXTRA_FIXTURES[0], KICKOFF)
    # Use a third day so an incorrect score update would leave distinct queued work.
    score_fixture = EXTRA_FIXTURES[1]
    _insert_fixture(database, score_fixture, KICKOFF + timedelta(days=20))
    with psycopg.connect(database) as c:
        c.execute(
            "UPDATE football.product_fixtures SET status='LIVE' WHERE fixture_id=%s",
            (score_fixture,),
        )
        expand_context_pending_days(c)
        c.execute(
            "UPDATE football.product_fixtures SET kickoff_at=kickoff_at+interval '10 days' "
            "WHERE fixture_id=%s",
            (EXTRA_FIXTURES[0],),
        )
        # A score-only write changes nothing the contextual matcher reads.
        c.execute(
            "UPDATE football.product_fixtures SET home_score=1,away_score=0 WHERE fixture_id=%s",
            (score_fixture,),
        )
    assert _pending_days(database) == [KICKOFF.date(), (KICKOFF + timedelta(days=10)).date()]


def test_unfinished_fixture_writes_do_not_queue_performance_reports(database):  # noqa: F811
    before = _performance_generation(database)
    with psycopg.connect(database) as c:
        c.execute(
            "UPDATE football.product_fixtures SET status='LIVE',home_score=0,away_score=0,"
            "updated_at=clock_timestamp() WHERE fixture_id=%s",
            (FIXTURE,),
        )
        c.execute(
            "UPDATE football.product_fixtures SET home_score=1,updated_at=clock_timestamp() "
            "WHERE fixture_id=%s",
            (FIXTURE,),
        )
    assert _performance_generation(database) == before
    with psycopg.connect(database) as c:
        c.execute(
            "UPDATE football.product_fixtures SET status='FINISHED',"
            "result_score_basis='REGULATION_90' WHERE fixture_id=%s",
            (FIXTURE,),
        )
    finished = _performance_generation(database)
    assert finished > before
    with psycopg.connect(database) as c:
        # A rewrite of the same values is not a change.
        c.execute(
            "UPDATE football.product_fixtures SET status=status WHERE fixture_id=%s", (FIXTURE,)
        )
    assert _performance_generation(database) == finished
    with psycopg.connect(database) as c:
        # outcome_known_at follows updated_at, so a later touch still counts.
        c.execute(
            "UPDATE football.product_fixtures SET updated_at=updated_at+interval '1 second' "
            "WHERE fixture_id=%s",
            (FIXTURE,),
        )
        # Leaving the scored population is a change the reports must see.
        c.execute(
            "UPDATE football.product_fixtures SET identity_status='PROVISIONAL' "
            "WHERE fixture_id=%s",
            (FIXTURE,),
        )
    assert _performance_generation(database) == finished + 2


def test_rollback_replays_pending_days_and_reapply_restores_coalescing(rollbackable_database):
    import subprocess
    from pathlib import Path

    url = rollbackable_database
    prediction = imported(
        url, pick(home_team="Nobody", away_team="Nowhere"), KICKOFF - timedelta(hours=5)
    )
    with psycopg.connect(url) as c:
        expand_context_pending_days(c)
    before = refresh_generation(url, prediction)
    _insert_fixture(url, EXTRA_FIXTURES[0], KICKOFF)
    migrations = Path(__file__).resolve().parents[2] / "infrastructure/migrations"

    def goose(*command: str) -> None:
        subprocess.run(
            ["goose", "-dir", str(migrations), "postgres", url, *command],
            check=True,
            capture_output=True,
            timeout=120,
        )

    goose("down-to", "202611170100")
    # Down hands the still pending day to the restored direct trigger.
    assert refresh_generation(url, prediction) == before + 1
    with psycopg.connect(url) as c:
        assert c.execute(
            "SELECT to_regclass('football.external_context_pending_days')"
        ).fetchone() == (None,)
        assert expand_context_pending_days(c) == 0  # new code tolerates the old schema
    _insert_fixture(url, EXTRA_FIXTURES[1], KICKOFF)
    assert refresh_generation(url, prediction) == before + 2  # direct path again
    goose("up-to", BEFORE_ROLL_FORWARD_ONLY)
    _insert_fixture(url, EXTRA_FIXTURES[2], KICKOFF)
    assert refresh_generation(url, prediction) == before + 2
    assert _pending_days(url) == [KICKOFF.date()]


def _alias(url: str, provider_team_id: str, team: UUID) -> None:
    with psycopg.connect(url) as c:
        c.execute(
            """INSERT INTO football.product_team_aliases
                   (provider_code,provider_team_id,normalized_name,team_id)
               VALUES ('fotmob',%s,'alias',%s)
               ON CONFLICT (provider_code,provider_team_id) DO UPDATE
               SET normalized_name=EXCLUDED.normalized_name""",
            (provider_team_id, team),
        )


def test_team_alias_inserts_refresh_predictions_on_days_either_side_plays(database):  # noqa: F811
    prediction = imported(
        database, pick(home_team="Nobody", away_team="Nowhere"), KICKOFF - timedelta(hours=5)
    )
    before = refresh_generation(database, prediction)
    _alias(database, "away-only", AWAY)
    assert refresh_generation(database, prediction) == before + 1
    _alias(database, "home-only", HOME)
    assert refresh_generation(database, prediction) == before + 2
    # An upsert that inserts no alias refreshes nothing.
    _alias(database, "home-only", HOME)
    assert refresh_generation(database, prediction) == before + 2
