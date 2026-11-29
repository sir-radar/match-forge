"""Football-Data.co.uk kick-off times are UK local time for every main-league file.

Parser v1/v2 read them in the host country's zone, so an Italian 14:00 (UK) kickoff was
stored at 13:00 UTC and never met the same match from other providers. The repair
re-reads such kickoffs as UK wall time once; a re-import of the same file then matches
the stored facts instead of raising a provider-ID conflict. The competition's role
arrays become sets, so the per-match append no longer rewrites the row.
"""

from __future__ import annotations

import dataclasses
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from football.product.football_data_uk import parse_csv_resource
from football.product.historical_backfill import HistoricalBackfillStore

from tests.integration.test_migration_20261129022904 import _resource
from tests.integration.test_team_identity_correction import isolated_database

BEFORE = "20261129131559"
AFTER = "20261129155821"
HEADER = "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG\n"
ROWS = (
    # 12 March 2022: UK on GMT, Italy on CET; the real kickoff is 14:00 UTC.
    "I1,12/03/2022,14:00,Roma Home,Roma Away,2,1\n"
    "E0,12/03/2022,15:00,Lion Home,Lion Away,1,0\n"
    "I1,13/03/2022,,Date Home,Date Away,0,0\n"
)
PATH = "mmz4281/2122/I1.csv"


def _goose(url: str, *arguments: str) -> None:
    subprocess.run(
        ["goose", "-dir", "infrastructure/migrations", "postgres", url, *arguments],
        check=True,
        capture_output=True,
        timeout=120,
    )


def _kickoffs(c: psycopg.Connection[Any]) -> dict[str, tuple[datetime, datetime | None]]:
    rows = c.execute(
        """SELECT t.name, h.kickoff_at, f.kickoff_at
           FROM football.product_team_match_history h
           JOIN football.product_teams t ON t.team_id = h.home_team_id
           LEFT JOIN football.product_fixtures f ON f.fixture_id = h.fixture_id"""
    ).fetchall()
    return {name: (history, fixture) for name, history, fixture in rows}


def test_uk_time_repair_is_exact_once_and_reimport_matches(tmp_path: Path) -> None:
    acquired = datetime(2026, 11, 20, 3, tzinfo=UTC)
    payload = (HEADER + ROWS).encode()
    with isolated_database(BEFORE) as url:
        with psycopg.connect(url) as c:
            old = HistoricalBackfillStore(
                c,
                "football_data_uk",
                "Football-Data.co.uk",
                "football-data-uk-product-v1",
                data_root=tmp_path,
            )
            snapshot, matches = _resource(c, old, tmp_path, payload, acquired, PATH)
            for match in matches:
                if match.home_team_name == "Roma Home":
                    # What v1 stored: 14:00 read as Europe/Rome.
                    match = dataclasses.replace(
                        match, kickoff_at=datetime(2022, 3, 12, 13, tzinfo=UTC)
                    )
                assert old.import_match(match, snapshot, acquired) == "inserted"
            c.execute(
                """INSERT INTO football.product_fixtures (
                       fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                       status, home_score, away_score, updated_at, forecast_availability)
                   SELECT fixture_id, competition_id, home_team_id, away_team_id, kickoff_at,
                          'FINISHED', home_goals, away_goals, clock_timestamp(),
                          'NOT_ENOUGH_HISTORY'
                   FROM football.product_team_match_history"""
            )
            roles = c.execute(
                "SELECT source_roles->'results' FROM football.product_competitions"
                " WHERE source_roles->'results' @> '[\"football_data_uk\"]'"
            ).fetchall()
            assert any(len(r[0]) > 1 for r in roles)
            c.commit()
            before = _kickoffs(c)

        _goose(url, "up-to", AFTER)

        with psycopg.connect(url) as c:
            after = _kickoffs(c)
            fixed = datetime(2022, 3, 12, 14, tzinfo=UTC)
            assert after["Roma Home"] == (fixed, fixed)
            # UK rows and date-only rows keep their stored kickoff.
            assert after["Lion Home"] == before["Lion Home"]
            assert after["Date Home"] == before["Date Home"]
            duplicated = c.execute(
                """SELECT count(*) FROM football.product_competitions, jsonb_each(source_roles) r
                   WHERE jsonb_typeof(r.value) = 'array' AND jsonb_array_length(r.value) <> (
                       SELECT count(DISTINCT e) FROM jsonb_array_elements(r.value) e)"""
            ).fetchone()
            assert duplicated == (0,)
            effects = c.execute(
                "SELECT count(*) FROM football.product_fixture_effects"
                " WHERE fixture_id = (SELECT fixture_id FROM football.product_team_match_history"
                " WHERE kickoff_at = %s)",
                (fixed,),
            ).fetchone()
            assert effects is not None and effects[0] >= 1
            # Only the corrected fixture waits for same-event reassessment.
            roma_id = c.execute(
                "SELECT fixture_id FROM football.product_team_match_history WHERE kickoff_at = %s",
                (fixed,),
            ).fetchone()
            claimed = c.execute("SELECT football.claim_fixture_same_event(10)").fetchone()
            assert roma_id is not None and claimed == ([roma_id[0]],)
            assert c.execute("SELECT football.claim_fixture_same_event(10)").fetchone() == ([],)
            c.rollback()

            # The v3 parser reads the same bytes as UK time and finds the stored facts.
            new = HistoricalBackfillStore(
                c,
                "football_data_uk",
                "Football-Data.co.uk",
                "football-data-uk-product-v3",
                data_root=tmp_path,
            )
            reparsed = parse_csv_resource(payload, source_path=PATH, season="2021-2022")
            roma = next(m for m in reparsed if m.home_team_name == "Roma Home")
            assert roma.kickoff_at == fixed
            competition = c.execute(
                "SELECT xmin::text FROM football.product_competitions"
                " WHERE source_roles->'results' @> '[\"football_data_uk\"]' LIMIT 1"
            ).fetchone()
            assert [new.import_match(m, snapshot, acquired) for m in reparsed] == ["existing"] * 3
            c.commit()
            # The repeated role append is now a no-op the skip trigger suppresses.
            assert (
                c.execute(
                    "SELECT xmin::text FROM football.product_competitions"
                    " WHERE source_roles->'results' @> '[\"football_data_uk\"]' LIMIT 1"
                ).fetchone()
                == competition
            )
            assert _kickoffs(c)["Roma Home"] == (fixed, fixed)
