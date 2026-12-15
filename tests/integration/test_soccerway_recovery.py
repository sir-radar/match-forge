"""Soccerway recovery end to end: retained bytes, schedule corroboration, settlement path."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from email.message import Message
from pathlib import Path
from typing import Any, cast
from urllib.error import HTTPError
from uuid import UUID

import psycopg
import pytest
from football.product.cli import _soccerway_sync
from football.product.domain import stable_id
from football.product.historical_backfill import HistoricalBackfillStore, HistoricalMatch
from football.product.history_requests import HistoryDeferred
from football.product.identity_admission import admit_provider_mappings
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.season_identity import (
    SEASON_CALENDAR_SUPERSESSION_VERSION,
    competition_season_label,
)
from football.product.soccerway_recovery import recover_soccerway_results
from football.providers.base import ProviderFetchError
from football.providers.pitchapi import PitchApiFixture, PitchApiResponse
from football.providers.soccerway import SoccerwayClient, SoccerwayResponse
from football.providers.sources.contracts import ProviderPayload
from football.providers.sources.soccerway import DetailFeed, SoccerwayMatchDetail, SoccerwaySource
from psycopg.conninfo import make_conninfo

from tests.integration.historical_source_fixture import test_snapshot as _test_snapshot
from tests.integration.provider_control import fixture_attributions, last_effect
from tests.integration.test_team_identity_correction import head_database

TEAMS = ("Alpha Town", "Bravo City", "Charlie United", "Delta Rovers", "Echo Athletic")
# Soccerway's own spelling: one club is named differently and must be proven by
# its schedule, never by its name.
SOCCERWAY_NAMES = {"Alpha Town": "Alpha", **{name: name for name in TEAMS[1:]}}
ROUTE = "testland/test-league"


@pytest.fixture(autouse=True)
def isolate_score_backfill(monkeypatch: pytest.MonkeyPatch) -> None:
    # The result-list fixtures deliberately have no match-detail transport.
    monkeypatch.setattr(
        "football.product.soccerway_recovery._read_rich_details",
        lambda *_args, **_kwargs: None,
    )


@pytest.fixture
def connection() -> Iterator[psycopg.Connection[Any]]:
    with head_database("football_soccerway_") as url, psycopg.connect(url) as connection:
        yield connection


def _schedule(now: datetime) -> list[tuple[str, str, datetime, int, int]]:
    """A double round robin of five teams, two matches a week, newest three days ago."""
    pairs = [(h, a) for h in TEAMS for a in TEAMS if h != a]
    start = (now - timedelta(days=3 + 4 * (len(pairs) - 1))).replace(
        hour=15, minute=0, second=0, microsecond=0
    )
    return [
        (home, away, start + timedelta(days=4 * index), index % 3, (index + 1) % 2)
        for index, (home, away) in enumerate(pairs)
    ]


def _seed(connection: psycopg.Connection[Any], root: Path, now: datetime) -> list[UUID]:
    schedule = _schedule(now)
    store = HistoricalBackfillStore(connection, "openfootball", "OpenFootball", "soccerway-test-v1")
    payload = json.dumps(
        {
            "matches": [
                {"date": k.date().isoformat(), "team1": h, "team2": a, "score": {"ft": [x, y]}}
                for h, a, k, x, y in schedule
            ]
        }
    ).encode()
    snapshot = _test_snapshot(
        store,
        root,
        source_identity="test/soccerway",
        source_revision="e" * 40,
        acquired_at=now - timedelta(days=200),
        manifest_path="2026/test.soccerway.json",
        payload=payload,
    )
    fixtures = []
    for index, (home, away, kickoff, home_goals, away_goals) in enumerate(schedule):
        match = HistoricalMatch(
            provider_match_id=f"2026/test.soccerway#{index}",
            provider_competition_id="test.soccerway",
            competition_name="Test League",
            country="Testland",
            division=1,
            season="2026",
            home_team_id=home,
            home_team_name=home,
            away_team_id=away,
            away_team_name=away,
            kickoff_at=kickoff,
            kickoff_precision="EXACT",
            home_goals=home_goals,
            away_goals=away_goals,
            source_path="2026/test.soccerway.json",
        )
        assert store.import_match(match, snapshot, now - timedelta(days=200)) == "inserted"
    admit_provider_mappings(connection, root, "openfootball")
    for index in range(len(schedule)):
        fixture = connection.execute(
            """SELECT m.match_id FROM football.match_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id AND p.code='openfootball'
               WHERE m.provider_match_id=%s""",
            (f"2026/test.soccerway#{index}",),
        ).fetchone()[0]
        connection.execute(
            """INSERT INTO football.product_fixtures (
                   fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,status,
                   home_score,away_score,forecast_availability,updated_at,result_score_basis)
               SELECT fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,
                      'FINISHED',home_goals,away_goals,'NOT_ENOUGH_HISTORY',%s,'UNKNOWN'
               FROM football.product_team_match_history WHERE fixture_id=%s
               ON CONFLICT (fixture_id) DO NOTHING""",
            (now - timedelta(days=199), fixture),
        )
        fixtures.append(fixture)
    # The newest fixture never received a final.
    connection.execute(
        """DELETE FROM football.product_team_match_history WHERE fixture_id=%s""",
        (fixtures[-1],),
    )
    connection.execute(
        """UPDATE football.product_fixtures
           SET status='SCHEDULED',home_score=NULL,away_score=NULL WHERE fixture_id=%s""",
        (fixtures[-1],),
    )
    # Another was played two days after the kickoff MatchForge still holds.
    connection.execute(
        "DELETE FROM football.product_team_match_history WHERE fixture_id=%s", (fixtures[2],)
    )
    connection.execute(
        """UPDATE football.product_fixtures
           SET status='POSTPONED',home_score=NULL,away_score=NULL,
               kickoff_at=kickoff_at-interval '2 days' WHERE fixture_id=%s""",
        (fixtures[2],),
    )
    connection.commit()
    return fixtures


def _feed(rows: list[tuple[str, str, str, datetime, Any, Any]], *, other: bool = False) -> str:
    """Finals by default; a row whose scores are None is a scheduled match."""
    header = "SA÷1¬~ZA÷TESTLAND: Test League¬ZEE÷TstLg001¬ZB÷999¬ZY÷Testland"
    header += f"¬ZL÷/{ROUTE}/¬~"
    body = "".join(
        f"AA÷{match}¬AD÷{int(kickoff.timestamp())}¬AB÷1¬CR÷1¬AC÷1¬AE÷{SOCCERWAY_NAMES[h]}"
        f"¬AF÷{SOCCERWAY_NAMES[a]}¬PX÷t{TEAMS.index(h)}¬PY÷t{TEAMS.index(a)}¬~"
        if x is None
        else f"AA÷{match}¬AD÷{int(kickoff.timestamp())}¬AB÷3¬CR÷3¬AC÷3¬AE÷{SOCCERWAY_NAMES[h]}"
        f"¬AF÷{SOCCERWAY_NAMES[a]}¬PX÷t{TEAMS.index(h)}¬PY÷t{TEAMS.index(a)}¬AG÷{x}¬AH÷{y}"
        f"¬AT÷{x}¬AU÷{y}¬~"
        for match, h, a, kickoff, x, y in rows
    )
    if other:
        # A competition MatchForge does not hold: it must never become a review case.
        body += "ZA÷ELSEWHERE: Other Cup¬ZEE÷OthCup01¬ZB÷998¬ZL÷/elsewhere/other-cup/¬~"
        # Dated with the feed's newest match: a fixed date ages out of the recovery window.
        kickoff = int(max(row[3] for row in rows).timestamp())
        body += f"AA÷Other001¬AD÷{kickoff}¬AB÷3¬AC÷3¬AE÷Unknown One¬AF÷Unknown Two"
        body += "¬PX÷u1¬PY÷u2¬AG÷1¬AH÷1¬AT÷1¬AU÷1¬~"
    return header + body


class FakeClient:
    def __init__(self, now: datetime, rows: list[tuple[str, str, str, datetime, Any, Any]]):
        self.today = now.date()
        self.rows = rows
        self.listing_requests: list[date] = []
        self.competition_requests: list[str] = []

    def requestable(self, day: date) -> bool:
        return abs((self.today - day).days) <= 7

    def matches_by_date(self, day: date) -> SoccerwayResponse:
        self.listing_requests.append(day)
        listed = [row for row in self.rows if row[3].date() == day]
        return _response(f"listing/{day}", _feed(listed, other=True))

    def competition_results(self, route: str) -> list[SoccerwayResponse]:
        self.competition_requests.append(route)
        assert route == ROUTE
        return [_response(route, _feed(self.rows))]

    def archive_routes(self, route: str) -> dict[str, str]:
        return {}


def _response(url: str, text: str) -> SoccerwayResponse:
    raw = text.encode()
    return SoccerwayResponse(
        url, datetime.now(UTC), hashlib.sha256(raw).hexdigest(), raw, "text/plain", (text,)
    )


def test_schedule_corroborated_soccerway_final_settles_missing_fixture_once(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    now = datetime.now(UTC)
    fixtures = _seed(connection, tmp_path, now)
    schedule = _schedule(now)
    rows = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(schedule)
    ]
    # Soccerway supplies the missing final, and disagrees on one settled score.
    rows[-1] = (*rows[-1][:4], 4, 2)
    disputed = rows[5]
    rows[5] = (*disputed[:4], disputed[4] + 5, disputed[5])
    client = FakeClient(now, rows)
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )

    seeded = last_effect(connection)
    first = recover_soccerway_results(sync, client, limit=8)

    assert client.competition_requests == [ROUTE]
    assert first["corroboration"]["TstLg001"]["reason"] == "ALIGNED"
    assert first["corroboration"]["TstLg001"]["accepted_teams"] == len(TEAMS)
    assert connection.execute(
        """SELECT status,home_score,away_score,result_score_basis
           FROM football.product_fixtures WHERE fixture_id=%s""",
        (fixtures[-1],),
    ).fetchone() == ("FINISHED", 4, 2, "REGULATION_90")
    assert connection.execute(
        "SELECT count(*) FROM football.product_team_match_history WHERE fixture_id=%s",
        (fixtures[-1],),
    ).fetchone() == (1,)
    # The postponed fixture moves to the date Soccerway shows it played, and settles.
    assert connection.execute(
        """SELECT status,home_score,away_score,kickoff_at
           FROM football.product_fixtures WHERE fixture_id=%s""",
        (fixtures[2],),
    ).fetchone() == ("FINISHED", schedule[2][3], schedule[2][4], schedule[2][2])
    assert first["corroboration"]["TstLg001"]["rescheduled"] == 1
    assert "UNATTRIBUTED" not in fixture_attributions(connection, fixtures[2], seeded)
    assert connection.execute(
        """SELECT count(*) FROM football.product_provider_mapping_decisions
           WHERE candidate_fixture_id=%s AND reason='trusted native fixture schedule revised'""",
        (fixtures[2],),
    ).fetchone() == (1,)
    # The settled score Soccerway contradicts is kept and recorded as a conflict.
    assert connection.execute(
        "SELECT home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (fixtures[5],),
    ).fetchone() == (disputed[4], disputed[5])
    assert connection.execute(
        """SELECT count(*) FROM football.product_source_result_conflicts
           WHERE canonical_match_id=%s AND incoming_provider_code='soccerway'""",
        (fixtures[5],),
    ).fetchone() == (1,)
    # Every Soccerway team is admitted through its verified retained bytes.
    assert connection.execute(
        """SELECT count(*) FILTER (WHERE football.product_mapping_trusted(
                      'team',m.id,m.team_id)),count(*)
           FROM football.team_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
           WHERE m.valid_to IS NULL AND m.mapping_method='explicit_crosswalk'"""
    ).fetchone() == (len(TEAMS), len(TEAMS))
    # Matches MatchForge does not hold are retained, never review cases.
    assert connection.execute(
        """SELECT count(*) FROM football.product_provider_mapping_decisions
           WHERE provider_code='soccerway' AND disposition<>'AUTO_ACCEPTED'"""
    ).fetchone() == (0,)
    # The feed dates it with each listing's newest match, so every listing day is a
    # kickoff revision, retained once each (#752).
    retained = connection.execute(
        """SELECT count(*),count(DISTINCT kickoff_at)
           FROM football.product_provider_fixture_observations
           WHERE provider_code='soccerway' AND provider_match_id='Other001'"""
    ).fetchone()
    assert retained is not None and retained[0] >= 1 and retained[0] == retained[1]

    state = connection.execute(
        """SELECT (SELECT count(*) FROM football.match_provider_mappings),
                  (SELECT count(*) FROM football.product_identity_admissions),
                  (SELECT count(*) FROM football.product_provider_mapping_decisions),
                  (SELECT count(*) FROM football.product_team_match_history)"""
    ).fetchone()
    connection.commit()
    connection.execute(
        """UPDATE football.product_provider_refresh_state SET next_attempt_at=clock_timestamp()
           WHERE provider_code='soccerway'"""
    )
    connection.commit()
    recover_soccerway_results(sync, client, limit=8)
    # A repeated acquisition of identical evidence converges: nothing new is written.
    assert (
        connection.execute(
            """SELECT (SELECT count(*) FROM football.match_provider_mappings),
                      (SELECT count(*) FROM football.product_identity_admissions),
                      (SELECT count(*) FROM football.product_provider_mapping_decisions),
                      (SELECT count(*) FROM football.product_team_match_history)"""
        ).fetchone()
        == state
    )


def test_archive_selection_uses_retained_alias_at_inclusive_kickoff_boundary(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from football.product.schedule_corroboration import PAIR_WINDOW
    from football.product.soccerway_recovery import _targets, register_soccerway_routes
    from football.providers.soccerway import normalize_soccerway_matches

    now = datetime.now(UTC)
    target = _seed(connection, tmp_path, now)[-1]
    home, away, kickoff, x, y = _schedule(now)[-1]
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    connection.execute(
        """INSERT INTO football.product_team_aliases (
               provider_code,provider_team_id,normalized_name,team_id)
           SELECT 'test','away-alias','alias athletic',away_team_id
           FROM football.product_fixtures WHERE fixture_id=%s""",
        (target,),
    )
    for native, route, offset in (
        ("TstLg001", ROUTE, PAIR_WINDOW),
        ("TstLg002", "testland/another-cup", PAIR_WINDOW + timedelta(seconds=1)),
    ):
        feed = _feed([("Sw000012", home, away, kickoff + offset, x, y)])
        feed = feed.replace("TstLg001", native).replace(ROUTE, route)
        feed = feed.replace(f"AE÷{SOCCERWAY_NAMES[home]}", "AE÷Different Team")
        feed = feed.replace(f"AF÷{SOCCERWAY_NAMES[away]}", "AF÷Álias Athlétic FC")
        response = _response(route, feed)
        register_soccerway_routes(sync, response)
        snapshot = sync._record_response(route, response)
        sync._store_observation(normalize_soccerway_matches(response)[0], snapshot, None)
    connection.commit()

    assert [item.route for item in _targets(sync, None)] == [ROUTE]
    connection.execute(
        """INSERT INTO football.product_provider_refresh_state (
               provider_code,resource_name,last_attempt_at,next_attempt_at)
           VALUES ('soccerway',%s,clock_timestamp(),clock_timestamp()+interval '1 hour')""",
        (f"competition-results:{ROUTE}",),
    )
    connection.commit()
    assert _targets(sync, None) == []
    assert [item.route for item in _targets(sync, target)] == [ROUTE]
    assert [item.route for item in _targets(sync, None, include_fresh=True)] == [ROUTE]
    bounds = (kickoff - timedelta(minutes=1), kickoff + timedelta(minutes=1))
    assert [item.route for item in _targets(sync, None, include_fresh=True, bounds=bounds)] == [
        ROUTE
    ]


def test_soccerway_retained_final_commits_and_holds_history_identity_collision(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:

    now = datetime.now(UTC)
    fixtures = _seed(connection, tmp_path, now)
    collision, target = fixtures[0], fixtures[-1]
    connection.execute(
        """UPDATE football.product_team_match_history h
           SET kickoff_at=f.kickoff_at,home_team_id=f.home_team_id,away_team_id=f.away_team_id
           FROM football.product_fixtures f WHERE f.fixture_id=%s AND h.fixture_id=%s""",
        (target, collision),
    )
    connection.commit()
    rows = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(_schedule(now))
        if index > 0
    ]
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )

    recover_soccerway_results(sync, FakeClient(now, rows), limit=8)

    # LC-03: the exact mapping commits the final; only its history admission is held,
    # once, for identity review of the same-team, same-kickoff twin.
    assert connection.execute(
        """SELECT status,home_score,away_score,
                  (SELECT count(*) FROM football.product_team_match_history h
                    WHERE h.fixture_id=f.fixture_id)
           FROM football.product_fixtures f WHERE fixture_id=%s""",
        (target,),
    ).fetchone() == ("FINISHED", rows[-1][4], rows[-1][5], 0)
    held = connection.execute(
        """SELECT provider_match_id,existing_fixture_ids,incoming_facts->>'stage'
           FROM football.fixture_identity_ingestion_conflicts WHERE provider_code='soccerway'"""
    ).fetchall()
    assert held == [(rows[-1][0], [collision], "HISTORY_QUALIFICATION")]
    assert connection.execute(
        """SELECT disposition FROM football.product_provider_mapping_decisions
           WHERE provider_code='soccerway' AND provider_match_id=%s
             AND reason='historical admission held'""",
        (rows[-1][0],),
    ).fetchall() == [("REVIEW_REQUIRED",)]
    # A second pass retries the admission without recording it again.
    recover_soccerway_results(sync, FakeClient(now, rows), limit=8)
    assert connection.execute(
        "SELECT count(*) FROM football.fixture_identity_ingestion_conflicts"
    ).fetchone() == (1,)


@pytest.mark.parametrize("evidence", ["verified", "disputed_team", "wrong_score", "same_feed"])
def test_disputed_schedule_only_attaches_independently_verified_finals(
    connection: psycopg.Connection[Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    evidence: str,
) -> None:
    from football.product import schedule_corroboration
    from football.product.operational_support import SyncCounts
    from football.providers.soccerway import normalize_soccerway_matches

    now = datetime.now(UTC)
    target = _seed(connection, tmp_path, now)[0]
    schedule = _schedule(now)
    rows = [(f"Sw{index:05d}", *row) for index, row in enumerate(schedule)]
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    recover_soccerway_results(sync, FakeClient(now, rows[1:]), limit=8)
    competition = connection.execute(
        "SELECT competition_id FROM football.product_fixtures WHERE fixture_id=%s", (target,)
    ).fetchone()[0]
    final = rows[0] if evidence != "wrong_score" else (*rows[0][:4], 7, 3)
    response = _response("disputed-schedule", _feed([final]))
    row = normalize_soccerway_matches(response)[0]
    snapshot = sync._record_response("disputed-schedule", response)
    sync._store_observation(row, snapshot, None)
    # The fixture needs an already eligible final. Seed that prior decision
    # through the same append-only history table the production reader uses.
    connection.execute(
        """INSERT INTO football.product_match_history_decisions (
               fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,
               home_goals,away_goals,home_xg,away_xg,source_provider_code,
               source_snapshot_id,source_kickoff_precision,eligible,reason,source_known_at)
           SELECT h.fixture_id,h.competition_id,h.home_team_id,h.away_team_id,h.kickoff_at,
                  h.home_goals,h.away_goals,h.home_xg,h.away_xg,
                  CASE WHEN %(same)s THEN 'soccerway' ELSE h.source_provider_code END,
                  CASE WHEN %(same)s THEN %(snapshot)s ELSE h.source_snapshot_id END,
                  h.source_kickoff_precision,true,'independently verified test final',s.acquired_at
           FROM football.product_team_match_history h
           JOIN football.source_snapshots s ON s.id=h.source_snapshot_id
           WHERE h.fixture_id=%(fixture)s""",
        {"same": evidence == "same_feed", "snapshot": snapshot, "fixture": target},
    )
    history = """SELECT fixture_id,home_goals,away_goals,source_provider_code,source_snapshot_id
                 FROM football.product_eligible_fixture_history_at(
                    statement_timestamp(),ARRAY[%s]::uuid[])"""
    original = connection.execute(history, (target,)).fetchone()
    assert original is not None
    connection.commit()
    monkeypatch.setattr(
        schedule_corroboration,
        "align",
        lambda *_args, **_kwargs: schedule_corroboration.Alignment(
            None,
            reason="CONFLICTING_SCHEDULE_EVIDENCE",
            evidence={
                "canonical_competition_id": str(competition),
                "conflicting_teams": [
                    row.provider_home_team_id if evidence == "disputed_team" else "other"
                ],
                "canonical_duplicate_teams": [],
            },
        ),
    )

    aligned = schedule_corroboration.corroborate_competition(sync, "TstLg001", SyncCounts())
    assert aligned["reason"] == "CONFLICTING_SCHEDULE_EVIDENCE"
    assert aligned["applied"] == int(evidence == "verified")
    assert connection.execute(
        """SELECT m.match_id FROM football.match_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
           WHERE m.provider_match_id=%s AND m.valid_to IS NULL""",
        (row.provider_match_id,),
    ).fetchall() == ([(target,)] if evidence == "verified" else [])
    if evidence == "verified":
        assert connection.execute(history, (target,)).fetchone() == original
        connection.commit()
        assert (
            schedule_corroboration.corroborate_competition(sync, "TstLg001", SyncCounts())[
                "applied"
            ]
            == 0
        )


@pytest.mark.parametrize(
    "season_case",
    [
        None,
        "legacy",
        "normalized",
        "overlapping",
        "supersede",
        "conflicting_prior",
        "new_team_evidence",
        "legacy_checkpoint",
        "scoped_checkpoint",
    ],
)
def test_trusted_crosswalk_repairs_retained_final_with_no_fresh_acquisition(
    connection: psycopg.Connection[Any], tmp_path: Path, season_case: str | None
) -> None:
    from football.product.operational_support import SyncCounts
    from football.product.soccerway_recovery import (
        _corroborate,
        _Run,
        repair_soccerway_mappings,
    )
    from football.providers.soccerway import normalize_soccerway_matches

    now = datetime.now(UTC)
    fixtures = _seed(connection, tmp_path, now)
    schedule = _schedule(now)
    source_rows = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(schedule)
    ]
    target = fixtures[-1]
    archive = (
        _insert_cross_year_history(connection, target, source_rows[-1][4:], season_case)
        if season_case not in {None, "new_team_evidence", "legacy_checkpoint", "scoped_checkpoint"}
        else None
    )
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    recover_soccerway_results(sync, FakeClient(now, source_rows[:-1]), limit=8)
    connection.execute(
        "DELETE FROM football.product_provider_fixture_observations WHERE provider_code='soccerway'"
    )
    response = _response("retained-final", _feed([source_rows[-1]]))
    if season_case == "new_team_evidence":
        # The bytes and canonical fixture predate the alignment checkpoint.
        # The trusted team decisions that arrived afterward make it due again.
        response = replace(response, fetched_at=now)
        connection.execute(
            """UPDATE football.product_provider_competition_alignments SET checked_at=%s
               WHERE provider_code='soccerway' AND provider_competition_id='TstLg001'""",
            (now,),
        )
    snapshot = sync._record_response("retained-final", response)
    row = normalize_soccerway_matches(response)[0]
    sync._store_observation(row, snapshot, None)
    connection.commit()

    if season_case == "legacy_checkpoint":
        # Old alignment evidence did not certify that the full retained backlog was replayed.
        connection.execute(
            """UPDATE football.product_provider_competition_alignments
               SET evidence='{"trusted_crosswalk_fixtures":5}',checked_at=clock_timestamp()
               WHERE provider_code='soccerway' AND provider_competition_id='TstLg001'"""
        )
        connection.commit()
    if season_case == "scoped_checkpoint":
        before = connection.execute(
            """SELECT checked_at FROM football.product_provider_competition_alignments
               WHERE provider_code='soccerway' AND provider_competition_id='TstLg001'"""
        ).fetchone()
        connection.commit()
        start = now - timedelta(days=400)
        run = _Run(sync, FakeClient(now, []), SyncCounts(), {}, {"TstLg001"}, {}, {})
        run.bounds = (start, start + timedelta(days=1))
        result = _corroborate(run, {})
        assert result["TstLg001"]["applied"] == 0
        assert (
            connection.execute(
                """SELECT checked_at FROM football.product_provider_competition_alignments
               WHERE provider_code='soccerway' AND provider_competition_id='TstLg001'"""
            ).fetchone()
            == before
        )
        connection.commit()

    assert connection.execute(
        """SELECT status,home_score,away_score FROM football.product_fixtures
           WHERE fixture_id=%s""",
        (fixtures[-1],),
    ).fetchone() == ("SCHEDULED", None, None)
    before_repair = connection.execute("SELECT clock_timestamp()").fetchone()[0]
    before_eligibility = connection.execute(
        """SELECT fixture_id FROM football.product_eligible_fixture_history_at(
               %s,%s::uuid[])""",
        (before_repair, [fixture for fixture in (archive, target) if fixture is not None]),
    ).fetchall()
    assert all(fixture != target for (fixture,) in before_eligibility)
    prior = _identity_evidence(connection, archive, active=True)
    connection.commit()
    if season_case == "supersede":
        assert prior is not None
        with connection.transaction(force_rollback=True):
            competition, home, away = connection.execute(
                """SELECT competition_id,home_team_id,away_team_id
                   FROM football.product_fixtures WHERE fixture_id=%s""",
                (target,),
            ).fetchone()
            sync._persist_deterministic_mapping(
                row,
                snapshot,
                (target, competition, home, away),
                mapping_method="explicit_crosswalk",
            )
            assert sync._update_canonical_fixture(row, target, snapshot) == 1
            assert sync._insert_qualified_history(row, target, snapshot) == 1
            assert _identity_evidence(connection, archive, active=True) != prior
        assert _identity_evidence(connection, archive, active=True) == prior
        assert connection.execute(
            """SELECT status FROM football.product_fixtures WHERE fixture_id=%s""",
            (target,),
        ).fetchone() == ("SCHEDULED",)
        assert connection.execute(
            """SELECT count(*) FROM football.match_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
               WHERE m.match_id=%s AND m.valid_to IS NULL""",
            (target,),
        ).fetchone() == (0,)
        connection.commit()
    counts = SyncCounts()
    result = repair_soccerway_mappings(sync, counts)
    assert counts.attempted_requests == 0
    if season_case in {"overlapping", "conflicting_prior"}:
        assert result["applied"] == 0
        assert connection.execute(
            "SELECT reason FROM football.product_soccerway_fixture_discovery WHERE fixture_id=%s",
            (target,),
        ).fetchone() == ("CANONICAL_HISTORY_COLLISION",)
        assert connection.execute(
            "SELECT status,home_score,away_score FROM football.product_fixtures "
            "WHERE fixture_id=%s",
            (target,),
        ).fetchone() == ("SCHEDULED", None, None)
        assert _identity_evidence(connection, archive, active=True) == prior
        return
    assert result["applied"] == 1
    assert connection.execute(
        """SELECT f.status,f.home_score,f.away_score,m.provider_match_id
           FROM football.product_fixtures f
           JOIN football.match_provider_mappings m ON m.match_id=f.fixture_id
           JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
           WHERE f.fixture_id=%s AND m.valid_to IS NULL""",
        (fixtures[-1],),
    ).fetchall() == [("FINISHED", row.home_score, row.away_score, row.provider_match_id)]
    assert connection.execute(
        "SELECT count(*) FROM football.product_team_match_history WHERE fixture_id=%s",
        (target,),
    ).fetchone() == (1,)
    if archive is not None:
        assert connection.execute(
            """SELECT representative_fixture_id, resolution_status
               FROM football.fixture_identity_resolutions WHERE member_fixture_id=%s AND active""",
            (archive,),
        ).fetchone() == (target, "DUPLICATE_RESOLVED")
        assert connection.execute(
            """SELECT source_provider_code,home_goals,away_goals
               FROM football.product_team_match_history WHERE fixture_id=%s""",
            (archive,),
        ).fetchone() == ("openfootball", row.home_score, row.away_score)
        assert (
            connection.execute(
                """SELECT fixture_id FROM football.product_eligible_fixture_history_at(
                   %s,%s::uuid[])""",
                (before_repair, [archive, target]),
            ).fetchall()
            == before_eligibility
        )
        assert connection.execute(
            """SELECT fixture_id FROM football.product_eligible_fixture_history_at(
                   clock_timestamp(),%s::uuid[])""",
            ([archive, target],),
        ).fetchall() == [(target,)]
    if season_case == "supersede":
        assert prior is not None
        assert _identity_evidence(connection, archive, active=False) == prior
        decision = _identity_evidence(connection, archive, active=True)
        assert decision is not None
        assert (
            decision["evidence_json"]["superseded_decision"]["evidence_sha256"]
            == (prior["evidence_sha256"])
        )
    connection.commit()
    assert repair_soccerway_mappings(sync, SyncCounts())["applied"] == 0


def _insert_cross_year_history(
    connection: psycopg.Connection[Any], target: UUID, score: tuple[int, int], season_case: str
) -> UUID:
    """Model an archive match with its own occurrence ID and no serving row."""
    competition, kickoff, home, away = connection.execute(
        "SELECT competition_id,kickoff_at,home_team_id,away_team_id "
        "FROM football.product_fixtures WHERE fixture_id=%s",
        (target,),
    ).fetchone()
    start = kickoff.year if kickoff.month >= 7 else kickoff.year - 1
    season = stable_id("season", competition, start)
    range_label = f"{start}-{start + 1}"
    connection.execute(
        "UPDATE football.product_competitions SET metadata_status='VERIFIED' "
        "WHERE competition_id=%s",
        (competition,),
    )
    connection.execute(
        """INSERT INTO football.seasons (id,competition_id,start_date,end_date)
           VALUES (%s,%s,%s,%s) ON CONFLICT (id) DO UPDATE
           SET start_date=EXCLUDED.start_date,end_date=EXCLUDED.end_date""",
        (season, competition, date(start, 7, 1), date(start + 1, 6, 30)),
    )
    connection.execute("UPDATE football.matches SET season_id=%s WHERE id=%s", (season, target))
    if season_case == "overlapping":
        connection.execute(
            """INSERT INTO football.seasons (id,competition_id,start_date,end_date)
               VALUES (%s,%s,%s,%s)""",
            (
                stable_id("season", competition, f"{kickoff.year} - Apertura"),
                competition,
                date(kickoff.year, 1, 1),
                date(kickoff.year, 12, 31),
            ),
        )
    resolved = competition_season_label(connection, competition, kickoff, range_label)
    assert resolved == (range_label if season_case == "overlapping" else str(start))
    for label in (str(start + 1), f"{range_label} - Clausura", f"{start - 1}-{start}"):
        assert competition_season_label(connection, competition, kickoff, label) == label
    archive_season = stable_id(
        "season", competition, resolved if season_case == "normalized" else range_label
    )
    connection.execute(
        "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
        (archive_season, competition),
    )
    archive = stable_id(
        "bulk-history-match",
        competition,
        range_label,
        kickoff.astimezone(UTC).isoformat(),
        home,
        away,
    )
    connection.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (archive, competition, archive_season),
    )
    connection.execute(
        """INSERT INTO football.product_team_match_history
               (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,
                home_goals,away_goals,source_provider_code,source_snapshot_id,source_kickoff_precision)
           SELECT %s,f.competition_id,f.home_team_id,f.away_team_id,f.kickoff_at,
                  %s,%s,'openfootball',s.id,'EXACT'
           FROM football.product_fixtures f CROSS JOIN football.source_snapshots s
           JOIN football.providers p ON p.id=s.provider_id AND p.code='openfootball'
           WHERE f.fixture_id=%s""",
        (archive, *score, target),
    )
    if season_case in {"supersede", "conflicting_prior"}:
        facts = json.dumps({"member_fixture_ids": [str(archive)]})
        state = "UNIQUE" if season_case == "supersede" else "AMBIGUOUS_QUARANTINED"
        connection.execute(
            """INSERT INTO football.fixture_identity_resolutions (
                   canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                   resolution_status,selected_competition_id,resolution_reason,evidence_json,
                   evidence_sha256,resolution_version,created_at)
               VALUES (%s,%s,%s,%s,%s,'ONE_CANONICAL_FIXTURE_ROW',%s::jsonb,
                       %s,'RealFixtureIdentityV1',clock_timestamp())""",
            (
                archive,
                archive,
                archive,
                state,
                competition,
                facts,
                hashlib.sha256(facts.encode()).hexdigest(),
            ),
        )
    connection.commit()
    return archive


def _identity_evidence(
    connection: psycopg.Connection[Any], fixture: UUID | None, *, active: bool
) -> dict[str, Any] | None:
    row = connection.execute(
        """SELECT to_jsonb(r)-'active' FROM football.fixture_identity_resolutions r
           WHERE member_fixture_id=%s AND active=%s""",
        (fixture, active),
    ).fetchone()
    return dict(row[0]) if row else None


def test_new_soccerway_final_wakes_a_fixture_past_its_recovery_horizon(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from football.product.result_recovery import RecoveryRequest, due_fixtures

    now = datetime.now(UTC)
    fixtures = _seed(connection, tmp_path, now)
    schedule = _schedule(now)
    rows = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(schedule)
    ]
    client = FakeClient(now, rows)
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    recover_soccerway_results(sync, client, limit=8)
    # Reopen a settled, Soccerway-mapped fixture as one whose horizon has passed.
    target = fixtures[1]
    connection.execute(
        "DELETE FROM football.product_team_match_history WHERE fixture_id=%s", (target,)
    )
    connection.execute(
        """UPDATE football.product_fixtures
           SET status='SCHEDULED',home_score=NULL,away_score=NULL WHERE fixture_id=%s""",
        (target,),
    )
    connection.execute(
        """INSERT INTO football.product_result_recovery_state (
               fixture_id,provider_code,purpose,outcome,attempts,first_checked_at,
               last_checked_at,next_check_at)
           VALUES (%s,'soccerway','RECOVERY','RESULT_UNAVAILABLE',3,
                   clock_timestamp()-interval '15 days',clock_timestamp(),'infinity')
           ON CONFLICT (fixture_id,provider_code) DO UPDATE
           SET purpose='RECOVERY',outcome='RESULT_UNAVAILABLE',
               last_checked_at=clock_timestamp(),next_check_at='infinity'""",
        (target,),
    )
    connection.execute(
        """UPDATE football.product_provider_fixture_observations
           SET observed_at=clock_timestamp()-interval '2 days'
           WHERE provider_code='soccerway' AND canonical_fixture_id=%s""",
        (target,),
    )
    connection.commit()
    due = {f.fixture_id for f in due_fixtures(connection, "soccerway", RecoveryRequest(8))}
    assert target not in due
    # A newer retained final, as an archived season page would bring, wakes it.
    connection.execute(
        """UPDATE football.product_provider_fixture_observations SET observed_at=clock_timestamp()
           WHERE provider_code='soccerway' AND canonical_fixture_id=%s""",
        (target,),
    )
    connection.commit()
    due = {f.fixture_id for f in due_fixtures(connection, "soccerway", RecoveryRequest(8))}
    assert target in due


def test_historical_backfill_reads_no_listing_and_settles_within_its_budget(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from football.product.soccerway_recovery import backfill_soccerway_history

    now = datetime.now(UTC)
    fixtures = _seed(connection, tmp_path, now)
    schedule = _schedule(now)
    rows = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(schedule)
    ]
    rows[-1] = (*rows[-1][:4], 3, 1)
    client = FakeClient(now, rows)
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    # An old listing, retained long ago, named the route and these teams; the
    # competition has listed nothing recently. No listing is read by backfill.
    from football.product.operational_support import SyncCounts
    from football.product.soccerway_recovery import _retain, _Run

    old = now - timedelta(days=400)
    seed = [
        (f"Old{index:05d}", home, away, old + timedelta(days=index), 1, 0)
        for index, (home, away) in enumerate(zip(TEAMS, TEAMS[1:] + TEAMS[:1], strict=True))
    ]
    _retain(
        _Run(sync, client, SyncCounts(), {}, set(), {}, {}),
        "fixtures-old",
        _response("old", _feed(seed)),
    )
    connection.commit()

    summary = backfill_soccerway_history(sync, client, max_requests=5)

    assert client.listing_requests == []
    assert client.competition_requests == [ROUTE]
    assert summary["mode"] == "HISTORICAL_BACKFILL"
    assert summary["corroboration"]["TstLg001"]["reason"] == "ALIGNED"
    assert connection.execute(
        """SELECT status,home_score,away_score,result_score_basis
           FROM football.product_fixtures WHERE fixture_id=%s""",
        (fixtures[-1],),
    ).fetchone() == ("FINISHED", 3, 1, "REGULATION_90")
    # The read is checkpointed: a second pass finds nothing due and requests nothing.
    again = backfill_soccerway_history(sync, client, max_requests=5)
    assert client.competition_requests == [ROUTE]
    assert again["acquisition"]["attempted_requests"] == 0


def test_upcoming_daily_listing_binds_a_verified_fixture_within_the_backfill_budget(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from football.product.soccerway_recovery import backfill_soccerway_history

    now = datetime.now(UTC)
    target = _seed(connection, tmp_path, now)[-1]
    schedule = _schedule(now)
    previous = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(schedule[:-1])
    ]
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    recover_soccerway_results(sync, FakeClient(now, previous), limit=8)
    kickoff = (now + timedelta(days=1)).replace(hour=15, minute=0, second=0, microsecond=0)
    connection.execute(
        "UPDATE football.product_fixtures SET kickoff_at=%s WHERE fixture_id=%s",
        (kickoff, target),
    )
    # The teams and competition are trusted, but this evidence carries no
    # current competition route to fetch before the daily listing.
    connection.execute(
        """DELETE FROM football.product_provider_refresh_state
           WHERE provider_code='soccerway' AND resource_name LIKE 'competition-route:TstLg001:%'"""
    )
    connection.commit()
    home, away, _, _, _ = schedule[-1]

    class UpcomingClient(FakeClient):
        def competition_fixtures(self, route: str) -> list[SoccerwayResponse]:
            return self.competition_results(route)

        def matches_by_date(self, day: date) -> SoccerwayResponse:
            self.listing_requests.append(day)
            assert day == kickoff.date()
            feed = _feed([("Upcoming01", home, away, kickoff, 0, 0)])
            return _response(
                f"listing/{day}",
                feed.replace("¬AC÷3¬", "¬AC÷1¬").replace("¬AG÷0¬AH÷0¬AT÷0¬AU÷0", ""),
            )

    client = UpcomingClient(now, [])
    summary = backfill_soccerway_history(sync, client, max_requests=1)
    assert client.listing_requests == [kickoff.date()]
    assert client.competition_requests == []
    assert summary["acquisition"]["attempted_requests"] == 1
    assert summary["listings_read"] == [kickoff.date().isoformat()]
    assert connection.execute(
        """SELECT f.status,f.home_score,f.away_score,m.provider_match_id
           FROM football.product_fixtures f JOIN football.match_provider_mappings m
             ON m.match_id=f.fixture_id
           JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
           WHERE f.fixture_id=%s AND m.valid_to IS NULL""",
        (target,),
    ).fetchall() == [("SCHEDULED", None, None, "Upcoming01")]
    assert connection.execute(
        """SELECT count(*) FROM football.product_team_match_history WHERE fixture_id=%s""",
        (target,),
    ).fetchone() == (0,)
    backfill_soccerway_history(sync, client, max_requests=1)
    assert client.listing_requests == [kickoff.date()]


def test_catalog_discovers_a_competition_without_a_prior_listing(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from football.product.soccerway_recovery import (
        backfill_soccerway_history,
        refresh_soccerway_catalog,
    )

    now = datetime.now(UTC)
    fixtures = _seed(connection, tmp_path, now)
    rows = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(_schedule(now))
    ]

    class CatalogClient(FakeClient):
        def competition_catalog(self) -> tuple[SoccerwayResponse, set[str]]:
            return _response("catalog", ""), {ROUTE}

    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    client = CatalogClient(now, rows)
    assert refresh_soccerway_catalog(sync, client) == {"status": "REFRESHED", "routes": 1}
    assert refresh_soccerway_catalog(sync, client) == {"status": "NOT_DUE"}
    backfill_soccerway_history(
        sync, client, max_requests=1, clock=lambda: 0.0, sleep=lambda _: None
    )

    assert client.listing_requests == [] and client.competition_requests == [ROUTE]
    assert connection.execute(
        """SELECT f.status,m.provider_match_id
           FROM football.product_fixtures f
           JOIN football.match_provider_mappings m ON m.match_id=f.fixture_id
           JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
           WHERE f.fixture_id=%s AND m.valid_to IS NULL""",
        (fixtures[-1],),
    ).fetchall() == [("FINISHED", rows[-1][0])]


def test_backfill_resumes_catalog_archives_before_competition_admission(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from football.product.soccerway_recovery import (
        backfill_soccerway_history,
        refresh_soccerway_catalog,
    )

    now = datetime.now(UTC)
    fixtures = _seed(connection, tmp_path, now)
    old = (now - timedelta(days=400)).replace(microsecond=0)
    connection.execute(
        "UPDATE football.product_fixtures SET kickoff_at=%s WHERE fixture_id=%s",
        (old, fixtures[-1]),
    )
    connection.commit()
    current = [("Current1", TEAMS[0], TEAMS[1], now, 0, 0)]
    archived = f"{ROUTE}-{old.year}"

    class CatalogClient(FakeClient):
        def competition_catalog(self) -> tuple[SoccerwayResponse, set[str]]:
            return _response("catalog", ""), {ROUTE}

        def archive_routes(self, route: str) -> dict[str, str]:
            assert route == ROUTE
            return {str(old.year): archived}

        def competition_results(self, route: str) -> list[SoccerwayResponse]:
            self.competition_requests.append(route)
            assert route in (ROUTE, archived)
            return [_response(route, _feed(current))]

    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    first = CatalogClient(now, [])
    refresh_soccerway_catalog(sync, first)
    summary = backfill_soccerway_history(
        sync, first, max_requests=1, clock=lambda: 0.0, sleep=lambda _: None
    )
    assert summary["ended"] == "REQUEST_BUDGET"
    assert first.competition_requests == [ROUTE]
    assert summary["corroboration"]["TstLg001"]["reason"] != "ALIGNED"

    resumed = CatalogClient(now, [])
    backfill_soccerway_history(
        sync, resumed, max_requests=1, clock=lambda: 0.0, sleep=lambda _: None
    )
    assert resumed.competition_requests == [archived]


@pytest.mark.parametrize("mode", ["direct", "retained", "provisional"])
def test_backfill_discovers_a_scheduled_fixture_without_any_missing_final(
    connection: psycopg.Connection[Any], tmp_path: Path, mode: str
) -> None:
    from football.product.operational_support import SyncCounts
    from football.product.soccerway_recovery import (
        backfill_soccerway_history,
        repair_soccerway_mappings,
    )

    now = datetime.now(UTC)
    fixtures = _seed(connection, tmp_path, now)
    rows = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(_schedule(now))
    ]
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    recover_soccerway_results(sync, FakeClient(now, rows[1:]), limit=8)
    kickoff = (now + timedelta(days=3)).replace(microsecond=0)
    connection.execute(
        """UPDATE football.product_fixtures
           SET status='SCHEDULED',kickoff_at=%s,identity_status=%s,home_score=NULL,away_score=NULL
           WHERE fixture_id=%s""",
        (kickoff, "PROVISIONAL" if mode == "provisional" else "VERIFIED", fixtures[0]),
    )
    # Existing trusted identities use the production kickoff tolerance.
    feed = _feed([(*rows[0][:3], kickoff + timedelta(minutes=20), 0, 0)])
    scheduled = feed.replace("¬AB÷3¬CR÷3¬AC÷3", "¬AB÷1¬CR÷1¬AC÷1")
    retained = None
    if mode == "retained":
        raw = (
            f"<script>cjs.initialFeeds['fixtures'] = {{ data: `{scheduled}`, "
            "allEventsCount: 1, };</script>"
        ).encode()
        retained = sync._record_response(
            f"competition-results:{ROUTE}:0",
            SoccerwayResponse(
                f"https://www.soccerway.com/{ROUTE}/results/",
                now,
                hashlib.sha256(raw).hexdigest(),
                raw,
                "text/html",
                (),
            ),
        )
    connection.commit()
    fixture_requests: list[str] = []

    class ScheduleClient(FakeClient):
        def competition_fixtures(self, route: str) -> list[SoccerwayResponse]:
            assert route == ROUTE
            fixture_requests.append(route)
            return [_response(route + "/fixtures", scheduled)]

    client = ScheduleClient(now, [])
    summary = backfill_soccerway_history(
        sync, client, max_requests=1, clock=lambda: 0.0, sleep=lambda _: None
    )

    if retained is None:
        assert summary["ended"] == "REQUEST_BUDGET"
    assert fixture_requests == ([] if retained is not None else [ROUTE])
    assert client.competition_requests == []
    binding = connection.execute(
        """SELECT f.status,f.home_score,f.away_score,m.provider_match_id
           FROM football.product_fixtures f
           JOIN football.match_provider_mappings m ON m.match_id=f.fixture_id
           JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
           WHERE f.fixture_id=%s AND m.valid_to IS NULL""",
        (fixtures[0],),
    ).fetchall()
    assert binding == ([] if mode == "provisional" else [("SCHEDULED", None, None, rows[0][0])])
    if retained is not None:
        assert connection.execute(
            """SELECT DISTINCT source_snapshot_id
               FROM football.product_provider_fixture_observations
               WHERE provider_code='soccerway' AND provider_match_id=%s
                 AND canonical_status='SCHEDULED'""",
            (rows[0][0],),
        ).fetchall() == [(retained,)]
    if mode == "provisional":
        assert connection.execute(
            """SELECT canonical_fixture_id FROM football.product_provider_fixture_observations
               WHERE provider_code='soccerway' AND provider_match_id=%s""",
            (rows[0][0],),
        ).fetchall() == [(None,)]
        connection.execute(
            """UPDATE football.product_fixtures
               SET identity_status='VERIFIED',updated_at=clock_timestamp() WHERE fixture_id=%s""",
            (fixtures[0],),
        )
        connection.execute(
            """UPDATE football.product_provider_competition_alignments
               SET evidence='{"refused":1}',checked_at=clock_timestamp()
               WHERE provider_code='soccerway' AND provider_competition_id='TstLg001'"""
        )
        connection.commit()
        resumed = OperationalProviderSync(
            connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
        )
        assert repair_soccerway_mappings(resumed, SyncCounts())["applied"] == 1
        assert connection.execute(
            """SELECT evidence->'season_calendar_rechecked'
               FROM football.product_provider_competition_alignments
               WHERE provider_code='soccerway' AND provider_competition_id='TstLg001'"""
        ).fetchone() == (SEASON_CALENDAR_SUPERSESSION_VERSION,)
        assert repair_soccerway_mappings(resumed, SyncCounts())["applied"] == 0


class LiveClient(FakeClient):
    """A listing with one in-play match, then a change feed."""

    def __init__(self, now: datetime, rows: list[tuple[str, str, str, datetime, int, int]]):
        super().__init__(now, rows)
        self.changes: list[str] = []

    def matches_by_date(self, day: date) -> SoccerwayResponse:
        self.listing_requests.append(day)
        match, home, away, kickoff = self.rows[0][:4]
        header = f"SA÷1¬~ZA÷TESTLAND: Test League¬ZEE÷TstLg001¬ZB÷999¬ZL÷/{ROUTE}/¬~"
        body = (
            f"AA÷{match}¬AD÷{int(kickoff.timestamp())}¬AB÷2¬CR÷2¬AC÷12"
            f"¬AE÷{SOCCERWAY_NAMES[home]}¬AF÷{SOCCERWAY_NAMES[away]}"
            f"¬PX÷t{TEAMS.index(home)}¬PY÷t{TEAMS.index(away)}¬AG÷0¬AH÷0¬AT÷0¬AU÷0¬~"
        )
        return _response(f"listing/{day}", header + body)

    def live_changes(self) -> SoccerwayResponse:
        text = "SA÷1¬~" + (self.changes.pop(0) if self.changes else "")
        return _response("changes", text)


class FakeClock:
    """Session time that advances only when the session sleeps."""

    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def live_fixture(
    connection: psycopg.Connection[Any], tmp_path: Path, now: datetime, *, mapped: bool = True
) -> tuple[
    OperationalProviderSync, UUID, str, datetime, list[tuple[str, str, str, datetime, int, int]]
]:
    """Move the first seeded fixture into the live window, with trusted team and league IDs."""
    fixtures = _seed(connection, tmp_path, now)
    schedule = _schedule(now)
    rows = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(schedule)
    ]
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    recover_soccerway_results(sync, FakeClient(now, rows if mapped else rows[1:]), limit=8)
    kickoff = (now - timedelta(minutes=30)).replace(microsecond=0)
    target = fixtures[0]
    connection.execute(
        "DELETE FROM football.product_team_match_history WHERE fixture_id=%s", (target,)
    )
    connection.execute(
        """UPDATE football.product_fixtures SET status='SCHEDULED',home_score=NULL,
               away_score=NULL,kickoff_at=%s,updated_at=%s WHERE fixture_id=%s""",
        (kickoff, now - timedelta(hours=1), target),
    )
    connection.commit()
    return sync, target, rows[0][0], kickoff, rows


def test_live_session_updates_an_uncovered_fixture_from_the_change_feed(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from football.product.soccerway_live import run_soccerway_live

    now = datetime.now(UTC)
    sync, target, match, kickoff, rows = live_fixture(connection, tmp_path, now)
    client = LiveClient(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    stamp = int((now - timedelta(seconds=5)).timestamp())
    client.changes = [f"AA÷{match}¬AG÷1¬AT÷1¬AR÷{stamp}¬~"]
    clock = FakeClock(now)

    summary = run_soccerway_live(
        sync, client, seconds=90, poll_interval=15, clock=clock, sleep=clock.sleep
    )

    assert summary["mode"] == "primary" and summary["polled_targets"] == 1
    assert summary["fallback_reasons"] == {"PREFERRED_UNBOUND": 1}
    # One listing, then a poll every 15 s for the whole session (0 s to 90 s).
    assert summary["listing_requests"] == 1 and summary["change_requests"] == 7
    assert summary["ended"] == "SESSION_LIMIT" and summary["covered_fixtures"] == 1
    assert connection.execute(
        "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (target,),
    ).fetchone() == ("LIVE", 1, 0)
    latest = connection.execute(
        """SELECT source_updated_at FROM football.product_provider_fixture_observations
           WHERE provider_code='soccerway' AND canonical_fixture_id=%s
           ORDER BY observed_at DESC LIMIT 1""",
        (target,),
    ).fetchone()
    assert latest == (datetime.fromtimestamp(stamp, UTC),)


def test_soccerway_live_publishes_a_complete_goal_with_reused_provider_timestamp(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from football.product.soccerway_live import run_soccerway_live

    now = datetime.now(UTC)
    sync, target, match, kickoff, rows = live_fixture(connection, tmp_path, now)
    client = LiveClient(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    stamp = int((now - timedelta(seconds=5)).timestamp())
    client.changes = [
        f"AA÷{match}¬AC÷12¬AR÷{stamp}¬AG÷0¬AH÷0¬AT÷0¬AU÷0¬~",
        f"AA÷{match}¬AC÷12¬AR÷{stamp}¬AG÷1¬AH÷0¬AT÷1¬AU÷0¬~",
        f"AA÷{match}¬AC÷12¬AR÷{stamp}¬AG÷0¬AH÷0¬AT÷0¬AU÷0¬~",
    ]
    clock = FakeClock(now)
    summary = run_soccerway_live(
        sync, client, seconds=45, poll_interval=15, clock=clock, sleep=clock.sleep
    )

    assert summary["listing_requests"] == 1 and summary["canonical_updates"] == 2
    assert connection.execute(
        "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (target,),
    ).fetchone() == ("LIVE", 1, 0)
    assert connection.execute(
        """SELECT home_score,away_score,source_updated_at
           FROM football.product_provider_fixture_observations
           WHERE provider_code='soccerway' AND canonical_fixture_id=%s AND canonical_status='LIVE'
           ORDER BY observed_at""",
        (target,),
    ).fetchall() == [
        (0, 0, datetime.fromtimestamp(stamp, UTC)),
        (1, 0, datetime.fromtimestamp(stamp, UTC)),
    ]


def test_live_session_discovers_an_unmapped_fixture_and_polls_it_immediately(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from football.product.soccerway_live import run_soccerway_live

    now = datetime.now(UTC)
    sync, fixture_id, match, kickoff, rows = live_fixture(connection, tmp_path, now, mapped=False)
    assert connection.execute(
        """SELECT count(*) FROM football.match_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
           WHERE m.match_id=%s AND m.valid_to IS NULL""",
        (fixture_id,),
    ).fetchone() == (0,)
    connection.commit()
    client = LiveClient(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    stamp = int((now - timedelta(seconds=5)).timestamp())
    client.changes = [f"AA÷{match}¬AG÷1¬AT÷1¬AR÷{stamp}¬~"]
    clock = FakeClock(now)

    summary = run_soccerway_live(sync, client, seconds=0, clock=clock, sleep=clock.sleep)

    assert client.listing_requests == [kickoff.date()]
    assert summary["polled_targets"] == 1 and summary["change_requests"] == 1
    assert connection.execute(
        """SELECT f.status,f.home_score,f.away_score,m.provider_match_id
           FROM football.product_fixtures f
           JOIN football.match_provider_mappings m ON m.match_id=f.fixture_id
           JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
           WHERE f.fixture_id=%s AND m.valid_to IS NULL""",
        (fixture_id,),
    ).fetchall() == [("LIVE", 1, 0, match)]


def test_soccerway_live_discovery_retries_a_retained_miss_after_restart(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from football.product.resolution_cases import case_detail, case_page
    from football.product.soccerway_live import CHANGE_FEED_RETENTION, run_soccerway_live

    now = datetime.now(UTC)
    sync, fixture, match, kickoff, rows = live_fixture(connection, tmp_path, now, mapped=False)
    clock = FakeClock(now)
    unrelated = LiveClient(
        now, [(match, rows[0][1], rows[0][2], kickoff - timedelta(hours=3), 0, 0)]
    )
    run_soccerway_live(sync, unrelated, seconds=0, clock=clock, sleep=clock.sleep)
    key = f"fixture_discovery:{fixture}"
    page = case_page(connection, "fixtures", {"kind": "fixture_discovery"})
    assert [item["case_key"] for item in page["items"]] == [key]
    detail = case_detail(connection, tmp_path, key)
    assert detail["reason"] == "NO_CANDIDATE_IN_LISTING_WINDOW"
    assert detail["source_snapshot_id"] is not None
    assert detail["candidate_provider_match_ids"] == []
    assert datetime.fromisoformat(detail["next_attempt_at"]) == now + CHANGE_FEED_RETENTION
    connection.commit()

    corrected = LiveClient(now, [(match, rows[0][1], rows[0][2], kickoff, 0, 0)])
    run_soccerway_live(sync, corrected, seconds=0, clock=clock, sleep=clock.sleep)
    assert corrected.listing_requests == []
    clock.sleep(CHANGE_FEED_RETENTION.total_seconds())

    stamp = int(now.timestamp())
    corrected.changes = [f"AA÷{match}¬AG÷1¬AT÷1¬AR÷{stamp}¬~"]
    summary = run_soccerway_live(sync, corrected, seconds=0, clock=clock, sleep=clock.sleep)

    assert summary["newly_mapped"] == summary["change_requests"] == 1
    assert connection.execute(
        """SELECT reason,candidate_provider_match_ids,next_attempt_at
           FROM football.product_soccerway_fixture_discovery WHERE fixture_id=%s""",
        (fixture,),
    ).fetchone() == ("MAPPED", [match], None)


def test_live_session_requests_nothing_without_a_target(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from football.product.soccerway_live import run_soccerway_live

    now = datetime.now(UTC)
    _seed(connection, tmp_path, now)
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    client = LiveClient(now, [])
    summary = run_soccerway_live(sync, client, sleep=lambda _: None)
    assert summary["targets"] == 0
    assert client.listing_requests == [] and summary["change_requests"] == 0


@pytest.mark.parametrize("surface", ["feed", "page"])
def test_retry_after_defers_other_soccerway_lanes(
    connection: psycopg.Connection[Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    surface: str,
) -> None:
    monkeypatch.setenv("MATCHFORGE_SOCCERWAY_ENABLED", "true")
    # Isolate HTTP and exercise the operating client's actual guard and feed error path.
    monkeypatch.setattr(
        "football.providers.sources.flashscore.FlashscoreSource.feed_signature",
        lambda source, page: "test-signature",
    )
    signed_page = ProviderPayload(
        provider="soccerway",
        resource_key="home",
        acquired_at=datetime.now(UTC),
        raw=b"<html>",
        media_type="text/html",
    )
    headers = Message()
    headers["Retry-After"] = "120"
    opened: list[object] = []

    def rate_limit(request: object, *, timeout: float) -> Any:
        opened.append(request)
        raise HTTPError("https://example.invalid", 429, "limited", headers, None)

    monkeypatch.setattr("football.providers.sources.flashscore.open_bounded", rate_limit)
    _, live = _soccerway_sync(connection, tmp_path)
    monkeypatch.setattr("football.providers.base.open_bounded", rate_limit)
    if surface == "feed":
        live._signed = signed_page
    with pytest.raises(HistoryDeferred, match="PROVIDER_RETRY_AFTER") as limited:
        live.live_changes()
    assert limited.value.until > datetime.now(UTC) + timedelta(seconds=115)

    other_url = make_conninfo(os.environ["TEST_DATABASE_URL"], dbname=connection.info.dbname)
    with psycopg.connect(other_url) as other_connection:
        _, backfill = _soccerway_sync(other_connection, tmp_path, historical=True)
        backfill._signed = signed_page
        with pytest.raises(HistoryDeferred, match="PROVIDER_RETRY_AFTER"):
            backfill.matches_by_date(datetime.now(UTC).date())
        recovery_sync, recovery = _soccerway_sync(other_connection, tmp_path)
        summary = recover_soccerway_results(recovery_sync, recovery, limit=1)
        errors = summary["errors"]
        assert isinstance(errors, dict) and "PROVIDER_RETRY_AFTER" in errors["provider"]
        state = other_connection.execute(
            "SELECT failed_requests, last_success_at, next_attempt_at "
            "FROM football.product_provider_refresh_state WHERE provider_code='soccerway'"
        ).fetchone()
        assert state == (0, None, limited.value.until)
    assert len(opened) == 1
    assert connection.execute(
        "SELECT requests_used, historical_requests_used, last_error "
        "FROM football.provider_request_budgets WHERE provider_code='soccerway'"
    ).fetchone() == (1, 0, "HTTP 429")


def test_rich_recovery_resumes_and_keeps_settled_scores(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    from football.product.soccerway_details import (
        RichDetailCounts,
        due_soccerway_details,
        recover_soccerway_details,
    )

    now = datetime.now(UTC)
    schedule = _schedule(now)
    fixtures = _seed(connection, tmp_path, now)
    listing = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(schedule)
    ]
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    recover_soccerway_results(sync, cast(SoccerwayClient, FakeClient(now, listing)), limit=50)
    native, home, away, kickoff, _, _ = listing[-2]
    fixture = fixtures[-2]
    teams = (f"t{TEAMS.index(home)}", f"t{TEAMS.index(away)}")
    before = connection.execute(
        "SELECT status,home_score,away_score,result_score_basis FROM football.product_fixtures "
        "WHERE fixture_id=%s",
        (fixture,),
    ).fetchone()
    connection.commit()
    assert before is not None and before[0] == "FINISHED"

    class DetailClient(SoccerwayClient):
        def __init__(self) -> None:
            super().__init__(SoccerwaySource())
            self.requests: list[str] = []
            self.fail_statistics_once = True

        def match_page(self, match_id: str) -> ProviderPayload:
            assert match_id == native
            self.requests.append("page")
            return ProviderPayload(
                provider="soccerway",
                resource_key="match/" + native,
                acquired_at=datetime.now(UTC),
                raw=b"page",
                media_type="text/html",
            )

        def match_detail(self, page: ProviderPayload) -> SoccerwayMatchDetail:
            assert page.raw == b"page"
            return SoccerwayMatchDetail(
                kickoff,
                3,
                teams,
                ("hp", "ap"),
                ("summary", "events", "statistics", "lineups", "player_statistics"),
            )

        def detail_feed(self, page: ProviderPayload, family: DetailFeed) -> ProviderPayload:
            self.requests.append(family)
            if family == "statistics" and self.fail_statistics_once:
                self.fail_statistics_once = False
                raise ProviderFetchError("Source feed request failed") from TimeoutError()
            feeds = {
                "summary": "AC÷3¬BA÷1¬BB÷0",
                "events": "AC÷1st Half¬~III÷event1¬IA÷1¬IB÷20'¬IE÷3¬IU÷/player/home/hpl/",
                "statistics": "SE÷Match¬~SD÷16¬SG÷Corner kicks¬SH÷3¬SI÷0¬~",
            }
            queries = {
                "lineups": _rich_test_lineups(),
                "player_statistics": {
                    "data": {
                        "findEventPMSById": {
                            "eventCurrentStage": {"eventStageTypeForLivenessEvaluation": 3},
                            "stats": {
                                "entries": [
                                    {"playerId": "hpl", "typeId": "PASSES_TOTAL", "rawValue": "32"}
                                ]
                            },
                        }
                    }
                },
            }
            return ProviderPayload(
                provider="soccerway",
                resource_key=self.detail_resource_key(native, family),
                acquired_at=datetime.now(UTC),
                raw=(feeds[family] if family in feeds else json.dumps(queries[family])).encode(),
                media_type="text/plain" if family in feeds else "application/json",
            )

    client = DetailClient()

    def run(pause_after: int) -> RichDetailCounts:
        counts = RichDetailCounts()
        recover_soccerway_details(
            sync,
            client,
            targets=due_soccerway_details(sync, (kickoff, kickoff), 1),
            limit=1,
            spent=lambda: counts.requests >= pause_after,
            counts=counts,
            on_request=lambda: None,
            historical_freshness=lambda _: timedelta(days=7),
        )
        return counts

    def allow_retry() -> None:
        connection.execute(
            "UPDATE football.product_provider_refresh_state SET next_attempt_at=clock_timestamp() "
            "WHERE provider_code='soccerway' AND resource_name=%s",
            ("rich-match:" + native,),
        )
        connection.commit()

    assert run(1).fixtures == 0
    allow_retry()
    first_due = next(due_soccerway_details(sync, None, 1))
    assert first_due.fixture == fixture  # Resume before untouched matches.
    for _ in range(2):
        assert run(1).fixtures == 0
        allow_retry()
    failed = run(1)
    assert failed.fixtures == 0
    assert failed.errors == {"RICH_FEED:statistics: Source feed request failed (TimeoutError)": 1}
    allow_retry()
    for _ in range(2):
        assert run(1).fixtures == 0
        allow_retry()
    assert run(1).fixtures == 1
    assert client.requests == [
        "page",
        "summary",
        "events",
        "statistics",
        "statistics",
        "lineups",
        "player_statistics",
    ]
    assert run(10).requests == 0
    stored = connection.execute(
        """SELECT resource_type,point_in_time_eligibility,payload
           FROM football.product_uncontested_provider_resources
           WHERE canonical_fixture_id=%s AND provider_code='soccerway' ORDER BY resource_type""",
        (fixture,),
    ).fetchall()
    connection.commit()
    assert [row[:2] for row in stored] == [
        ("LINEUPS", "INELIGIBLE_POST_MATCH"),
        ("MATCH_DETAILS", "INELIGIBLE_POST_MATCH"),
        ("NORMALIZED_EVENTS", "INELIGIBLE_POST_MATCH"),
        ("NORMALIZED_STATISTICS", "INELIGIBLE_POST_MATCH"),
        ("PLAYER_RATINGS", "INELIGIBLE_POST_MATCH"),
    ]
    assert stored[2][2]["events"][0]["player_id"] == "hpl"
    payload = stored[3][2]
    assert payload["statistics"][0]["metric"] == "corners"
    assert (payload["statistics"][0]["home"], payload["statistics"][0]["away"]) == (3, 0)
    assert payload["provenance"]["match_page_snapshot_id"]
    player = stored[4][2]
    assert player["observations"][0]["passes"] == 32
    assert player["observations"][0]["player"]["canonical_id"] is None
    assert player["provenance"]["lineup_snapshot_id"]
    allow_retry()
    assert run(10).fixtures == 1
    assert connection.execute(
        """SELECT count(*) FROM football.product_provider_resource_observations
           WHERE canonical_fixture_id=%s AND provider_code='soccerway'""",
        (fixture,),
    ).fetchone() == (5,)
    assert (
        connection.execute(
            "SELECT status,home_score,away_score,result_score_basis FROM football.product_fixtures "
            "WHERE fixture_id=%s",
            (fixture,),
        ).fetchone()
        == before
    )


def _rich_test_lineups() -> dict[str, object]:
    return {
        "data": {
            "findEventById": {
                "eventStage": {"eventStage": 3},
                "eventParticipants": [
                    {
                        "id": identifier,
                        "type": {"side": side},
                        "lineup": {
                            "formation": {"name": "4-3-3"},
                            "groups": [
                                {"name": "Starting Lineups", "sortKey": 11, "playerIds": [player]}
                            ],
                            "players": [
                                {"id": player, "participantId": player, "listName": "Player"}
                            ],
                        },
                    }
                    for identifier, side, player in (("hp", "HOME", "hpl"), ("ap", "AWAY", "apl"))
                ],
            }
        }
    }


@pytest.mark.parametrize("fresh_source", [False, True])
def test_soccerway_schedule_moves_only_a_stale_scheduled_fixture(
    connection: psycopg.Connection[Any], tmp_path: Path, fresh_source: bool
) -> None:
    """A stale placeholder kickoff moves to Soccerway's, unless a source is fresher."""
    from football.product.operational_support import SyncCounts
    from football.product.schedule_corroboration import corroborate_competition

    now = datetime.now(UTC)
    fixtures = _seed(connection, tmp_path, now)
    schedule = _schedule(now)
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", minimum_interval_seconds=0
    )
    finals = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(schedule[:-1])
    ]
    recover_soccerway_results(sync, FakeClient(now, finals), limit=8)
    placeholder = (now + timedelta(days=2)).replace(minute=0, second=0, microsecond=0)
    confirmed = placeholder - timedelta(hours=18)
    connection.execute(
        "UPDATE football.product_fixtures SET kickoff_at=%s WHERE fixture_id=%s",
        (placeholder, fixtures[-1]),
    )
    connection.commit()
    home, away = schedule[-1][:2]

    def upcoming(provider: str, match: str, at: datetime, observed: datetime) -> PitchApiFixture:
        return PitchApiFixture(
            provider_match_id=match, provider_competition_id="TstLg001",
            provider_home_team_id=f"t{TEAMS.index(home)}",
            provider_away_team_id=f"t{TEAMS.index(away)}",
            home_team_name=SOCCERWAY_NAMES[home], away_team_name=SOCCERWAY_NAMES[away],
            kickoff_at=at, status="SCHEDULED", provider_status="Not started",
            home_score=None, away_score=None, minute=None, added_time=None, period=None,
            source_updated_at=None, observed_at=observed,
            provider_competition_name="TESTLAND: Test League",
        )  # fmt: skip

    snapshot = sync._record_response("listing/upcoming", _response("listing/upcoming", "up"))
    sync._store_observation(upcoming("soccerway", "Upcoming01", confirmed, now), snapshot, None)
    if fresh_source:
        # Another provider reported the placeholder after Soccerway's listing.
        pitch = OperationalProviderSync(connection, tmp_path, provider_code="pitchapi")
        body = b'{"fresh": true}'
        fresh = pitch._record_response(
            "fresh", PitchApiResponse("t", now, hashlib.sha256(body).hexdigest(), body, {})
        )
        pitch._store_observation(
            upcoming("pitchapi", "m_fresh", placeholder, now + timedelta(hours=1)),
            fresh,
            fixtures[-1],
        )
    connection.commit()

    outcome = corroborate_competition(sync, "TstLg001", SyncCounts())

    assert outcome["reason"] == "ALIGNED", outcome
    kickoff, status = connection.execute(
        "SELECT kickoff_at,status FROM football.product_fixtures WHERE fixture_id=%s",
        (fixtures[-1],),
    ).fetchone()
    assert status == "SCHEDULED"
    assert kickoff == (placeholder if fresh_source else confirmed)
    assert outcome["rescheduled"] == (0 if fresh_source else 1)
    if not fresh_source:
        assert fixture_attributions(connection, fixtures[-1])[-1] != "UNATTRIBUTED"
    bound = connection.execute(
        """SELECT m.match_id FROM football.match_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
           WHERE m.provider_match_id='Upcoming01' AND m.valid_to IS NULL"""
    ).fetchall()
    assert bound == ([] if fresh_source else [(fixtures[-1],)])


def test_independent_acquisition_populates_an_empty_matchday_and_survives_an_outage(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    """Soccerway alone fills an empty matchday; an outage keeps everything it admitted."""
    from football.product.soccerway_recovery import acquire_soccerway_fixtures, acquisition_days

    now = datetime.now(UTC)
    today = now.date()
    assert acquisition_days(today)[:3] == [today - timedelta(1), today, today + timedelta(1)]
    assert acquisition_days(today, (today + timedelta(9), today + timedelta(12))) == []
    tomorrow = (now + timedelta(days=1)).replace(hour=15, minute=0, second=0, microsecond=0)
    new = [
        ("SwNew001", "Charlie United", "Echo Athletic", tomorrow, None, None),
        ("SwNew002", "Bravo City", "Delta Rovers", tomorrow + timedelta(hours=2), None, None),
    ]

    class ListingClient(FakeClient):
        def matches_by_date(self, day: date) -> SoccerwayResponse:
            self.listing_requests.append(day)
            listed = [row for row in self.rows if row[3].date() == day]
            return _response(f"listing/{day}", _feed(listed))

    # Empty database: a competition nobody knows has no season, so its matches are
    # retained and reported as held, never guessed into fixtures.
    with head_database("football_soccerway_empty_") as url, psycopg.connect(url) as empty:
        held = acquire_soccerway_fixtures(
            OperationalProviderSync(
                empty, tmp_path / "empty", provider_code="soccerway", minimum_interval_seconds=0
            ),
            ListingClient(now, new),
        )
        totals = cast(dict[str, int], held["summary"])
        assert totals["admitted"] == 0 and totals["held"] >= 2, held

    # Test League is aligned from its finals (schedule corroboration) and its 2026
    # season is dated, so its upcoming listed matches are admitted on Soccerway alone.
    competition = connection.execute(
        "SELECT competition_id FROM football.product_fixtures WHERE fixture_id=%s",
        (_seed(connection, tmp_path, now)[0],),
    ).fetchone()
    finals = [
        (f"Sw{index:05d}", home, away, kickoff, x, y)
        for index, (home, away, kickoff, x, y) in enumerate(_schedule(now))
    ]
    sync = OperationalProviderSync(
        connection,
        tmp_path,
        provider_code="soccerway",
        minimum_interval_seconds=0,
        season_calendar_inference=True,
    )
    recover_soccerway_results(sync, FakeClient(now, finals), limit=8)
    connection.execute(
        """UPDATE football.seasons SET start_date=%s,end_date=%s
           WHERE competition_id=%s""",
        (
            today - timedelta(days=200),
            today + timedelta(days=60),
            competition[0] if competition else None,
        ),
    )
    connection.execute("DELETE FROM football.product_provider_refresh_state")
    connection.commit()
    client = ListingClient(now, new)

    def visible() -> set[str]:
        found = connection.execute(
            """SELECT m.provider_match_id FROM football.match_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id AND p.code='soccerway'
               JOIN football.product_fixtures f ON f.fixture_id=m.match_id
               WHERE m.valid_to IS NULL AND m.provider_match_id LIKE 'SwNew%%'"""
        ).fetchall()
        connection.commit()
        return {row[0] for row in found}

    assert visible() == set()
    first = acquire_soccerway_fixtures(sync, client)

    assert client.listing_requests[:3] == [today - timedelta(1), today, today + timedelta(1)]
    assert len(client.listing_requests) == 9
    assert visible() == {"SwNew001", "SwNew002"}, json.dumps(
        {k: first[k] for k in ("summary", "acquisition", "errors")}, default=str
    )
    assert cast(dict[str, int], first["summary"])["admitted"] >= 2
    day = cast(dict[str, Any], first["days"])[(today + timedelta(1)).isoformat()]
    assert day["source"] == "LISTING" and day["admitted"] == 2

    class Down(FakeClient):
        def matches_by_date(self, day: date) -> SoccerwayResponse:
            self.listing_requests.append(day)
            raise ProviderFetchError("HTTP 503 from Soccerway")

    down = Down(now, [])
    # Fresh listings make no request: retained bytes are replayed and admit nothing twice.
    second = acquire_soccerway_fixtures(sync, down)
    assert down.listing_requests == []
    assert cast(dict[str, int], second["summary"])["admitted"] == 0
    assert cast(dict[str, Any], second["days"])[(today + timedelta(1)).isoformat()]["source"] == (
        "RETAINED"
    )
    # An operator's forced read during an outage fails, reports it and removes nothing.
    third = acquire_soccerway_fixtures(sync, down, dates=(today, today + timedelta(1)), forced=True)
    assert len(down.listing_requests) == 2
    assert cast(dict[str, int], third["summary"])["failed"] >= 2
    assert visible() == {"SwNew001", "SwNew002"}
