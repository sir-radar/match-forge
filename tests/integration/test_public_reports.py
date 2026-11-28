"""Read reports use shared work, immutable bytes and current source fingerprints."""

import hashlib
import json
import os
import subprocess
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product.public_reports import (
    run_pending_context_reports,
    run_pending_public_reports,
    run_public_reports,
)
from psycopg.errors import RaiseException

from tests.integration.test_live_context import (
    AWAY,
    COMPETITION,
    FIXTURE,
    HOME,
    KICKOFF,
    SNAPSHOT,
    _insert_forecast,
    _seed_fixture,
)
from tests.integration.test_product_analytics import _revision
from tests.integration.test_product_identity_upgrade import _migrate
from tests.integration.test_team_identity_correction import isolated_database

PREDICTION = UUID(int=9010)


@pytest.fixture
def report_database() -> Iterator[str]:
    with isolated_database() as url:
        with psycopg.connect(url) as connection:
            _seed_fixture(connection)
            _insert_forecast(connection, uuid4(), "a" * 64, "b" * 64)
            _revision(connection, 1)
            connection.execute(
                """UPDATE football.product_fixtures SET status='FINISHED',
                home_score=2,away_score=1,result_score_basis='REGULATION_90',identity_status='VERIFIED'
                WHERE fixture_id=%s""",
                (FIXTURE,),
            )
            connection.execute(
                """INSERT INTO football.external_predictions
                (prediction_id,revision_sha256,source_code,source_page,prediction_date,
                 original_date_text,collected_at,fixture_id,competition_text,home_team_text,
                 away_team_text,market,selection,match_status)
                VALUES(%s,%s,'r2bet','synthetic',CURRENT_DATE,
                 to_char(CURRENT_DATE,'FMDD')||'th, '||to_char(CURRENT_DATE,'Dy Mon YYYY'),
                 clock_timestamp(),%s,
                 'Test','Home','Away','RESULT_1X2','HOME_WIN','MATCHED')""",
                (PREDICTION, "e" * 64, FIXTURE),
            )
            connection.execute(
                """INSERT INTO football.external_prediction_date_reviews
                (prediction_id,source_date,date_status,reason)
                VALUES(%s,CURRENT_DATE,'VERIFIED','synthetic verified source date')""",
                (PREDICTION,),
            )
        yield url


def build(url: str, kind: str, scope: UUID, *, timezone: str = "UTC", **changes):
    with psycopg.connect(url) as connection:
        connection.execute("SELECT set_config('TimeZone',%s,false)", (timezone,))
        connection.commit()
        return run_public_reports(
            connection,
            **{
                "report_kind": kind,
                "scope_ids": (scope,),
                "horizon": "LATEST",
                "limit": 1,
                "lease_duration": timedelta(minutes=5),
                "code_commit_sha": "f" * 40,
                "dependency_lock_sha256": "d" * 64,
                **changes,
            },
        )


def test_reports_retry_exactly_and_leave_forecasts_unchanged(report_database):
    url = report_database
    with psycopg.connect(url) as connection:
        before = connection.execute(
            "SELECT to_jsonb(f) FROM football.product_forecasts f ORDER BY forecast_id"
        ).fetchall()
    for kind, scope in (
        ("PERFORMANCE", COMPETITION),
        ("CONTEXT", FIXTURE),
        ("COMPARISON", PREDICTION),
    ):
        assert build(url, kind, scope)["published"] == 1
        assert build(url, kind, scope, timezone="Pacific/Auckland")["busy_or_complete"] == 1
    with psycopg.connect(url) as connection:
        rows = connection.execute(
            "SELECT report_kind,input_bytes,input_sha256,record_bytes,record_sha256 "
            "FROM football.product_read_reports ORDER BY report_kind"
        ).fetchall()
        assert len(rows) == 3
        reports = {}
        for kind, inputs, digest, payload, result_digest in rows:
            assert hashlib.sha256(bytes(inputs)).hexdigest() == digest
            assert hashlib.sha256(bytes(payload)).hexdigest() == result_digest
            reports[kind] = json.loads(bytes(payload))
        assert reports["PERFORMANCE"]["forecasts"] == 1
        assert reports["COMPARISON"]["agreement"] == "AGREES"
        assert reports["COMPARISON"]["matchforge_probability"] == 0.6
        assert reports["CONTEXT"]["home_form"] == []
        assert (
            connection.execute(
                "SELECT to_jsonb(f) FROM football.product_forecasts f ORDER BY forecast_id"
            ).fetchall()
            == before
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM football.work_items "
                "WHERE work_type='READ_MODEL_PROJECTION' AND state='SUCCEEDED'"
            ).fetchone()[0]
            == 3
        )


def test_published_comparison_keeps_original_pre_match_forecast(report_database):
    assert build(report_database, "COMPARISON", PREDICTION)["published"] == 1
    source = "SELECT football.public_comparison_source(%s)"
    with psycopg.connect(report_database) as connection:
        before = connection.execute(source, (PREDICTION,)).fetchone()
        assert before is not None
        later = _revision(connection, 0.5, probabilities={"home": 0.2, "away": 0.6, "draw": 0.2})
        assert before[0]["forecast_id"] != str(later)
        assert connection.execute(source, (PREDICTION,)).fetchone() == before

    assert build(report_database, "COMPARISON", PREDICTION)["busy_or_complete"] == 1
    with psycopg.connect(report_database) as connection:
        assert connection.execute(
            """SELECT count(*) FROM football.product_read_reports
               WHERE report_kind='COMPARISON' AND scope_id=%s""",
            (PREDICTION,),
        ).fetchone() == (1,)


def test_pending_context_report_worker_publishes_and_completes_current_queue(report_database):
    with psycopg.connect(report_database) as connection:
        result = run_pending_context_reports(
            connection,
            code_commit_sha="f" * 40,
            dependency_lock_sha256="d" * 64,
        )
        assert result["selected"] == 1
        assert result["context_reports_published"] == 1
        assert result["context_reports_pending"] == 0
        assert connection.execute(
            """SELECT generation=completed_generation
            FROM football.product_context_report_refresh_work WHERE fixture_id=%s""",
            (FIXTURE,),
        ).fetchone() == (True,)


def test_normal_report_worker_builds_every_kind_and_horizon_and_corrects_results(report_database):
    with psycopg.connect(report_database) as connection:
        _revision(connection, 8 * 24)
        _revision(connection, 24)
        _revision(connection, 6)
        connection.commit()
        result = run_pending_public_reports(
            connection, code_commit_sha="f" * 40, dependency_lock_sha256="d" * 64
        )
        assert result["status"] == "COMPLETED", connection.execute(
            "SELECT report_kind,horizon,last_error FROM football.product_report_refresh_work "
            "WHERE last_error IS NOT NULL"
        ).fetchall()
        assert connection.execute(
            "SELECT horizon FROM football.product_read_reports "
            "WHERE report_kind='PERFORMANCE' ORDER BY horizon"
        ).fetchall() == [
            (horizon,) for horizon in sorted(("LATEST", "7D", "3D", "24H", "6H", "1H", "15M"))
        ]
        assert connection.execute(
            "SELECT count(*) FROM football.product_read_reports WHERE report_kind='COMPARISON'"
        ).fetchone() == (1,)
        # Each published forecast gets one immutable interpretation; the forecast
        # rows themselves are untouched by it.
        assert connection.execute(
            """SELECT count(*) FROM football.product_forecasts forecast
               WHERE NOT EXISTS (SELECT 1 FROM football.product_read_reports report
                   WHERE report.report_kind='INTERPRETATION'
                     AND report.scope_id=forecast.forecast_id)"""
        ).fetchone() == (0,)
        reliability = connection.execute(
            "SELECT convert_from(record_bytes,'UTF8')::jsonb FROM football.product_read_reports "
            "WHERE report_kind='MARKET_RELIABILITY'"
        ).fetchone()
        assert reliability is not None and reliability[0]["selections"]
        connection.execute(
            "UPDATE football.product_fixtures SET home_score=0,away_score=3 WHERE fixture_id=%s",
            (FIXTURE,),
        )
        connection.commit()
        result = run_pending_public_reports(
            connection, code_commit_sha="f" * 40, dependency_lock_sha256="d" * 64
        )
        assert result["status"] == "COMPLETED", connection.execute(
            "SELECT report_kind,horizon,last_error FROM football.product_report_refresh_work "
            "WHERE last_error IS NOT NULL"
        ).fetchall()
        assert connection.execute(
            "SELECT count(*) FROM football.product_report_refresh_work "
            "WHERE generation>completed_generation"
        ).fetchone() == (0,)
        assert connection.execute(
            "SELECT count(*) FROM football.product_read_reports WHERE report_kind='PERFORMANCE' "
            "AND horizon='LATEST'"
        ).fetchone() == (2,)


def test_snapshot_failure_does_not_abort_other_report_scopes(report_database, monkeypatch):
    from football.product import public_reports

    other_fixture = uuid4()
    with psycopg.connect(report_database) as connection:
        clone_fixture(connection, other_fixture)
    original = public_reports._snapshot

    def snapshot(connection, kind, scope, horizon):
        if scope == FIXTURE:
            raise ValueError("synthetic malformed scope")
        return original(connection, kind, scope, horizon)

    monkeypatch.setattr(public_reports, "_snapshot", snapshot)
    result = build(report_database, "CONTEXT", FIXTURE, scope_ids=(FIXTURE, other_fixture), limit=2)
    assert result["failed"] == 1 and result["published"] == 1
    assert result["status"] == "COMPLETED_WITH_ERRORS"


def test_context_selection_reserves_capacity_for_current_and_historical_work(report_database):
    current_fixture = uuid4()
    old_fixtures = [uuid4() for _ in range(40)]
    with psycopg.connect(report_database) as connection:
        for fixture in old_fixtures:
            clone_fixture(connection, fixture, KICKOFF - timedelta(days=400))
        now = connection.execute("SELECT clock_timestamp()").fetchone()[0]
        clone_fixture(connection, current_fixture, now + timedelta(hours=1))
        connection.execute(
            "UPDATE football.product_context_report_refresh_work "
            "SET requested_at=clock_timestamp()-interval '5 days' WHERE fixture_id=ANY(%s)",
            (old_fixtures,),
        )
        connection.commit()
        result = run_pending_context_reports(
            connection, limit=4, code_commit_sha="f" * 40, dependency_lock_sha256="d" * 64
        )
        assert result["selected"] == 4
        assert connection.execute(
            "SELECT generation=completed_generation "
            "FROM football.product_context_report_refresh_work WHERE fixture_id=%s",
            (current_fixture,),
        ).fetchone() == (True,)
        assert (
            connection.execute(
                "SELECT count(*) FROM football.product_context_report_refresh_work "
                "WHERE fixture_id=ANY(%s) AND generation=completed_generation",
                (old_fixtures,),
            ).fetchone()[0]
            >= 2
        )


def test_fixture_deletion_cascades_to_context_refresh_work(report_database):
    deleted_fixture = uuid4()
    with psycopg.connect(report_database) as connection:
        clone_fixture(connection, deleted_fixture)
        assert connection.execute(
            "SELECT count(*) FROM football.product_context_report_refresh_work WHERE fixture_id=%s",
            (deleted_fixture,),
        ).fetchone() == (1,)
        connection.execute(
            "DELETE FROM football.product_fixtures WHERE fixture_id=%s",
            (deleted_fixture,),
        )
        assert connection.execute(
            "SELECT count(*) FROM football.product_context_report_refresh_work WHERE fixture_id=%s",
            (deleted_fixture,),
        ).fetchone() == (0,)


def test_eligible_history_change_requeues_later_fixture_context(report_database):
    prior_fixture = uuid4()
    with psycopg.connect(report_database) as connection:
        run_pending_context_reports(
            connection,
            code_commit_sha="f" * 40,
            dependency_lock_sha256="d" * 64,
        )
        clone_fixture(connection, prior_fixture, KICKOFF - timedelta(days=30))
        connection.commit()
        run_pending_context_reports(
            connection,
            code_commit_sha="f" * 40,
            dependency_lock_sha256="d" * 64,
        )
        assert connection.execute(
            """SELECT generation=completed_generation
            FROM football.product_context_report_refresh_work WHERE fixture_id=%s""",
            (FIXTURE,),
        ).fetchone() == (True,)
        connection.execute(
            """INSERT INTO football.product_match_history_decisions
            (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
             source_provider_code,source_snapshot_id,source_kickoff_precision,eligible,reason,source_known_at)
            VALUES(%s,%s,%s,%s,%s,2,1,'live_context_test',%s,'EXACT',true,
                   'synthetic eligible history',clock_timestamp())""",
            (prior_fixture, COMPETITION, HOME, AWAY, KICKOFF - timedelta(days=30), SNAPSHOT),
        )
        assert connection.execute(
            """SELECT generation>completed_generation
            FROM football.product_context_report_refresh_work WHERE fixture_id=%s""",
            (FIXTURE,),
        ).fetchone() == (True,)


@pytest.mark.parametrize("eligible", [True, False])
def test_history_statement_requests_one_context_generation_per_target(report_database, eligible):
    with psycopg.connect(report_database) as connection:
        before = connection.execute(
            "SELECT generation FROM football.product_context_report_refresh_work "
            "WHERE fixture_id=%s",
            (FIXTURE,),
        ).fetchone()[0]
        connection.execute(
            """INSERT INTO football.product_match_history_decisions
            (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
             source_provider_code,source_snapshot_id,source_kickoff_precision,eligible,reason,source_known_at)
            SELECT %s,%s,%s,%s,%s - n*interval '1 day',2,1,
                   'live_context_test',%s,'EXACT',%s,'batch history',clock_timestamp()
            FROM generate_series(1,40) n""",
            (FIXTURE, COMPETITION, HOME, AWAY, KICKOFF, SNAPSHOT, eligible),
        )
        # The changed history fixture itself is excluded, even for a multirow statement.
        assert connection.execute(
            "SELECT generation FROM football.product_context_report_refresh_work "
            "WHERE fixture_id=%s",
            (FIXTURE,),
        ).fetchone() == (before,)
        target = uuid4()
        clone_fixture(connection, target, KICKOFF + timedelta(days=1))
        before = connection.execute(
            "SELECT generation FROM football.product_context_report_refresh_work "
            "WHERE fixture_id=%s",
            (target,),
        ).fetchone()[0]
        connection.execute(
            """INSERT INTO football.product_match_history_decisions
            (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
             source_provider_code,source_snapshot_id,source_kickoff_precision,eligible,reason,source_known_at)
            SELECT %s,%s,%s,%s,%s - n*interval '1 day',2,1,
                   'live_context_test',%s,'EXACT',%s,'batch history',clock_timestamp()
            FROM generate_series(1,40) n""",
            (FIXTURE, COMPETITION, HOME, AWAY, KICKOFF, SNAPSHOT, eligible),
        )
        assert connection.execute(
            "SELECT generation FROM football.product_context_report_refresh_work "
            "WHERE fixture_id=%s",
            (target,),
        ).fetchone() == (before + 1,)


@pytest.mark.parametrize(
    ("precision", "history_delta", "knowledge_delta", "expected"),
    [
        ("EXACT", timedelta(hours=-1), timedelta(days=-1), True),
        ("EXACT", timedelta(), timedelta(days=-1), False),
        ("DATE_ONLY", timedelta(hours=-1), timedelta(days=-1), False),
        ("DATE_ONLY", timedelta(days=-1), timedelta(days=-1), True),
        ("EXACT", timedelta(days=-1), timedelta(days=1), False),
        ("EXACT", timedelta(days=-1), timedelta(), True),
    ],
)
def test_batched_context_invalidation_preserves_time_boundaries(
    report_database, precision, history_delta, knowledge_delta, expected
):
    target = uuid4()
    with psycopg.connect(report_database) as connection:
        clone_fixture(connection, target)
        before = connection.execute(
            "SELECT generation FROM football.product_context_report_refresh_work "
            "WHERE fixture_id=%s",
            (target,),
        ).fetchone()[0]
        with connection.transaction(force_rollback=True):
            connection.execute(
                """INSERT INTO football.product_match_history_decisions
                (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
                 source_provider_code,source_snapshot_id,source_kickoff_precision,eligible,reason,source_known_at)
                SELECT %s,%s,%s,%s,%s,2,1,'live_context_test',%s,%s,true,'batch history',%s
                FROM generate_series(1,3)""",
                (
                    FIXTURE,
                    COMPETITION,
                    HOME,
                    AWAY,
                    KICKOFF + history_delta,
                    SNAPSHOT,
                    precision,
                    KICKOFF + knowledge_delta,
                ),
            )
            assert connection.execute(
                "SELECT generation FROM football.product_context_report_refresh_work "
                "WHERE fixture_id=%s",
                (target,),
            ).fetchone() == (before + int(expected),)
        assert connection.execute(
            "SELECT generation FROM football.product_context_report_refresh_work "
            "WHERE fixture_id=%s",
            (target,),
        ).fetchone() == (before,)


def test_concurrent_history_batches_preserve_pending_context_generation(report_database):
    targets = [uuid4(), uuid4()]
    with psycopg.connect(report_database) as connection:
        for target in targets:
            clone_fixture(connection, target, KICKOFF + timedelta(days=1))
        captured = dict(
            connection.execute(
                "SELECT fixture_id,generation FROM football.product_context_report_refresh_work "
                "WHERE fixture_id=ANY(%s)",
                (targets,),
            ).fetchall()
        )

    def write_batch(_):
        with psycopg.connect(report_database) as connection:
            connection.execute("SET LOCAL statement_timeout='5s'")
            connection.execute(
                """INSERT INTO football.product_match_history_decisions
                (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
                 source_provider_code,source_snapshot_id,source_kickoff_precision,eligible,reason,source_known_at)
                SELECT %s,%s,%s,%s,%s,2,1,'live_context_test',%s,'EXACT',true,
                       'concurrent history',clock_timestamp() FROM generate_series(1,5)""",
                (FIXTURE, COMPETITION, HOME, AWAY, KICKOFF, SNAPSHOT),
            )

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(write_batch, range(2)))
    with psycopg.connect(report_database) as connection:
        for target, generation in captured.items():
            # A worker completing its captured generation cannot consume later requests.
            connection.execute(
                "UPDATE football.product_context_report_refresh_work SET completed_generation=%s "
                "WHERE fixture_id=%s",
                (generation, target),
            )
            assert connection.execute(
                "SELECT generation,completed_generation "
                "FROM football.product_context_report_refresh_work "
                "WHERE fixture_id=%s",
                (target,),
            ).fetchone() == (generation + 2, generation)


def test_history_context_upgrade_preserves_decisions_forecasts_and_queue():
    with isolated_database("202611020200") as url:
        with psycopg.connect(url) as connection:
            _seed_fixture(connection)
            _insert_forecast(connection, uuid4(), "a" * 64, "b" * 64)
            connection.execute(
                """INSERT INTO football.product_match_history_decisions
                (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
                 source_provider_code,source_snapshot_id,source_kickoff_precision,eligible,reason,source_known_at)
                VALUES(%s,%s,%s,%s,%s,2,1,'live_context_test',%s,'EXACT',true,
                       'prior decision',clock_timestamp())""",
                (FIXTURE, COMPETITION, HOME, AWAY, KICKOFF, SNAPSHOT),
            )
            tables = (
                "product_match_history_decisions",
                "product_forecasts",
                "product_context_report_refresh_work",
            )
            before = {
                table: connection.execute(f"SELECT to_jsonb(t) FROM football.{table} t").fetchall()
                for table in tables
            }
        _migrate(url, "up")
        _migrate(url, "up")
        with psycopg.connect(url) as connection:
            # An empty statement has no invalidations; migration never rebuilds old rows.
            connection.execute(
                "INSERT INTO football.product_match_history_decisions "
                "SELECT * FROM football.product_match_history_decisions WHERE false"
            )
            assert {
                table: connection.execute(f"SELECT to_jsonb(t) FROM football.{table} t").fetchall()
                for table in tables
            } == before


def test_upcoming_fixture_refresh_change_requeues_earlier_context(report_database):
    future_fixture = uuid4()
    with psycopg.connect(report_database) as connection:
        clone_fixture(connection, future_fixture, KICKOFF + timedelta(days=3))
        connection.commit()
        run_pending_context_reports(
            connection,
            code_commit_sha="f" * 40,
            dependency_lock_sha256="d" * 64,
        )
        assert connection.execute(
            """SELECT generation=completed_generation
            FROM football.product_context_report_refresh_work WHERE fixture_id=%s""",
            (FIXTURE,),
        ).fetchone() == (True,)
        connection.commit()
        connection.execute(
            "UPDATE football.product_fixtures SET updated_at=%s WHERE fixture_id=%s",
            (KICKOFF + timedelta(days=1), future_fixture),
        )
        assert connection.execute(
            """SELECT generation>completed_generation
            FROM football.product_context_report_refresh_work WHERE fixture_id=%s""",
            (FIXTURE,),
        ).fetchone() == (True,)


def test_historical_team_name_change_requeues_context_with_that_opponent(report_database):
    prior_fixture = uuid4()
    with psycopg.connect(report_database) as connection:
        clone_fixture(connection, prior_fixture, KICKOFF - timedelta(days=30))
        connection.execute(
            """INSERT INTO football.product_match_history_decisions
            (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
             source_provider_code,source_snapshot_id,source_kickoff_precision,eligible,reason,source_known_at)
            VALUES(%s,%s,%s,%s,%s,2,1,'live_context_test',%s,'EXACT',true,
                   'synthetic eligible history',clock_timestamp())""",
            (prior_fixture, COMPETITION, HOME, AWAY, KICKOFF - timedelta(days=30), SNAPSHOT),
        )
        connection.commit()
        run_pending_context_reports(
            connection,
            code_commit_sha="f" * 40,
            dependency_lock_sha256="d" * 64,
        )
        assert connection.execute(
            """SELECT generation=completed_generation
            FROM football.product_context_report_refresh_work WHERE fixture_id=%s""",
            (FIXTURE,),
        ).fetchone() == (True,)
        connection.execute(
            "UPDATE football.product_teams SET name=name || ' United' WHERE team_id=%s",
            (HOME,),
        )
        assert connection.execute(
            """SELECT generation>completed_generation
            FROM football.product_context_report_refresh_work WHERE fixture_id=%s""",
            (FIXTURE,),
        ).fetchone() == (True,)


@pytest.mark.parametrize(
    ("precision", "history_delta", "knowledge_delta", "eligible", "expected"),
    [
        ("EXACT", timedelta(hours=-1), timedelta(hours=-2), True, True),
        ("EXACT", timedelta(), timedelta(hours=-2), True, False),
        ("DATE_ONLY", timedelta(hours=-1), timedelta(hours=-2), True, False),
        ("DATE_ONLY", timedelta(days=-1), timedelta(hours=-2), True, True),
        ("EXACT", timedelta(days=-1), timedelta(hours=1), True, False),
        ("EXACT", timedelta(days=-1), timedelta(hours=-2), False, False),
    ],
)
def test_team_name_refresh_keeps_dated_eligibility_and_one_generation(
    report_database, precision, history_delta, knowledge_delta, eligible, expected
):
    target, prior = uuid4(), uuid4()
    with psycopg.connect(report_database) as connection:
        observed, kickoff = connection.execute(
            "SELECT clock_timestamp(),date_trunc('day',clock_timestamp())+interval '36 hours'"
        ).fetchone()
        clone_fixture(connection, target, kickoff)
        clone_fixture(connection, prior, kickoff + history_delta)
        connection.execute(
            """INSERT INTO football.product_match_history_decisions
            (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
             source_provider_code,source_snapshot_id,source_kickoff_precision,eligible,reason,
             source_known_at)
            SELECT %s,%s,%s,%s,%s,2,1,'live_context_test',%s,%s,%s,'name refresh history',%s
            FROM generate_series(1,3)""",
            (
                prior,
                COMPETITION,
                HOME,
                AWAY,
                kickoff + history_delta,
                SNAPSHOT,
                precision,
                eligible,
                observed + knowledge_delta,
            ),
        )
        before = connection.execute(
            "SELECT generation FROM football.product_context_report_refresh_work "
            "WHERE fixture_id=%s",
            (target,),
        ).fetchone()[0]
        connection.execute(
            "UPDATE football.product_teams SET name=name || ' United' WHERE team_id=%s", (HOME,)
        )
        assert connection.execute(
            "SELECT generation FROM football.product_context_report_refresh_work "
            "WHERE fixture_id=%s",
            (target,),
        ).fetchone() == (before + int(expected),)
        connection.execute("UPDATE football.product_teams SET name=name WHERE team_id=%s", (HOME,))
        assert connection.execute(
            "SELECT generation FROM football.product_context_report_refresh_work "
            "WHERE fixture_id=%s",
            (target,),
        ).fetchone() == (before + int(expected),)


def test_team_name_refresh_keeps_history_eligible_before_later_withdrawal(report_database):
    target, prior = uuid4(), uuid4()
    with psycopg.connect(report_database) as connection:
        observed = connection.execute("SELECT clock_timestamp()").fetchone()[0]
        clone_fixture(connection, target)
        clone_fixture(connection, prior, observed - timedelta(days=1))
        connection.execute(
            """INSERT INTO football.product_match_history_decisions
            (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
             source_provider_code,source_snapshot_id,source_kickoff_precision,eligible,reason,
             source_known_at)
            VALUES(%s,%s,%s,%s,%s,2,1,'live_context_test',%s,'EXACT',true,
                   'earlier eligible history',%s)""",
            (
                prior,
                COMPETITION,
                HOME,
                AWAY,
                observed - timedelta(days=1),
                SNAPSHOT,
                observed - timedelta(hours=2),
            ),
        )
        kickoff = connection.execute("SELECT clock_timestamp()").fetchone()[0]
        connection.execute(
            "UPDATE football.product_fixtures SET kickoff_at=%s WHERE fixture_id=%s",
            (kickoff, target),
        )
        connection.execute(
            """INSERT INTO football.product_match_history_decisions
            (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
             source_provider_code,source_snapshot_id,source_kickoff_precision,eligible,reason,
             source_known_at)
            VALUES(%s,%s,%s,%s,%s,2,1,'live_context_test',%s,'EXACT',false,
                   'later withdrawal',%s)""",
            (
                prior,
                COMPETITION,
                HOME,
                AWAY,
                observed - timedelta(days=1),
                SNAPSHOT,
                observed - timedelta(hours=2),
            ),
        )
        assert connection.execute(
            "SELECT fixture_id FROM football.product_eligible_team_history_at(%s,ARRAY[%s::uuid])",
            (kickoff, HOME),
        ).fetchall() == [(prior,)]
        assert (
            connection.execute(
                "SELECT fixture_id FROM football.product_eligible_team_history_at("
                "statement_timestamp(),ARRAY[%s::uuid])",
                (HOME,),
            ).fetchall()
            == []
        )
        before = connection.execute(
            "SELECT generation FROM football.product_context_report_refresh_work "
            "WHERE fixture_id=%s",
            (target,),
        ).fetchone()[0]
        connection.execute(
            "UPDATE football.product_teams SET name=name || ' United' WHERE team_id=%s", (HOME,)
        )
        assert connection.execute(
            "SELECT generation FROM football.product_context_report_refresh_work "
            "WHERE fixture_id=%s",
            (target,),
        ).fetchone() == (before + 1,)


def test_team_name_refresh_includes_opponents_absent_from_target_participants(report_database):
    prior, opponent = uuid4(), uuid4()
    with psycopg.connect(report_database) as connection:
        connection.execute(
            "INSERT INTO football.teams(id,entity_kind) VALUES(%s,'club')", (opponent,)
        )
        connection.execute(
            "INSERT INTO football.product_teams(team_id,name,country,updated_at) "
            "VALUES(%s,'Opponent','Test',clock_timestamp())",
            (opponent,),
        )
        clone_fixture(connection, prior, KICKOFF - timedelta(days=30))
        connection.execute(
            "UPDATE football.product_fixtures SET away_team_id=%s WHERE fixture_id=%s",
            (opponent, prior),
        )
        connection.execute(
            """INSERT INTO football.product_match_history_decisions
            (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
             source_provider_code,source_snapshot_id,source_kickoff_precision,eligible,reason,
             source_known_at)
            VALUES(%s,%s,%s,%s,%s,2,1,'live_context_test',%s,'EXACT',true,
                   'historical opponent',clock_timestamp())""",
            (prior, COMPETITION, HOME, opponent, KICKOFF - timedelta(days=30), SNAPSHOT),
        )
        before = connection.execute(
            "SELECT generation FROM football.product_context_report_refresh_work "
            "WHERE fixture_id=%s",
            (FIXTURE,),
        ).fetchone()[0]
        connection.execute(
            "UPDATE football.product_teams SET name='Opponent United' WHERE team_id=%s", (opponent,)
        )
        assert connection.execute(
            "SELECT generation FROM football.product_context_report_refresh_work "
            "WHERE fixture_id=%s",
            (FIXTURE,),
        ).fetchone() == (before + 1,)
        source = connection.execute(
            "SELECT football.public_context_source(%s)", (FIXTURE,)
        ).fetchone()[0]
        assert source["history"][0]["away_team"] == "Opponent United"


@pytest.mark.parametrize(
    "mutation",
    [
        "UPDATE football.product_read_reports SET horizon='1H'",
        "DELETE FROM football.product_read_reports",
        "TRUNCATE football.product_read_reports",
    ],
)
def test_report_versions_cannot_be_changed_or_deleted(report_database, mutation):
    assert build(report_database, "PERFORMANCE", COMPETITION)["published"] == 1
    with (
        psycopg.connect(report_database) as connection,
        pytest.raises(RaiseException, match="immutable"),
    ):
        connection.execute(mutation)


def test_late_result_correction_invalidates_old_report_without_rewriting_it(report_database):
    url = report_database
    assert build(url, "PERFORMANCE", COMPETITION)["published"] == 1
    with psycopg.connect(url) as connection:
        old = connection.execute(
            "SELECT input_sha256,record_sha256 FROM football.product_read_reports"
        ).fetchone()
        connection.execute(
            "UPDATE football.product_fixtures SET home_score=0,away_score=3 WHERE fixture_id=%s",
            (FIXTURE,),
        )
        assert (
            connection.execute(
                """SELECT count(*) FROM football.product_read_reports r
            JOIN football.public_performance_source(%s,0) s
                ON s.source_fingerprint=r.source_fingerprint""",
                (COMPETITION,),
            ).fetchone()[0]
            == 0
        )
    assert build(url, "PERFORMANCE", COMPETITION)["published"] == 1
    with psycopg.connect(url) as connection:
        assert connection.execute(
            "SELECT record_sha256 FROM football.product_read_reports WHERE input_sha256=%s",
            (old[0],),
        ).fetchone() == (old[1],)
        assert (
            connection.execute("SELECT count(*) FROM football.product_read_reports").fetchone()[0]
            == 2
        )


def test_context_source_seals_target_outcomes_even_after_earlier_revision(report_database):
    with psycopg.connect(report_database) as connection:
        connection.execute(
            """INSERT INTO football.product_match_history_decisions
            (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
             source_provider_code,source_snapshot_id,source_kickoff_precision,eligible,reason,source_known_at)
            VALUES(%s,%s,%s,%s,clock_timestamp()-interval '30 days',9,8,'live_context_test',%s,
                'EXACT',true,'synthetic earlier target revision',clock_timestamp())""",
            (FIXTURE, COMPETITION, HOME, AWAY, SNAPSHOT),
        )
        cutoff = connection.execute("SELECT clock_timestamp()").fetchone()[0]
        assert connection.execute(
            "SELECT fixture_id FROM football.product_eligible_team_history_at(%s,ARRAY[%s::uuid])",
            (cutoff, HOME),
        ).fetchone() == (FIXTURE,)
        source = connection.execute(
            "SELECT football.public_context_source(%s)", (FIXTURE,)
        ).fetchone()[0]
        assert source["history"] == [] and source["kickoff_at"] == KICKOFF.isoformat()
        current = connection.execute(
            "SELECT football.public_context_source_v2(%s)", (FIXTURE,)
        ).fetchone()[0]
        assert current["history"] == [] and current["results"] == []
        assert current["form_policy_version"] == "form-policy-v1"


def test_go_retrieves_python_reports_and_rejects_missing_stale_versions(report_database):
    from datetime import UTC, datetime

    from football.product.external_prediction_recovery import settle_pending_predictions

    with psycopg.connect(report_database) as connection:
        settle_pending_predictions(connection, datetime.now(UTC))
    url = report_database
    canonical_fixture = UUID("00000000-0000-4000-8000-000000001fa8")
    with psycopg.connect(url) as connection:
        clone_fixture(connection, canonical_fixture)
    assert build(url, "CONTEXT", canonical_fixture)["published"] == 1
    for kind, scope in (
        ("PERFORMANCE", COMPETITION),
        ("CONTEXT", FIXTURE),
        ("COMPARISON", PREDICTION),
    ):
        assert build(url, kind, scope)["published"] == 1
    result = subprocess.run(
        [
            "go",
            "test",
            "./internal/app",
            "-run",
            "^TestPublicReadReportsDatabase$",
            "-count=1",
            "-v",
        ],
        cwd="go/api",
        env={**os.environ, "TEST_DATABASE_URL": url},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "--- PASS: TestPublicReadReportsDatabase" in result.stdout
    print(result.stdout)


def test_failed_publication_rolls_back_report_and_retries_same_work(report_database, monkeypatch):
    from football.product import public_reports

    original = public_reports.acquire_locks

    def fail(*args, **kwargs):
        raise ValueError("synthetic publication failure")

    monkeypatch.setattr(public_reports, "acquire_locks", fail)
    assert build(report_database, "PERFORMANCE", COMPETITION)["failed"] == 1
    with psycopg.connect(report_database) as connection:
        assert (
            connection.execute("SELECT count(*) FROM football.product_read_reports").fetchone()[0]
            == 0
        )
        assert connection.execute("SELECT state FROM football.work_items").fetchone() == (
            "RETRY_WAIT",
        )
    monkeypatch.setattr(public_reports, "acquire_locks", original)
    assert build(report_database, "PERFORMANCE", COMPETITION)["published"] == 1
    with psycopg.connect(report_database) as connection:
        assert connection.execute(
            "SELECT count(*),max(attempt_count) FROM football.work_items"
        ).fetchone() == (1, 2)


def test_cancelled_claim_cannot_publish(report_database, monkeypatch):
    from football.work.storage import WorkRegistry

    original = WorkRegistry.claim

    def cancel_after_claim(self, *args, **kwargs):
        claim = original(self, *args, **kwargs)
        assert claim is not None
        self.cancel(claim.work_id)
        return claim

    monkeypatch.setattr(WorkRegistry, "claim", cancel_after_claim)
    assert build(report_database, "PERFORMANCE", COMPETITION)["lease_lost"] == 1
    with psycopg.connect(report_database) as connection:
        assert (
            connection.execute("SELECT count(*) FROM football.product_read_reports").fetchone()[0]
            == 0
        )
        assert connection.execute("SELECT state FROM football.work_items").fetchone() == (
            "CANCELLED",
        )


def test_operator_command_publishes_through_the_common_registry(report_database):
    import io

    from football.cli.main import run

    output, errors = io.StringIO(), io.StringIO()
    assert (
        run(
            [
                "--database-url",
                report_database,
                "--code-commit-sha",
                "f" * 40,
                "--dependency-lock-sha256",
                "d" * 64,
                "models",
                "public-reports",
                "--report-kind",
                "PERFORMANCE",
                "--scope-id",
                str(COMPETITION),
                "--limit",
                "1",
                "--lease-seconds",
                "300",
            ],
            environ={},
            stdout=output,
            stderr=errors,
        )
        == 0
    ), errors.getvalue()
    assert json.loads(output.getvalue())["published"] == 1


def clone_fixture(connection, fixture, kickoff=None):
    connection.execute(
        "INSERT INTO football.matches(id,competition_id,season_id) "
        "SELECT %s,competition_id,season_id FROM football.matches WHERE id=%s",
        (fixture, FIXTURE),
    )
    connection.execute(
        "INSERT INTO football.product_fixtures "
        "SELECT (jsonb_populate_record(NULL::football.product_fixtures,"
        "to_jsonb(f)||jsonb_build_object("
        "'fixture_id',%s::text,'kickoff_at',coalesce(%s::timestamptz,f.kickoff_at),"
        "'updated_at',statement_timestamp()))).* "
        "FROM football.product_fixtures f WHERE f.fixture_id=%s",
        (fixture, kickoff, FIXTURE),
    )


def test_context_input_retains_coach_lineup_and_upcoming_fixture_references(report_database):
    url = report_database
    prior_fixture, next_fixture = uuid4(), uuid4()
    references = {}
    with psycopg.connect(url) as connection:
        now = connection.execute("SELECT statement_timestamp()").fetchone()[0]
        clone_fixture(connection, prior_fixture, now - timedelta(days=2))
        clone_fixture(connection, next_fixture, KICKOFF + timedelta(days=3))
        for team in (HOME, AWAY):
            coach, observation, lineup = uuid4(), uuid4(), uuid4()
            references[str(team)] = (str(observation), str(lineup))
            connection.execute(
                """INSERT INTO football.product_coach_observations
                (coach_observation_id,team_id,coach_id,effective_at,observed_at,known_at,
                 provider,source_snapshot_id,source_checksum)
                VALUES(%s,%s,%s,%s,%s,%s,'live_context_test',%s,%s)""",
                (observation, team, coach, now - timedelta(days=4), now, now, SNAPSHOT, "1" * 64),
            )
            connection.execute(
                """INSERT INTO football.product_lineup_observations
                (lineup_observation_id,fixture_id,team_id,kickoff_at,lineup_mode,coach_id,
                 observed_at,known_at,provider,source_snapshot_id,source_checksum)
                VALUES(%s,%s,%s,%s,'CONFIRMED',%s,%s,%s,'live_context_test',%s,%s)""",
                (
                    lineup,
                    prior_fixture,
                    team,
                    now - timedelta(days=2),
                    coach,
                    now,
                    now,
                    SNAPSHOT,
                    "2" * 64,
                ),
            )
    assert build(url, "CONTEXT", FIXTURE)["published"] == 1
    with psycopg.connect(url) as connection:
        inputs, payload = connection.execute(
            "SELECT input_bytes,record_bytes FROM football.product_read_reports"
        ).fetchone()
    inputs, report = json.loads(bytes(inputs)), json.loads(bytes(payload))
    for row in inputs["source_manifest"]["coaches"]:
        assert (
            row["coach_observation_id"],
            row["prior_lineups"][0]["lineup_observation_id"],
        ) == references[row["team_id"]]
        assert row["source_snapshot_id"] == str(SNAPSHOT)
        assert row["prior_lineups"][0]["source_snapshot_id"] == str(SNAPSHOT)
    assert [row["team_id"] for row in report["coach_context"]] == [str(HOME), str(AWAY)]
    assert all(row["matches_under_coach"] == 1 for row in report["coach_context"])
    assert all(row["days_to_next_match"] == 3 for row in report["rest_context"].values())
    assert all(
        row["fixture_id"] == str(next_fixture) for row in inputs["source_manifest"]["upcoming"]
    )


def _publish_current_bucket_forecast(report_database):
    from pathlib import Path

    from football.product.domain import FinishedMatch, forecast_from_history
    from psycopg.types.json import Jsonb

    forecast = forecast_from_history(
        artifact_path=Path(
            "docs/evaluation/pitchapi-v3-models/pitchapi-v3-reference-artifact.json"
        ),
        target_kickoff=KICKOFF,
        home_team_id=HOME,
        away_team_id=AWAY,
        history=[
            FinishedMatch(uuid4(), KICKOFF - timedelta(days=20 + index), HOME, AWAY, 2, 1)
            for index in range(10)
        ],
    )
    assert forecast is not None
    probabilities = {
        "home": forecast.home_probability,
        "draw": forecast.draw_probability,
        "away": forecast.away_probability,
        "total_over_2_5": sum(forecast.total_goal_distribution[3:]),
        "btts_yes": forecast.btts_yes,
    }
    identity = uuid4()
    with psycopg.connect(report_database) as connection:
        connection.execute(
            """INSERT INTO football.product_forecasts
            SELECT (jsonb_populate_record(NULL::football.product_forecasts,to_jsonb(f)||
                jsonb_build_object('forecast_id',%s::uuid,'semantic_sha256',%s::text,
                    'payload_sha256',%s::text,'predictive_input_snapshot_sha256',%s::text,
                    'created_at',f.created_at+interval '1 minute',
                    'football_cutoff',f.football_cutoff+interval '1 minute',
                    'knowledge_cutoff',f.knowledge_cutoff+interval '1 minute',
                    'probabilities',%s::jsonb,'score_matrix',%s::jsonb,
                    'score_matrix_version','compact-buckets-v2'))).*
            FROM football.product_forecasts f ORDER BY created_at DESC,forecast_id DESC LIMIT 1""",
            (
                identity,
                identity.hex * 2,
                identity.hex * 2,
                identity.hex * 2,
                Jsonb(probabilities),
                Jsonb(list(forecast.score_matrix)),
            ),
        )


def test_current_product_bucket_contract_publishes_a_performance_report(report_database):
    _publish_current_bucket_forecast(report_database)
    assert build(report_database, "PERFORMANCE", COMPETITION)["published"] == 1
    with psycopg.connect(report_database) as connection:
        inputs, payload = connection.execute(
            "SELECT input_bytes,record_bytes FROM football.product_read_reports"
        ).fetchone()
    assert (
        json.loads(bytes(inputs))["source_manifest"][0]["score_matrix_version"]
        == "compact-buckets-v2"
    )
    assert json.loads(bytes(payload))["forecasts"] == 1


def test_normal_go_scheduler_launches_report_worker_without_browser_or_manual_cli(report_database):
    with psycopg.connect(report_database) as connection:
        _revision(connection, 24)
        _revision(connection, 6)
    result = subprocess.run(
        [
            "go",
            "test",
            "./internal/app",
            "-run",
            "^TestScheduledPublicReportsDatabase$",
            "-count=1",
            "-v",
        ],
        cwd="go/api",
        env={**os.environ, "TEST_DATABASE_URL": report_database},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "--- PASS: TestScheduledPublicReportsDatabase" in result.stdout


def test_comparison_excludes_postkickoff_and_future_cutoff_forecast_revisions(report_database):
    with psycopg.connect(report_database) as connection:
        eligible = connection.execute(
            "SELECT football.public_comparison_source(%s)->>'forecast_id'", (PREDICTION,)
        ).fetchone()[0]
        connection.execute(
            "UPDATE football.product_fixtures SET kickoff_at=%s WHERE fixture_id=%s",
            (KICKOFF + timedelta(hours=2), FIXTURE),
        )
        _revision(connection, -1)
        connection.execute(
            "UPDATE football.product_fixtures SET kickoff_at=%s WHERE fixture_id=%s",
            (KICKOFF, FIXTURE),
        )
        assert (
            connection.execute(
                "SELECT football.public_comparison_source(%s)->>'forecast_id'", (PREDICTION,)
            ).fetchone()[0]
            == eligible
        )
        connection.commit()
        _verify_prematch_reader(report_database, eligible)
        invalid = uuid4()
        # A forecast whose cutoffs follow its issue time cannot be stored at all.
        with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
            connection.execute(
                """INSERT INTO football.product_forecasts
                SELECT (jsonb_populate_record(NULL::football.product_forecasts,to_jsonb(f)||
                    jsonb_build_object('forecast_id',%s::uuid,'semantic_sha256',%s::text,
                        'payload_sha256',%s::text,'predictive_input_snapshot_sha256',%s::text,
                        'created_at',%s::timestamptz,'football_cutoff',%s::timestamptz,
                        'knowledge_cutoff',%s::timestamptz))).*
                FROM football.product_forecasts f ORDER BY created_at LIMIT 1""",
                (
                    invalid,
                    invalid.hex * 2,
                    invalid.hex * 2,
                    invalid.hex * 2,
                    KICKOFF - timedelta(minutes=1),
                    KICKOFF,
                    KICKOFF,
                ),
            )
        assert (
            connection.execute(
                "SELECT football.public_comparison_source(%s)->>'forecast_id'", (PREDICTION,)
            ).fetchone()[0]
            == eligible
        )

        connection.execute(
            "UPDATE football.product_fixtures SET kickoff_at=%s,"
            "forecast_availability='FORECAST_AVAILABLE' "
            "WHERE fixture_id=%s",
            (KICKOFF - timedelta(hours=26), FIXTURE),
        )
        connection.commit()
        assert (
            connection.execute(
                "SELECT football.public_comparison_source(%s)->>'forecast_id'", (PREDICTION,)
            ).fetchone()[0]
            is None
        )
        connection.commit()
        _verify_prematch_reader(report_database, "")


def _verify_prematch_reader(database_url, expected):
    result = subprocess.run(
        [
            "go",
            "test",
            "./internal/app",
            "-run",
            "^TestPrematchFixtureEligibilityDatabase$",
            "-count=1",
        ],
        cwd="go/api",
        env=os.environ | {"TEST_DATABASE_URL": database_url, "TEST_EXPECTED_FORECAST_ID": expected},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
