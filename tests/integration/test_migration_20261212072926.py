"""External Predictions reads look rows up by key and return what the full views return."""

from __future__ import annotations

from uuid import UUID, uuid4

import psycopg
from psycopg import Connection

from tests.integration.test_live_context import FIXTURE
from tests.integration.test_public_reports import (
    PREDICTION,
    build,
    report_database,  # noqa: F401
)

MERGED_FIXTURE = UUID(int=9020)


def _predictions(connection: Connection, fixture: UUID | None, day_offset: int, count: int) -> None:
    """Alternating home and away picks, one source, captured one minute apart."""
    connection.execute(
        """INSERT INTO football.external_predictions
        (prediction_id,revision_sha256,source_code,source_page,prediction_date,
         original_date_text,collected_at,fixture_id,competition_text,home_team_text,
         away_team_text,market,selection,match_status)
        SELECT gen_random_uuid(),encode(sha256(convert_to(gen_random_uuid()::text,'UTF8')),'hex'),
         'manual_import',gen_random_uuid()::text,CURRENT_DATE+%(day)s::int,'synthetic',
         clock_timestamp()-make_interval(mins=>n),%(fixture)s::uuid,'Test','Home','Away',
         'RESULT_1X2',CASE WHEN n %% 2=0 THEN 'HOME_WIN' ELSE 'AWAY_WIN' END,
         CASE WHEN %(fixture)s::uuid IS NULL THEN 'UNMATCHED' ELSE 'MATCHED' END
        FROM generate_series(1,%(count)s::int) n""",
        {"day": day_offset, "fixture": fixture, "count": count},
    )


def _add_forecasts(connection: Connection, count: int) -> None:
    """Copies of the seeded forecast under new identities: a stand-in for history."""
    connection.execute(
        """INSERT INTO football.product_forecasts
        SELECT (jsonb_populate_record(f,jsonb_build_object(
            'forecast_id',gen_random_uuid(),
            'semantic_sha256',encode(sha256(convert_to('semantic'||n,'UTF8')),'hex'),
            'predictive_input_snapshot_sha256',encode(sha256(convert_to('input'||n,'UTF8')),'hex'),
            'model_artifact_sha256',encode(sha256(convert_to('artifact'||n,'UTF8')),'hex')))).*
        FROM football.product_forecasts f CROSS JOIN generate_series(1,%s::int) n
        WHERE f.forecast_id=(SELECT forecast_id FROM football.product_forecasts LIMIT 1)""",
        (count,),
    )


def _merge_into_fixture(connection: Connection) -> None:
    connection.execute(
        """INSERT INTO football.matches
        SELECT (jsonb_populate_record(m,jsonb_build_object('id',%s::uuid))).*
        FROM football.matches m WHERE m.id=%s""",
        (MERGED_FIXTURE, FIXTURE),
    )
    connection.execute(
        """INSERT INTO football.product_fixtures
        SELECT (jsonb_populate_record(f,jsonb_build_object('fixture_id',%s::uuid,
            'identity_status','PROVISIONAL'))).*
        FROM football.product_fixtures f WHERE f.fixture_id=%s""",
        (MERGED_FIXTURE, FIXTURE),
    )
    connection.execute(
        """INSERT INTO football.product_fixture_successors
        (member_fixture_id,successor_fixture_id,depth,resolution_versions)
        VALUES(%s,%s,1,ARRAY['OwnerFixtureDuplicateV1:test'])""",
        (MERGED_FIXTURE, FIXTURE),
    )


def test_scoped_reads_equal_the_full_view(report_database: str) -> None:  # noqa: F811
    with psycopg.connect(report_database) as connection:
        _merge_into_fixture(connection)
        # One fixture's revisions arrive on two days and through a merged fixture: the
        # later day's pick outranks this day's, so a dated read must still see it.
        _predictions(connection, FIXTURE, 0, 3)
        _predictions(connection, MERGED_FIXTURE, 1, 2)
        _predictions(connection, None, 0, 4)
        dated = (
            "SELECT array_agg(prediction_id) FROM football.external_predictions "
            "WHERE prediction_date=CURRENT_DATE"
        )
        fixture = f"SELECT ARRAY(SELECT football.external_fixture_prediction_ids('{FIXTURE}'))"
        for name, scope_query, expected_rows in (("day", dated, 5), ("fixture", fixture, 2)):
            scope = connection.execute(scope_query).fetchone()[0]
            view = connection.execute(
                "SELECT to_jsonb(c) FROM football.external_prediction_current c "
                "WHERE prediction_id=ANY(%s) ORDER BY prediction_id",
                (scope,),
            ).fetchall()
            scoped = connection.execute(
                "SELECT to_jsonb(c) FROM football.external_prediction_current_scoped(%s) c "
                "ORDER BY prediction_id",
                (scope,),
            ).fetchall()
            assert scoped == view, name
            assert len(view) == expected_rows, name
        assert connection.execute(
            """SELECT bool_and(ep.prediction_id IN (
                SELECT football.external_fixture_prediction_ids(ep.effective_fixture_id)))
            FROM football.external_prediction_effective ep
            WHERE ep.effective_fixture_id IS NOT NULL"""
        ).fetchone() == (True,)


def test_comparison_source_reads_one_forecast_however_many_are_stored(
    report_database: str,  # noqa: F811
) -> None:
    assert build(report_database, "COMPARISON", PREDICTION)["published"] == 1
    source = "SELECT football.public_comparison_source(%s)"
    reads = (
        "SELECT coalesce(seq_tup_read,0)+coalesce(idx_tup_fetch,0) "
        "FROM pg_stat_xact_user_tables WHERE relid='football.product_forecasts'::regclass"
    )
    with psycopg.connect(report_database) as connection:
        before = connection.execute(source, (PREDICTION,)).fetchone()
        _add_forecasts(connection, 500)
        connection.commit()
        connection.execute("ANALYZE football.product_forecasts")
        connection.commit()
        start = connection.execute(reads).fetchone()[0]
        assert connection.execute(source, (PREDICTION,)).fetchone() == before
        assert connection.execute(reads).fetchone()[0] - start <= 10


def test_previous_build_can_still_record_associations(
    report_database: str,  # noqa: F811
) -> None:
    """The new index does not restrict a second link in one prediction's chain."""
    with psycopg.connect(report_database) as connection:
        _predictions(connection, None, 0, 1)
        prediction = connection.execute(
            "SELECT prediction_id FROM football.external_predictions WHERE fixture_id IS NULL"
        ).fetchone()[0]
        previous = None
        for classification in ("UNMATCHED", "NEEDS_REVIEW"):
            link = uuid4()
            connection.execute(
                """INSERT INTO football.external_prediction_context_matches
                (context_match_id,prediction_id,previous_context_match_id,policy_version,basis,
                 classification,reason,candidate_fixture_ids,evidence,evidence_sha256)
                VALUES(%s,%s,%s,'test','POLICY',%s,'NO_CANDIDATE','{}','{}'::jsonb,%s)""",
                (link, prediction, previous, classification, uuid4().hex * 2),
            )
            previous = link
        assert connection.execute(
            "SELECT classification FROM football.external_prediction_context_current "
            "WHERE prediction_id=%s",
            (prediction,),
        ).fetchall() == [("NEEDS_REVIEW",)]
