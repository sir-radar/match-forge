"""Fixture-page score refresh writes scores only; integrity actions create no identity.

The 11 December 2026 Welsh Cup duplicate: Soccerway's "WALES: FAW Welsh Cup" did not
agree by name with API-Football's VERIFIED "Welsh Cup", so admission minted a second,
PROVISIONAL competition with eight copies of fixtures the root already held. These
tests pin the database write scopes that keep score refresh, Resolve Duplicates and
Correct Fixture Dates out of identity creation, and the controlled redirect that
resolves such a copy.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import competition_redirects
from football.product.result_recovery import recover_api_football_results
from football.product.score_refresh import (
    NO_NEW_IDENTITY,
    SCORE_ONLY,
    bind_write_scope,
    matchday_window,
    refresh_result,
)
from psycopg.conninfo import make_conninfo
from psycopg.errors import InsufficientPrivilege

from tests.integration.test_operational_recovery import (
    recovery_connection as recovery_connection,
)
from tests.integration.test_result_recovery import RETRYING, ApiFootballWorld

LAGOS = "Africa/Lagos"


def _count(c: psycopg.Connection[Any], table: str) -> int:
    row = c.execute(f"SELECT count(*) FROM football.{table}").fetchone()  # noqa: S608
    c.commit()
    assert row is not None
    return int(row[0])


IDENTITY_TABLES = (
    "competitions",
    "product_competitions",
    "seasons",
    "teams",
    "product_teams",
    "matches",
    "product_fixtures",
    "competition_provider_mappings",
    "team_provider_mappings",
    "match_provider_mappings",
    "fixture_identity_resolutions",
    "competition_identity_redirects",
)


def _identity_counts(c: psycopg.Connection[Any]) -> dict[str, int]:
    return {table: _count(c, table) for table in IDENTITY_TABLES}


def test_write_scopes_refuse_identity_creation_but_allow_score_updates(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = recovery_connection
    world = ApiFootballWorld(c, tmp_path, monkeypatch, {951: (RETRYING, "NS")})
    fixture = world.fixture(951)
    existing = c.execute(
        "SELECT competition_id FROM football.product_fixtures WHERE fixture_id=%s", (fixture,)
    ).fetchone()
    assert existing is not None
    other = uuid4()
    c.execute("INSERT INTO football.teams (id) VALUES (%s)", (other,))
    c.execute(
        "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,'Other',now())",
        (other,),
    )
    # A fixture nothing references yet, so only the write scope can refuse its deletion.
    bare = uuid4()
    c.execute(
        """INSERT INTO football.matches (id,competition_id,season_id)
           SELECT %s,competition_id,season_id FROM football.matches WHERE id=%s""",
        (bare, fixture),
    )
    c.execute(
        """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
               away_team_id,kickoff_at,status,forecast_availability,updated_at,identity_status)
           SELECT %s,competition_id,home_team_id,away_team_id,kickoff_at+interval '7 days',
                  'SCHEDULED',forecast_availability,updated_at,'VERIFIED'
           FROM football.product_fixtures WHERE fixture_id=%s""",
        (bare, fixture),
    )
    c.commit()

    for scope in (SCORE_ONLY, NO_NEW_IDENTITY):
        bind_write_scope(c, scope)
        with pytest.raises(InsufficientPrivilege, match="WRITE_SCOPE_REFUSED"):
            c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (uuid4(),))
        c.rollback()
        with pytest.raises(InsufficientPrivilege, match="WRITE_SCOPE_REFUSED"):
            c.execute("INSERT INTO football.teams (id) VALUES (%s)", (uuid4(),))
        c.rollback()
        # Finding the existing row is not a write.
        c.execute(
            "INSERT INTO football.competitions (id) VALUES (%s) ON CONFLICT DO NOTHING",
            (existing[0],),
        )
        c.commit()

    bind_write_scope(c, SCORE_ONLY)
    c.execute(
        """UPDATE football.product_fixtures
           SET status='FINISHED',home_score=2,away_score=1,result_score_basis='REGULATION_90'
           WHERE fixture_id=%s""",
        (fixture,),
    )
    c.commit()
    with pytest.raises(InsufficientPrivilege, match="WRITE_SCOPE_REFUSED"):
        c.execute(
            "UPDATE football.product_fixtures SET home_team_id=%s WHERE fixture_id=%s",
            (other, fixture),
        )
    c.rollback()
    with pytest.raises(InsufficientPrivilege, match="WRITE_SCOPE_REFUSED"):
        # Queued forecast work is not identity; the fixture row is.
        c.execute("DELETE FROM football.product_forecast_refresh_work WHERE fixture_id=%s", (bare,))
        c.execute("DELETE FROM football.product_fixtures WHERE fixture_id=%s", (bare,))
    c.rollback()

    # A session that declares no scope (admin acquisition) is unaffected.
    c.execute("SELECT set_config('matchforge.write_scope', '', false)")
    c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (uuid4(),))
    c.rollback()


def test_score_only_recovery_updates_scores_and_creates_no_identity(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = recovery_connection
    evening = RETRYING - timedelta(hours=2)
    world = ApiFootballWorld(c, tmp_path, monkeypatch, {961: (evening, "NS")})
    fixture = world.fixture(961)
    world.finish(961, 3, 2)
    # The provider's date also lists a final in a competition MatchForge never mapped.
    world.rows[962] = {
        **json.loads(json.dumps(world.rows[961])),
        "fixture": {"id": 962, "date": evening.isoformat(), "status": {"short": "FT"}, "venue": {}},
        "league": {"id": 777, "name": "FAW Welsh Cup", "country": "Wales", "season": 2026},
        "teams": {
            "home": {"id": 9620, "name": "Cardiff MET"},
            "away": {"id": 9621, "name": "Trefelin"},
        },
        "goals": {"home": 2, "away": 2},
    }  # fmt: skip
    before = _identity_counts(c)
    prior_history = _count(c, "product_team_match_history")
    bind_write_scope(c, SCORE_ONLY)
    result = recover_api_football_results(
        world.sync, world.refresh, limit=8, day=None, fixture_id=None,
        window=matchday_window((evening + timedelta(hours=1)).date(), LAGOS), score_only=True,
    )  # fmt: skip

    assert result["fixtures"] == {str(fixture): "RECOVERED"}
    score = c.execute(
        "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (fixture,),
    ).fetchone()
    c.commit()
    assert score == ("FINISHED", 3, 2)
    assert _identity_counts(c) == before
    # The verified final is historical evidence, not an identity.
    assert _count(c, "product_team_match_history") == prior_history + 1

    # A repeat changes nothing and requests nothing.
    calls = len(world.calls)
    again = recover_api_football_results(
        world.sync, world.refresh, limit=8, day=None, fixture_id=None,
        window=matchday_window((evening + timedelta(hours=1)).date(), LAGOS), score_only=True,
    )  # fmt: skip
    assert again["selected_dates"] == 0 and len(world.calls) == calls
    assert _identity_counts(c) == before


def test_cli_score_refresh_reports_scope_outcome_and_stage_timings(
    recovery_connection: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    from football.product import cli

    for name in ("FOTMOB", "PITCHAPI", "SOCCERWAY", "SOCCERVITAL"):
        monkeypatch.setenv(f"MATCHFORGE_{name}_ENABLED", "false")
    monkeypatch.delenv("API_FOOTBALL_API_KEY", raising=False)
    url = make_conninfo(os.environ["TEST_DATABASE_URL"], dbname=recovery_connection.info.dbname)
    before = _identity_counts(recovery_connection)
    argv = ["--database-url", url, "recover-results", "--matchday", "2026-12-11"]
    assert cli.main([*argv, "--timezone", LAGOS]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["scope"] == "SCORE_REFRESH"
    # The removed administrative stages leave no trace in the summary.
    for removed in ("identity_reconciliation", "duplicates_consolidated", "relocated"):
        assert removed not in summary
    assert summary["result"]["outcome"] == "COMPLETE"
    assert summary["result"]["providers_total"] == 0
    assert {"fixture_selection", "retained_evidence", "providers", "total"} <= set(
        summary["timings"]
    )
    assert _identity_counts(recovery_connection) == before


def test_refresh_result_separates_partial_and_complete_failures() -> None:
    counts = {"VERIFIED": 5, "UNRESOLVED": 1, "UPCOMING": 2, "TEMPORARILY_UNAVAILABLE": 1}
    ok = {"status": "COMPLETED", "failure_reasons": {"WRITE_SCOPE_REFUSED: x": 2}}
    partial = refresh_result(counts, 3, {"fotmob": ok, "soccerway": None}, {"soccerway": "x"})
    assert partial == {
        "outcome": "PARTIAL",
        "refreshed": 3,
        "no_new_score": 2,
        "unresolved": 1,
        "unresolved_associations": 2,
        "skipped": 2,
        "temporarily_unavailable": 1,
        "providers_total": 2,
        "providers_failed": 1,
    }
    failed = refresh_result({}, 0, {"fotmob": None}, {"fotmob": "x"})
    assert failed["outcome"] == "FAILED"
    assert refresh_result({"VERIFIED": 1}, 0, {"fotmob": ok}, {})["outcome"] == "COMPLETE"


# --------------------------------------------------------------------- Welsh Cup copy

KICKOFF = datetime(2026, 12, 11, 19, 45, tzinfo=UTC)


def _competition(c: psycopg.Connection[Any], name: str, status: str, season: str) -> UUID:
    competition = uuid4()
    c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (competition,))
    c.execute(
        """INSERT INTO football.product_competitions (competition_id,name,country,continent,
               competition_type,season_label,availability_status,source_roles,updated_at,
               metadata_status,geographic_scope)
           VALUES (%s,%s,'Wales','Europe','CUP',%s,'NOT_ENOUGH_HISTORY','{}'::jsonb,%s,%s,
                   'Wales')""",
        (competition, name, season, KICKOFF, status),
    )
    return competition


def _team(c: psycopg.Connection[Any], name: str) -> UUID:
    team = uuid4()
    c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
    c.execute(
        "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,%s,%s)",
        (team, name, KICKOFF),
    )
    return team


def _played(
    c: psycopg.Connection[Any], competition: UUID, home: UUID, away: UUID, kickoff: datetime
) -> UUID:
    season, fixture = uuid4(), uuid4()
    c.execute(
        "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)", (season, competition)
    )
    c.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (fixture, competition, season),
    )
    c.execute(
        """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
               away_team_id,kickoff_at,status,home_score,away_score,result_score_basis,
               forecast_availability,updated_at,identity_status)
           VALUES (%s,%s,%s,%s,%s,'FINISHED',2,2,'REGULATION_90','NOT_ENOUGH_HISTORY',%s,
                   'VERIFIED')""",
        (fixture, competition, home, away, kickoff, kickoff + timedelta(hours=3)),
    )
    return fixture


def test_the_welsh_cup_copy_redirects_to_its_root_and_similar_names_stay_apart(
    recovery_connection: psycopg.Connection[Any],
) -> None:
    c = recovery_connection
    root = _competition(c, "Welsh Cup", "VERIFIED", "2026")
    league = _competition(c, "Welsh Premier League", "VERIFIED", "2026")
    copy = _competition(c, "FAW Welsh Cup", "PROVISIONAL", "2026/2027")
    trophy = _competition(c, "FAW Trophy", "PROVISIONAL", "2026/2027")
    met, trefelin, barry = (_team(c, n) for n in ("Cardiff MET", "Trefelin", "Barry Town"))
    # The root and its Soccerway copy each hold the same 11 December tie; the league
    # holds an unrelated match between two of the clubs.
    original = _played(c, root, met, trefelin, KICKOFF)
    copied = _played(c, copy, _team(c, "Cardiff MET"), _team(c, "Trefelin"), KICKOFF)
    _played(c, league, met, barry, KICKOFF - timedelta(days=4))
    _played(c, trophy, _team(c, "Trefelin"), _team(c, "Barry Town"), KICKOFF)
    c.commit()

    planned = [
        r for r in competition_redirects.provisional_canonical_candidates(c)
        if r.competition in {copy, trophy}
    ]  # fmt: skip
    assert [(r.competition, r.root, r.rule) for r in planned] == [
        (copy, root, competition_redirects.PROVISIONAL_CANONICAL_RULE)
    ]
    assert competition_redirects.record(c, planned) == 1
    c.commit()
    resolved = c.execute(
        """SELECT football.product_competition_root(%s), football.product_competition_root(%s),
                  football.product_competition_root(%s)""",
        (copy, trophy, league),
    ).fetchone()
    assert resolved == (root, trophy, league)
    # The redirect rewrites no history: both fixtures keep their own competition.
    kept = c.execute(
        """SELECT fixture_id, competition_id FROM football.product_fixtures
           WHERE fixture_id = ANY(%s) ORDER BY fixture_id""",
        ([original, copied],),
    ).fetchall()
    assert dict(kept) == {original: root, copied: copy}
