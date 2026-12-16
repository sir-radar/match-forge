"""Verify sub-market slot partitioning in external_prediction_current and backfill idempotency."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import uuid4

import psycopg
import pytest
from football.markets.scoreline_derivation import market_slot
from football.product.external_prediction_derivation import backfill_scoreline_derived_predictions
from football.product.external_prediction_providers import btfstats_page_url, parse_btfstats
from football.product.external_predictions import retain_predictions
from psycopg import Connection

from tests.integration.test_live_context import FIXTURE
from tests.integration.test_public_reports import report_database  # noqa: F401


def _insert_pick(
    connection: Connection,
    *,
    source_code: str,
    market: str,
    selection: str,
    observed_at: datetime,
    provider_fixture_id: str = "ext-slot-1",
    source_page: str = "https://example.test/p",
) -> str:
    pred_id = str(uuid4())
    rev = str(uuid4()).replace("-", "") + str(uuid4()).replace("-", "")
    connection.execute(
        """INSERT INTO football.external_predictions
        (prediction_id, revision_sha256, source_code, source_page, prediction_date,
         original_date_text, collected_at, fixture_id, competition_text, home_team_text,
         away_team_text, market, selection, match_status, provider_code, provider_fixture_id)
        VALUES (%s, %s, %s, %s, CURRENT_DATE, '2026-12-16', %s,
                %s, 'Test League', 'Home FC', 'Away FC', %s, %s, 'MATCHED', %s, %s)""",
        (
            pred_id,
            rev[:64],
            source_code,
            source_page,
            observed_at,
            FIXTURE,
            market,
            selection,
            source_code,
            provider_fixture_id,
        ),
    )
    return pred_id


@pytest.mark.parametrize(
    ("market", "selection"),
    [
        ("TOTAL_GOALS", "TOTAL_OVER_2_5"),
        ("TOTAL_GOALS", "TOTAL_UNDER_0_5"),
        ("TEAM_GOALS", "HOME_OVER_1_5"),
        ("TEAM_GOALS", "AWAY_UNDER_0_5"),
        ("CLEAN_SHEET", "HOME_YES"),
        ("TEAM_TO_SCORE", "AWAY_NO"),
        ("RESULT_GOALS", "HOME_OVER_2_5"),
        ("DOUBLE_CHANCE_GOALS", "HOME_OR_DRAW_UNDER_3_5"),
        ("GOALS_BTTS", "OVER_2_5_YES"),
        ("RESULT_1X2", "HOME_WIN"),
    ],
)
def test_sql_external_market_slot_matches_python(
    report_database: str,  # noqa: F811
    market: str,
    selection: str,
) -> None:
    with psycopg.connect(report_database) as connection:
        row = connection.execute(
            "SELECT football.external_market_slot(%s, %s)",
            (market, selection),
        ).fetchone()
        assert row is not None
        assert row[0] == market_slot(market, selection)


def test_multiline_derived_markets_coexist_without_conflict_and_preserve_same_slot_conflicts(
    report_database: str,  # noqa: F811
) -> None:
    observed = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    with psycopg.connect(report_database) as connection:
        ids = [
            _insert_pick(
                connection,
                source_code="btfstats",
                market="TOTAL_GOALS",
                selection="TOTAL_OVER_1_5",
                observed_at=observed,
            ),
            _insert_pick(
                connection,
                source_code="btfstats",
                market="TOTAL_GOALS",
                selection="TOTAL_UNDER_2_5",
                observed_at=observed,
            ),
            _insert_pick(
                connection,
                source_code="btfstats",
                market="TEAM_GOALS",
                selection="HOME_OVER_0_5",
                observed_at=observed,
            ),
            _insert_pick(
                connection,
                source_code="btfstats",
                market="TEAM_GOALS",
                selection="AWAY_UNDER_0_5",
                observed_at=observed,
            ),
            _insert_pick(
                connection,
                source_code="btfstats",
                market="CLEAN_SHEET",
                selection="HOME_YES",
                observed_at=observed,
            ),
            _insert_pick(
                connection,
                source_code="btfstats",
                market="CLEAN_SHEET",
                selection="AWAY_NO",
                observed_at=observed,
            ),
        ]
        connection.commit()

        full_rows = connection.execute(
            """SELECT prediction_id::text, market, selection, source_revision_conflict
               FROM football.external_prediction_current
               WHERE prediction_id = ANY(%s::uuid[])
               ORDER BY prediction_id""",
            (ids,),
        ).fetchall()
        scoped_rows = connection.execute(
            """SELECT prediction_id::text, market, selection, source_revision_conflict
               FROM football.external_prediction_current_scoped(%s::uuid[])
               ORDER BY prediction_id""",
            (ids,),
        ).fetchall()
        assert len(full_rows) == len(ids)
        assert full_rows == scoped_rows
        assert all(row[3] is False for row in full_rows)

        # Contradiction in the same sub-market slot (2_5) must still flag conflict.
        conflict_ids = [
            _insert_pick(
                connection,
                source_code="predictz",
                market="TOTAL_GOALS",
                selection="TOTAL_OVER_2_5",
                observed_at=observed,
                provider_fixture_id="ext-slot-2",
            ),
            _insert_pick(
                connection,
                source_code="predictz",
                market="TOTAL_GOALS",
                selection="TOTAL_UNDER_2_5",
                observed_at=observed,
                provider_fixture_id="ext-slot-2",
                source_page="https://example.test/p2",
            ),
        ]
        connection.commit()
        conflict_rows = connection.execute(
            """SELECT prediction_id::text, source_revision_conflict
               FROM football.external_prediction_current
               WHERE prediction_id = ANY(%s::uuid[])""",
            (conflict_ids,),
        ).fetchall()
        assert len(conflict_rows) == 1
        assert conflict_rows[0][1] is True


def test_btfstats_persistence_and_backfill_are_idempotent(
    report_database: str,  # noqa: F811
) -> None:
    day = date(2026, 12, 16)
    collected = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    payload = (
        '{"date": "2026-12-16", "fixtures": [{"id": 9901, "ts": 1797433200, '
        '"country": "England", "league": "Premier League", "home": "Home", "away": "Away", '
        '"card": {"sc": [1, 3], "scp": 10}, "tips": []}]}'
    )
    from collections import Counter

    rows = parse_btfstats(payload, day, btfstats_page_url(day, day), Counter())
    with psycopg.connect(report_database) as connection:
        first_pub = retain_predictions(
            connection,
            rows,
            source_code="btfstats",
            collected_at=collected,
            commit=True,
            date_validated=True,
        )
        assert first_pub.inserted == len(rows)

        second_pub = retain_predictions(
            connection,
            rows,
            source_code="btfstats",
            collected_at=collected,
            commit=True,
            date_validated=True,
        )
        assert second_pub.inserted == 0
        assert second_pub.existing == len(rows)

        dry = backfill_scoreline_derived_predictions(
            connection, source_codes=("btfstats",), limit=50, dry_run=True
        )
        assert dry["inspected_correct_scores"] >= 1
        assert dry["derived_candidates"] == 0
