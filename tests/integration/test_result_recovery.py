"""Pre-P03 result recovery acceptance on a disposable PostgreSQL database.

Provider responses are simulated; identity, canonical, history and scheduling rules
run against the real schema.
"""

import hashlib
import json
import os
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import result_recovery
from football.product.api_football import (
    ApiFootballClient,
    ApiFootballError,
    ApiResponse,
    CapabilityStatus,
)
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import SyncCounts
from football.product.resolution_results import results_page
from football.product.result_recovery import (
    RecoveryRequest,
    _explain_declined_replay,
    discover_unmapped_fixtures,
    due_fixtures,
    recover_api_football_results,
    recover_provider_results,
    recovery_coverage,
    summarize_recovery,
)
from football.product.sync import ProductSync
from football.providers.pitchapi import PitchApiResponse, normalize_pitchapi_matches
from psycopg.conninfo import make_conninfo

from scripts.identity.official_source_baseline import baseline_records
from scripts.reviewed_fixture_kickoffs import correct_kickoffs
from tests.integration.test_operational_provider_sync import (
    fotmob_final,
    seed_reviewed_operational_fixture,
    seed_stale_provisional_link,
)
from tests.integration.test_operational_recovery import (
    recovery_connection as recovery_connection,
)


class ApiFootballWorld:
    """Simulated API-Football dates over real identity, canonical and history rules."""

    def __init__(
        self,
        connection: psycopg.Connection[Any],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        fixtures: dict[int, tuple[datetime, str]],
    ) -> None:
        self.connection = connection
        self.client = ApiFootballClient("test")
        self.sync = ProductSync(connection, self.client, tmp_path, tmp_path / "unused")
        self.refresh = OperationalProviderSync(
            connection, tmp_path, provider_code="api_football", minimum_interval_seconds=0
        )
        self.calls: list[date] = []
        self.failures: list[Exception] = []
        self.rows: dict[int, dict[str, Any]] = {}
        for number, (kickoff, short) in fixtures.items():
            self.rows[number] = {
                "fixture": {
                    "id": number,
                    "date": kickoff.isoformat(),
                    "status": {"short": short},
                    "venue": {},
                },
                "league": {
                    "id": 39,
                    "name": "Premier League",
                    "country": "England",
                    "season": 2026,
                },
                "teams": {
                    "home": {"id": number * 10, "name": f"Home {number}"},
                    "away": {"id": number * 10 + 1, "name": f"Away {number}"},
                },
                "goals": {"home": None, "away": None},
            }
        for day in sorted({self._day(row) for row in self.rows.values()}):
            acquired = min(
                datetime.fromisoformat(row["fixture"]["date"]) for row in self.rows.values()
            ) - timedelta(hours=1)
            first = self._response(day, acquired)
            snapshot = self.sync._record_response(f"fixtures-{day}", first)
            self.sync._store_fixtures(first.rows, snapshot, acquired)
        with connection.transaction():
            # Native ID, kickoff, season and orientation matching run for real; entity
            # admission has its own tests and is stubbed here.
            connection.execute(
                """CREATE OR REPLACE FUNCTION football.product_mapping_trusted(
                       kind text, mapping_key uuid, canonical_key uuid)
                   RETURNS boolean LANGUAGE sql STABLE AS 'SELECT true'"""
            )
            connection.execute("UPDATE football.product_fixtures SET identity_status='VERIFIED'")
        connection.commit()
        monkeypatch.setattr(self.client, "fixtures_for_date", self.fetch)

    @staticmethod
    def _day(row: dict[str, Any]) -> date:
        return datetime.fromisoformat(row["fixture"]["date"]).astimezone(UTC).date()

    def _response(self, day: date, fetched_at: datetime) -> ApiResponse:
        rows = tuple(json.loads(json.dumps(r)) for r in self.rows.values() if self._day(r) == day)
        return ApiResponse(
            "/fixtures", fetched_at, json.dumps({"response": rows}).encode(), rows, None
        )

    def fetch(self, day: date) -> ApiResponse:
        self.calls.append(day)
        if self.failures:
            raise self.failures.pop(0)
        return self._response(day, datetime.now(UTC))

    def finish(self, number: int, home: int, away: int, short: str = "FT") -> None:
        self.rows[number]["fixture"]["status"] = {"short": short}
        self.rows[number]["goals"] = {"home": home, "away": away}

    def fixture(self, number: int) -> UUID:
        row = self.connection.execute(
            """SELECT m.match_id FROM football.match_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id AND p.code='api_football'
               WHERE m.provider_match_id=%s AND m.valid_to IS NULL""",
            (str(number),),
        ).fetchone()
        self.connection.commit()
        assert row is not None
        return row[0]

    def run(self, **request: Any) -> dict[str, object]:
        return recover_api_football_results(
            self.sync,
            self.refresh,
            limit=request.get("limit", 4),
            day=request.get("day"),
            fixture_id=request.get("fixture_id"),
            window_days=request.get("window_days"),
            reserve=request.get("reserve"),
        )

    def state(self, number: int) -> tuple[Any, ...]:
        row = self.connection.execute(
            """SELECT outcome,purpose,attempts,last_checked_at,
                      CASE WHEN next_check_at='infinity' THEN NULL ELSE next_check_at END,
                      next_check_at='infinity'
               FROM football.product_result_recovery_state
               WHERE fixture_id=%s AND provider_code='api_football'""",
            (self.fixture(number),),
        ).fetchone()
        self.connection.commit()
        assert row is not None
        return tuple(row)

    def due_now(self, number: int) -> None:
        self.connection.execute(
            """UPDATE football.product_result_recovery_state SET next_check_at=now()
               WHERE fixture_id=%s""",
            (self.fixture(number),),
        )
        self.connection.commit()


OLD = datetime(2026, 10, 9, 23, 50, tzinfo=UTC)
# Outside API-Football's one-day window but inside the 14-day recovery horizon, for
# tests of retry scheduling. OLD is past both the horizon and the correction schedule.
RETRYING = (datetime.now(UTC) - timedelta(days=5)).replace(
    hour=23, minute=50, second=0, microsecond=0
)


@pytest.mark.parametrize(
    "boundary", ["after_selection", "after_replay", "during_pacing", "during_fetch"]
)
def test_recovery_does_not_use_superseded_kickoff(
    recovery_connection: psycopg.Connection[Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    boundary: str,
) -> None:
    connection = recovery_connection
    native = 841
    original = RETRYING
    revised = original + timedelta(days=1)
    world = ApiFootballWorld(connection, tmp_path, monkeypatch, {native: (original, "NS")})
    fixture = world.fixture(native)
    round_name = "Regular Season - 9"
    connection.execute(
        "UPDATE football.product_fixtures SET round_name=%s WHERE fixture_id=%s",
        (round_name, fixture),
    )
    identities = connection.execute(
        """SELECT f.competition_id,m.season_id,f.home_team_id,f.away_team_id,
                  s.id,s.manifest_sha256
             FROM football.product_fixtures f JOIN football.matches m ON m.id=f.fixture_id
             JOIN football.match_provider_mappings b
               ON b.match_id=f.fixture_id AND b.valid_to IS NULL
             JOIN football.providers p ON p.id=b.provider_id AND p.code='api_football'
             JOIN football.source_snapshots s ON s.id=b.source_snapshot_id
            WHERE f.fixture_id=%s""",
        (fixture,),
    ).fetchone()
    assert identities is not None
    connection.commit()
    case = dict(
        zip(
            (
                "competition_id",
                "season_id",
                "home_team_id",
                "away_team_id",
                "snapshot_id",
                "snapshot_sha256",
            ),
            map(str, identities),
            strict=True,
        )
    ) | {
        "fixture_id": str(fixture),
        "provider": "api_football",
        "native_id": str(native),
        "round_name": round_name,
        "prior_kickoff_at": original.isoformat(),
        "kickoff_at": revised.isoformat(),
        "official_source": "https://organizer.example/review",
        "official_source_sha256": "a" * 64,
        "official_timezone": "UTC",
        "official_local_kickoff": revised.replace(tzinfo=None).isoformat(timespec="minutes"),
    }

    reviewer_url = make_conninfo(os.environ["TEST_DATABASE_URL"], dbname=connection.info.dbname)

    def move_kickoff() -> None:
        with psycopg.connect(reviewer_url) as reviewer:
            assert correct_kickoffs(reviewer, [case], apply=True)[0]["status"] == "APPLIED"

    replayed: list[date] = []
    claim_date = result_recovery._claim_date
    replay_api_football = result_recovery._replay_api_football

    def claim(db: psycopg.Connection[Any], provider: str, day: date) -> datetime | None:
        lease = claim_date(db, provider, day)
        if boundary == "after_selection" and day == original.date():
            move_kickoff()
        return lease

    def replay(sync: ProductSync, day: date, ids: frozenset[str], counts: SyncCounts) -> None:
        replayed.append(day)
        replay_api_football(sync, day, ids, counts)
        if boundary == "after_replay" and day == original.date():
            move_kickoff()

    wait = world.refresh.pacer.wait

    def pace() -> None:
        wait()
        if boundary == "during_pacing" and replayed == [original.date()]:
            move_kickoff()

    def fetch(day: date) -> ApiResponse:
        response = world.fetch(day)
        if boundary == "during_fetch" and day == original.date():
            move_kickoff()
        return response

    monkeypatch.setattr(result_recovery, "_claim_date", claim)
    monkeypatch.setattr(result_recovery, "_replay_api_football", replay)
    monkeypatch.setattr(world.client, "fixtures_for_date", fetch)
    monkeypatch.setattr(world.refresh.pacer, "wait", pace)
    world.finish(native, 1, 0)
    world.run(day=original.date())
    assert replayed == ([] if boundary == "after_selection" else [original.date()])
    assert world.calls == ([original.date()] if boundary == "during_fetch" else [])
    assert connection.execute(
        "SELECT kickoff_at,status FROM football.product_fixtures WHERE fixture_id=%s", (fixture,)
    ).fetchone() == (revised, "SCHEDULED")
    assert connection.execute(
        "SELECT count(*) FROM football.product_result_recovery_state WHERE fixture_id=%s",
        (fixture,),
    ).fetchone() == (0,)
    assert connection.execute(
        """SELECT last_success_at FROM football.product_provider_refresh_state
           WHERE provider_code='api_football' AND resource_name=%s""",
        (f"result-recovery-{original.date()}",),
    ).fetchone() == (None,)
    connection.commit()

    world.rows[native]["fixture"]["date"] = revised.isoformat()
    assert world.run(day=revised.date())["recovered"] == 1
    assert world.calls[-1] == revised.date()
    assert world.state(native)[0] == "RECOVERED"


@pytest.mark.parametrize("boundary", ["during_pacing", "during_fetch"])
def test_same_kickoff_postponement_is_not_recorded_as_recovered(
    recovery_connection: psycopg.Connection[Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    boundary: str,
) -> None:
    connection = recovery_connection
    native = 842
    world = ApiFootballWorld(connection, tmp_path, monkeypatch, {native: (RETRYING, "NS")})
    fixture = world.fixture(native)
    connection.commit()
    writer_url = make_conninfo(os.environ["TEST_DATABASE_URL"], dbname=connection.info.dbname)

    def postpone() -> None:
        with psycopg.connect(writer_url) as writer:
            writer.execute(
                "UPDATE football.product_fixtures SET status='POSTPONED' WHERE fixture_id=%s",
                (fixture,),
            )

    wait = world.refresh.pacer.wait

    def pace() -> None:
        wait()
        if boundary == "during_pacing":
            postpone()

    def fetch(day: date) -> ApiResponse:
        response = world.fetch(day)
        if boundary == "during_fetch":
            postpone()
        return response

    monkeypatch.setattr(world.client, "fixtures_for_date", fetch)
    monkeypatch.setattr(world.refresh.pacer, "wait", pace)
    report = world.run(day=RETRYING.date())
    assert report["recovered"] == 0
    assert world.calls == ([RETRYING.date()] if boundary == "during_fetch" else [])
    assert connection.execute(
        """SELECT status,home_score,away_score FROM football.product_fixtures
           WHERE fixture_id=%s""",
        (fixture,),
    ).fetchone() == ("POSTPONED", None, None)
    assert connection.execute(
        "SELECT count(*) FROM football.product_result_recovery_state WHERE fixture_id=%s",
        (fixture,),
    ).fetchone() == (0,)
    connection.commit()


def test_dates_outside_the_provider_window_spend_no_request(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recent = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=5)
    world = ApiFootballWorld(
        recovery_connection, tmp_path, monkeypatch, {811: (RETRYING, "NS"), 812: (recent, "NS")}
    )
    world.finish(812, 1, 0)

    report = world.run(window_days=1)
    # Only the recent date is requested; the old one is deferred without a request.
    assert world.calls == [recent.date()]
    assert report["attempted_requests"] == 1 and report["recovered"] == 1
    outcome, _purpose, _attempts, _checked, following, _never = world.state(811)
    assert outcome == "PROVIDER_UNAVAILABLE"
    assert following > datetime.now(UTC) + timedelta(days=6)
    detail = recovery_connection.execute(
        "SELECT detail FROM football.product_result_recovery_state WHERE fixture_id=%s",
        (world.fixture(811),),
    ).fetchone()
    recovery_connection.commit()
    assert detail == ("OUTSIDE_PROVIDER_DATE_WINDOW",)
    # The deferral holds: a later automatic run does not select the old date again.
    assert world.run(window_days=1)["selected_dates"] == 0 and len(world.calls) == 1


def test_provider_plan_refusal_is_a_durable_scope_disposition(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = ApiFootballWorld(recovery_connection, tmp_path, monkeypatch, {821: (RETRYING, "NS")})
    refusal = (
        "API-Football rejected /fixtures: {'plan': 'Free plans do not have access to this "
        "date, try from 2026-11-13 to 2026-11-15.'}"
    )
    world.failures.append(
        ApiFootballError(refusal, capability_status=CapabilityStatus.PLAN_RESTRICTION)
    )
    report = world.run()  # no window prefilter: the provider's own refusal decides
    assert report["attempted_requests"] == 1 and report["failed"] == 0
    assert report["failure_reasons"] == {"OUTSIDE_PROVIDER_DATE_WINDOW": 1}
    outcome, _purpose, _attempts, checked, following, _never = world.state(821)
    assert outcome == "PROVIDER_UNAVAILABLE" and following - checked > timedelta(days=6)
    detail = recovery_connection.execute(
        "SELECT detail FROM football.product_result_recovery_state WHERE fixture_id=%s",
        (world.fixture(821),),
    ).fetchone()
    recovery_connection.commit()
    assert detail is not None and detail[0].startswith("OUTSIDE_PROVIDER_DATE_WINDOW: ")
    assert "Free plans do not have access" in detail[0]
    # Not retried hourly: the next automatic run spends no request.
    assert world.run()["selected_dates"] == 0 and len(world.calls) == 1


def test_postponed_fixture_has_no_result_recovery_obligation(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection = recovery_connection
    world = ApiFootballWorld(connection, tmp_path, monkeypatch, {842: (RETRYING, "PST")})
    fixture = world.fixture(842)
    assert connection.execute(
        "SELECT status FROM football.product_fixtures WHERE fixture_id=%s", (fixture,)
    ).fetchone() == ("POSTPONED",)
    case = results_page(connection, {})["items"][0]
    assert case["status"] == "AWAITING_RESCHEDULE" and not case["due"]
    assert recovery_coverage(connection)["candidates"] == 0
    assert world.run(fixture_id=fixture)["selected_dates"] == 0
    assert world.run(day=RETRYING.date())["selected_dates"] == 0
    assert world.run()["selected_dates"] == 0
    assert world.calls == []
    assert connection.execute(
        "SELECT count(*) FROM football.product_result_recovery_state WHERE fixture_id=%s",
        (fixture,),
    ).fetchone() == (0,)


def test_result_queue_reports_current_route_evidence(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection = recovery_connection
    world = ApiFootballWorld(connection, tmp_path, monkeypatch, {811: (RETRYING, "NS")})
    fixture = world.fixture(811)
    world.run(window_days=1)
    assert results_page(connection, {})["items"][0]["status"] == "PROVIDER_WINDOW_EXPIRED"

    connection.execute(
        """INSERT INTO football.providers(code,name,source_type)
           VALUES ('pitchapi','PitchAPI','http_api') ON CONFLICT (code) DO NOTHING"""
    )
    connection.execute(
        """WITH snapshot AS (
               INSERT INTO football.source_snapshots (
                   provider_id,source_identity,source_revision,acquired_at,manifest_path,
                   manifest_sha256,status)
               SELECT id,'fixtures-test','v1',now(),'test.json',repeat('b',64),'validated'
               FROM football.providers WHERE code='pitchapi'
               RETURNING id,provider_id
           )
           INSERT INTO football.match_provider_mappings (
               match_id,provider_id,provider_match_id,valid_from,first_seen_at,last_seen_at,
               mapping_method,mapping_confidence,source_snapshot_id)
           SELECT %s,provider_id,'m_Test001',now(),now(),now(),'explicit_crosswalk',1,id
           FROM snapshot""",
        (fixture,),
    )
    connection.execute(
        """INSERT INTO football.product_result_recovery_state
           (fixture_id,provider_code,purpose,outcome,first_checked_at,last_checked_at,next_check_at)
           VALUES (%s,'pitchapi','CORRECTION','VERIFIED_UNCHANGED',
                   now(),now(),now()+interval '1 day')""",
        (fixture,),
    )
    connection.commit()
    item = results_page(connection, {})["items"][0]
    assert item["status"] == "RECHECK_DUE"
    assert item["due"] and item["providers"] == ["api_football", "pitchapi"]
    assert set(item["detail"]) == {"api_football"}

    connection.execute(
        """UPDATE football.product_result_recovery_state
           SET purpose='RECOVERY',outcome='NOT_YET_PUBLISHED'
           WHERE fixture_id=%s AND provider_code='pitchapi'""",
        (fixture,),
    )
    assert results_page(connection, {})["items"][0]["status"] == "RESULT_NOT_PUBLISHED"

    connection.execute(
        "UPDATE football.product_fixtures SET status='POSTPONED' WHERE fixture_id=%s", (fixture,)
    )
    item = results_page(connection, {})["items"][0]
    assert item["status"] == "AWAITING_RESCHEDULE" and not item["due"]


def test_declined_retained_replay_names_a_rescheduled_kickoff(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    sync, _target, _provisional, snapshot, live, kickoff, acquired = (
        seed_reviewed_operational_fixture(recovery_connection, tmp_path)
    )
    recovery_connection.commit()
    moved = kickoff - timedelta(days=1)
    source = (
        live.provider_match_id, live.provider_competition_id, live.provider_home_team_id,
        live.provider_away_team_id, live.home_team_name, live.away_team_name, moved,
        "FINISHED", "FT", 3, 2, None, None, None, None, acquired,
        live.provider_competition_name, snapshot, "REGULATION_90",
    )  # fmt: skip
    reason = _explain_declined_replay(sync, source)
    assert reason.startswith("PROVIDER_KICKOFF_MOVED ")
    assert f"-> {moved:%Y-%m-%dT%H:%MZ}" in reason and "identity review" in reason


def test_recovery_leaves_the_live_sync_reserve_untouched(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = ApiFootballWorld(recovery_connection, tmp_path, monkeypatch, {831: (OLD, "NS")})
    recovery_connection.execute(
        """INSERT INTO football.provider_request_budgets
           (provider_code,window_date,requests_used,remaining_requests)
           VALUES('api_football',(statement_timestamp() AT TIME ZONE 'UTC')::date,50,50)
           ON CONFLICT (provider_code,window_date) DO UPDATE SET remaining_requests=50"""
    )
    recovery_connection.commit()
    report = world.run(reserve=50)
    assert world.calls == [] and report["attempted_requests"] == 0 and report["failed"] == 0
    assert report["failure_reasons"] == {"API_FOOTBALL_LIVE_RESERVE": 1}
    outcome, _purpose, _attempts, _checked, following, _never = world.state(831)
    assert outcome == "PROVIDER_RATE_LIMITED"
    assert following.date() == datetime.now(UTC).date() + timedelta(days=1)
    # Above the reserve the request goes ahead.
    world.due_now(831)
    world.run(reserve=10)
    assert world.calls == [OLD.date()]


def test_a_later_run_during_the_reserve_hold_defers_without_failing(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    later = OLD + timedelta(days=1)
    world = ApiFootballWorld(
        recovery_connection, tmp_path, monkeypatch, {841: (OLD, "NS"), 842: (later, "NS")}
    )
    recovery_connection.execute(
        """INSERT INTO football.provider_request_budgets
           (provider_code,window_date,requests_used,remaining_requests)
           VALUES('api_football',(statement_timestamp() AT TIME ZONE 'UTC')::date,50,50)
           ON CONFLICT (provider_code,window_date) DO UPDATE SET remaining_requests=50"""
    )
    recovery_connection.commit()
    first = world.run(reserve=50)
    assert first["failed"] == 0 and first["failure_reasons"] == {"API_FOOTBALL_LIVE_RESERVE": 1}
    assert first["deferred_until"] is not None
    # Both dates record the hold in the same run, so the next scheduled run owes
    # nothing until the hold ends and neither fails nor requests.
    tomorrow = datetime.now(UTC).date() + timedelta(days=1)
    for number in (841, 842):
        outcome, _purpose, _attempts, _checked, following, _never = world.state(number)
        assert outcome == "PROVIDER_RATE_LIMITED" and following.date() == tomorrow
    second = world.run(reserve=50)
    assert world.calls == [] and second["attempted_requests"] == 0
    assert second["failed"] == 0 and second["status"] == "COMPLETED"
    assert second["selected_dates"] == 0


def test_a_provider_cooldown_still_fails_the_run(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    later = OLD + timedelta(days=1)
    world = ApiFootballWorld(
        recovery_connection, tmp_path, monkeypatch, {851: (OLD, "NS"), 852: (later, "NS")}
    )
    # The provider deferred an earlier request for 851; 852 is still due.
    recovery_connection.execute(
        """INSERT INTO football.product_result_recovery_state
           (fixture_id,provider_code,purpose,outcome,attempts,first_checked_at,
            last_checked_at,next_check_at,detail)
           VALUES(%s,'api_football','RECOVERY','PROVIDER_RATE_LIMITED',1,
                  clock_timestamp(),clock_timestamp(),clock_timestamp()+interval '1 hour',
                  'PROVIDER_COOLDOWN')""",
        (world.fixture(851),),
    )
    recovery_connection.commit()
    report = world.run()
    assert world.calls == [] and report["failed"] == 1
    assert report["failure_reasons"] == {"PROVIDER_COOLDOWN": 1}


def test_a_held_provider_still_replays_evidence_and_classifies_every_date(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hold suppresses requests only (15 November: a held API-Football reselected the
    same eight dates every run, and 90 verified fixtures were never checked)."""
    recent = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=5)
    retained = RETRYING + timedelta(days=1)
    world = ApiFootballWorld(
        recovery_connection,
        tmp_path,
        monkeypatch,
        {861: (recent, "NS"), 862: (RETRYING, "NS"), 863: (retained, "NS")},
    )
    world.finish(863, 2, 2)
    world.sync._record_response(
        f"fixtures-{retained.date()}",
        world._response(retained.date(), retained + timedelta(hours=3)),
    )
    recovery_connection.execute(
        """INSERT INTO football.provider_request_budgets
           (provider_code,window_date,requests_used,remaining_requests)
           VALUES('api_football',(statement_timestamp() AT TIME ZONE 'UTC')::date,50,50)
           ON CONFLICT (provider_code,window_date) DO UPDATE SET remaining_requests=50"""
    )
    recovery_connection.commit()

    first = world.run(reserve=50, window_days=1)
    assert world.calls == [] and first["failed"] == 0
    assert first["failure_reasons"] == {"API_FOOTBALL_LIVE_RESERVE": 1}
    assert world.state(861)[0] == "PROVIDER_RATE_LIMITED"
    assert world.state(862)[0] == "PROVIDER_UNAVAILABLE"  # outside the window, no request
    assert world.state(863)[0] == "RECOVERED"  # retained evidence needs no request

    # A later run during the same hold finds the recorded hold and owes nothing new.
    world.due_now(862)
    second = world.run(reserve=50, window_days=1)
    assert world.calls == [] and second["failed"] == 0 and second["selected_dates"] == 1
    assert world.state(862)[0] == "PROVIDER_UNAVAILABLE"
    assert world.state(861)[0] == "PROVIDER_RATE_LIMITED"


def test_a_provider_cooldown_holds_requests_but_not_retained_evidence(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    later = OLD + timedelta(days=1)
    world = ApiFootballWorld(
        recovery_connection, tmp_path, monkeypatch, {871: (OLD, "NS"), 872: (later, "NS")}
    )
    world.finish(872, 0, 1)
    world.sync._record_response(
        f"fixtures-{later.date()}", world._response(later.date(), later + timedelta(hours=3))
    )
    recovery_connection.execute(
        """INSERT INTO football.product_result_recovery_state
           (fixture_id,provider_code,purpose,outcome,attempts,first_checked_at,
            last_checked_at,next_check_at,detail)
           VALUES(%s,'api_football','RECOVERY','PROVIDER_RATE_LIMITED',1,
                  clock_timestamp(),clock_timestamp(),clock_timestamp()+interval '1 hour',
                  'PROVIDER_COOLDOWN')""",
        (world.fixture(871),),
    )
    recovery_connection.commit()
    report = world.run()
    assert world.calls == [] and report["failed"] == 1 and report["recovered"] == 1
    assert report["failure_reasons"] == {"PROVIDER_COOLDOWN": 1}
    assert world.state(872)[0] == "RECOVERED"


def test_an_expiring_date_gets_one_request_from_the_reserve(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """15 November: bulk work spent the day's quota and yesterday's late results
    expired unread. The last in-window chance may use the reserve once."""
    import football.product.result_recovery as recovery

    monkeypatch.setattr(recovery, "LAST_CHANCE", timedelta(hours=25))  # always the final hours
    yesterday = datetime.combine(
        datetime.now(UTC).date() - timedelta(days=1), datetime.min.time(), UTC
    )
    today = yesterday + timedelta(days=1)
    world = ApiFootballWorld(
        recovery_connection,
        tmp_path,
        monkeypatch,
        {891: (yesterday + timedelta(hours=1), "NS"), 892: (today, "NS")},
    )
    world.finish(891, 3, 1)
    recovery_connection.execute(
        """INSERT INTO football.provider_request_budgets
           (provider_code,window_date,requests_used,remaining_requests)
           VALUES('api_football',(statement_timestamp() AT TIME ZONE 'UTC')::date,50,50)
           ON CONFLICT (provider_code,window_date) DO UPDATE SET remaining_requests=50"""
    )
    recovery_connection.commit()
    first = world.run(reserve=50, window_days=1)
    # Only the expiring date is requested; today's date stays within the reserve hold.
    assert world.calls == [yesterday.date()] and world.state(891)[0] == "RECOVERED"
    assert first["failed"] == 0
    # One request per date: a later run in the same final hours is held again.
    world.due_now(892)
    world.rows[892]["fixture"]["date"] = (yesterday + timedelta(hours=2)).isoformat()
    recovery_connection.execute(
        "UPDATE football.product_fixtures SET kickoff_at=%s WHERE fixture_id=%s",
        (yesterday + timedelta(hours=2), world.fixture(892)),
    )
    recovery_connection.commit()
    world.run(reserve=50, window_days=1)
    assert world.calls == [yesterday.date()]
    assert world.state(892)[0] == "PROVIDER_RATE_LIMITED"


def test_a_reserve_hold_on_an_expiring_date_wakes_for_its_last_chance(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """16 November: 70 held fixtures of 15 November were rechecked at midnight, after
    the date left the window, so the last-chance request was never claimed."""
    import football.product.result_recovery as recovery

    now = datetime.now(UTC)
    end_of_day = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), UTC)
    # The final hours start halfway between now and midnight, in the future.
    monkeypatch.setattr(recovery, "LAST_CHANCE", (end_of_day - now) / 2)
    yesterday = datetime.combine(now.date() - timedelta(days=1), datetime.min.time(), UTC)
    world = ApiFootballWorld(
        recovery_connection, tmp_path, monkeypatch, {895: (yesterday + timedelta(hours=1), "NS")}
    )
    recovery_connection.execute(
        """INSERT INTO football.provider_request_budgets
           (provider_code,window_date,requests_used,remaining_requests)
           VALUES('api_football',(statement_timestamp() AT TIME ZONE 'UTC')::date,50,50)
           ON CONFLICT (provider_code,window_date) DO UPDATE SET remaining_requests=50"""
    )
    recovery_connection.commit()
    world.run(reserve=50, window_days=1)
    assert world.calls == []
    outcome, _purpose, _attempts, _checked, following, _never = world.state(895)
    assert outcome == "PROVIDER_RATE_LIMITED"
    assert abs(following - (end_of_day - recovery.LAST_CHANCE)) < timedelta(seconds=5)


def test_a_new_identity_decision_wakes_an_identity_blocked_fixture(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = ApiFootballWorld(recovery_connection, tmp_path, monkeypatch, {881: (OLD, "NS")})
    fixture = world.fixture(881)
    recovery_connection.execute(
        """INSERT INTO football.product_result_recovery_state
           (fixture_id,provider_code,purpose,outcome,attempts,first_checked_at,
            last_checked_at,next_check_at)
           VALUES(%s,'api_football','RECOVERY','IDENTITY_UNRESOLVED',1,
                  clock_timestamp(),clock_timestamp(),clock_timestamp()+interval '7 days')""",
        (fixture,),
    )
    recovery_connection.commit()

    def due() -> list[UUID]:
        return [
            item.fixture_id
            for item in due_fixtures(recovery_connection, "api_football", RecoveryRequest(4))
        ]

    assert due() == []
    # A duplicate resolution naming the fixture as representative, recorded after
    # the last check, makes it due without waiting out the 7-day recheck.
    recovery_connection.execute(
        """INSERT INTO football.fixture_identity_resolutions
           (canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
            resolution_status,resolution_reason,evidence_json,evidence_sha256,
            resolution_version,created_at)
           VALUES(%s,%s,%s,'UNIQUE','test','{}',repeat('0',64),'test',clock_timestamp())""",
        (fixture, fixture, fixture),
    )
    recovery_connection.commit()
    assert due() == [fixture]


def _unmapped_retained_final(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> tuple[OperationalProviderSync, UUID, Any]:
    """A verified candidate whose provider mapping is gone but final evidence is retained."""
    sync, target, _provisional, snapshot, live, kickoff, acquired = (
        seed_reviewed_operational_fixture(connection, tmp_path)
    )
    connection.execute(
        """UPDATE football.match_provider_mappings m SET valid_to=clock_timestamp()
           FROM football.providers p WHERE p.id=m.provider_id AND p.code='pitchapi'
             AND m.provider_match_id=%s AND m.valid_to IS NULL""",
        (live.provider_match_id,),
    )
    connection.execute(
        "UPDATE football.product_fixtures SET identity_status='VERIFIED' WHERE fixture_id=%s",
        (target,),
    )
    finished = replace(
        live,
        status="FINISHED",
        provider_status="Full Time",
        home_score=2,
        away_score=1,
        minute=90,
        period="FULL_TIME",
        source_updated_at=acquired + timedelta(minutes=1),
        observed_at=acquired + timedelta(minutes=2),
        result_score_basis="REGULATION_90",
    )
    assert sync._store_observation(finished, snapshot, None)
    connection.commit()
    assert kickoff < datetime.now(UTC)
    return sync, target, live


def _empty_pitchapi_date(day: date) -> PitchApiResponse:
    raw = json.dumps({"matches": []}).encode()
    return PitchApiResponse(
        f"/v1/date/{day}", datetime.now(UTC), hashlib.sha256(raw).hexdigest(), raw, {}
    )


def test_trusted_retained_evidence_recovers_a_fixture_without_a_provider_mapping(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    sync, target, live = _unmapped_retained_final(recovery_connection, tmp_path)
    discovered = discover_unmapped_fixtures(
        recovery_connection, "pitchapi", RecoveryRequest(4), sync.kickoff_tolerance
    )
    assert [(f.fixture_id, f.provider_match_id) for f in discovered] == [
        (target, live.provider_match_id)
    ]

    report = recover_provider_results(
        sync, _empty_pitchapi_date, normalize_pitchapi_matches, limit=4
    )
    assert report["recovered"] == 1 and report["outcomes"] == {"RECOVERED": 1}
    assert recovery_connection.execute(
        "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (target,),
    ).fetchone() == ("FINISHED", 2, 1)
    # The resolver, not recovery, recorded the mapping and its decision.
    mapping = recovery_connection.execute(
        """SELECT m.mapping_method FROM football.match_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code='pitchapi'
           WHERE m.provider_match_id=%s AND m.match_id=%s AND m.valid_to IS NULL""",
        (live.provider_match_id, target),
    ).fetchone()
    assert mapping == ("explicit_crosswalk",)
    recovery_connection.commit()
    # Mapped now: discovery offers it no more, and a rerun is idempotent.
    assert (
        discover_unmapped_fixtures(
            recovery_connection, "pitchapi", RecoveryRequest(4), sync.kickoff_tolerance
        )
        == []
    )


@pytest.mark.parametrize(
    ("provider", "expected_candidate"), [("pitchapi", False), ("openfootball", True)]
)
def test_existing_native_link_only_blocks_discovery_for_its_provider(
    recovery_connection: psycopg.Connection[Any],
    tmp_path: Path,
    provider: str,
    expected_candidate: bool,
) -> None:
    sync, target, live = _unmapped_retained_final(recovery_connection, tmp_path)
    twin = recovery_connection.execute(
        """SELECT m.match_id FROM football.match_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code='pitchapi'
           WHERE m.provider_match_id=%s AND m.match_id<>%s LIMIT 1""",
        (live.provider_match_id, target),
    ).fetchone()
    assert twin is not None
    # Match IDs are scoped to their provider even when the native strings coincide.
    mapping = recovery_connection.execute(
        """INSERT INTO football.match_provider_mappings (
               match_id,provider_id,provider_match_id,valid_from,first_seen_at,last_seen_at,
               mapping_method,mapping_confidence,source_snapshot_id)
           SELECT %s,m.provider_id,%s,clock_timestamp(),clock_timestamp(),
                  clock_timestamp(),'explicit_crosswalk',1,m.source_snapshot_id
           FROM football.match_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id AND p.code=%s
           WHERE m.match_id=%s""",
        (twin[0], live.provider_match_id, provider, target),
    )
    assert mapping.rowcount == 1
    recovery_connection.commit()
    discovered = discover_unmapped_fixtures(
        recovery_connection, "pitchapi", RecoveryRequest(4), sync.kickoff_tolerance
    )
    assert [(f.fixture_id, f.provider_match_id) for f in discovered] == (
        [(target, live.provider_match_id)] if expected_candidate else []
    )


def test_final_bound_to_a_stale_provisional_copy_is_recovered_once(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    """Dobrudzha vs Etar: the retained 2-2 reaches the verified fixture by replay."""
    fotmob, provisional, survivor, _, _, _, revised, _ = seed_stale_provisional_link(
        recovery_connection, tmp_path
    )
    final, snapshot = fotmob_final(fotmob, revised, revised + timedelta(hours=2), (2, 2))
    assert fotmob._store_observation(final, snapshot, None)
    recovery_connection.commit()
    discovered = discover_unmapped_fixtures(
        recovery_connection, "fotmob", RecoveryRequest(4), fotmob.kickoff_tolerance
    )
    assert [(f.fixture_id, f.provider_match_id) for f in discovered] == [(survivor, "5874272")]

    def no_request(_day: date) -> Any:
        raise AssertionError("retained evidence suffices; no provider request")

    report = recover_provider_results(fotmob, no_request, normalize_pitchapi_matches, limit=4)

    assert report["recovered"] == 1, report
    assert recovery_connection.execute(
        "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (survivor,),
    ).fetchone() == ("FINISHED", 2, 2)
    assert recovery_connection.execute(
        """SELECT representative_fixture_id FROM football.fixture_identity_resolutions
           WHERE member_fixture_id=%s AND active""",
        (provisional,),
    ).fetchone() == (survivor,)
    recovery_connection.commit()
    assert (
        discover_unmapped_fixtures(
            recovery_connection, "fotmob", RecoveryRequest(4), fotmob.kickoff_tolerance
        )
        == []
    )


def test_untrusted_provider_entities_are_never_discovered(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    sync, target, _live = _unmapped_retained_final(recovery_connection, tmp_path)
    before = recovery_connection.execute(
        "SELECT to_jsonb(f) FROM football.product_fixtures f WHERE fixture_id=%s", (target,)
    ).fetchone()
    recovery_connection.execute(
        """CREATE OR REPLACE FUNCTION football.product_mapping_trusted(
               kind text, mapping_key uuid, canonical_key uuid)
           RETURNS boolean LANGUAGE sql STABLE AS 'SELECT false'"""
    )
    recovery_connection.commit()
    assert (
        discover_unmapped_fixtures(
            recovery_connection, "pitchapi", RecoveryRequest(4), sync.kickoff_tolerance
        )
        == []
    )
    report = recover_provider_results(
        sync, _empty_pitchapi_date, normalize_pitchapi_matches, limit=4
    )
    assert report["recovered"] == 0
    assert (
        recovery_connection.execute(
            "SELECT to_jsonb(f) FROM football.product_fixtures f WHERE fixture_id=%s", (target,)
        ).fetchone()
        == before
    )


def test_manual_requests_bypass_internal_schedule_and_report_outcomes(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = ApiFootballWorld(recovery_connection, tmp_path, monkeypatch, {802: (RETRYING, "NS")})
    fixture = world.fixture(802)

    first = world.run()
    assert first["outcomes"] == {"NOT_YET_PUBLISHED": 1} and first["recovered"] == 0
    assert first["successful_requests"] == 1 and world.calls == [RETRYING.date()]
    outcome, _purpose, _attempts, _checked, following, _never = world.state(802)
    assert outcome == "NOT_YET_PUBLISHED" and following > datetime.now(UTC)
    # Ordinary schedule: an immediate automatic run selects nothing.
    assert world.run()["selected_dates"] == 0 and len(world.calls) == 1

    # An operator's date request is not blocked by the background check.
    by_date = world.run(day=RETRYING.date())
    assert by_date["outcomes"] == {"NOT_YET_PUBLISHED": 1} and len(world.calls) == 2
    assert world.state(802)[2] == 2  # same outcome, second attempt
    summary = summarize_recovery(
        recovery_connection, RecoveryRequest(4, RETRYING.date()), {"api_football": by_date}, {}
    )
    assert summary["status"] == "COMPLETED" and summary["recovered"] == 0

    unresolved = world.run(fixture_id=fixture)
    assert unresolved["fixtures"] == {str(fixture): "NOT_YET_PUBLISHED"}
    summary = summarize_recovery(
        recovery_connection,
        RecoveryRequest(4, None, fixture),
        {"api_football": unresolved},
        {},
    )
    # A successful request without a recovered result is not reported as success.
    assert summary["status"] == "COMPLETED_UNRESOLVED"
    assert summary["request_outcome"] == "NOT_YET_PUBLISHED"

    world.finish(802, 2, 0)
    recovered = world.run(fixture_id=fixture)
    assert recovered["fixtures"] == {str(fixture): "RECOVERED"} and len(world.calls) == 4
    assert recovered["recovered"] == 1 and recovered["history_inserted"] == 1
    summary = summarize_recovery(
        recovery_connection, RecoveryRequest(4, None, fixture), {"api_football": recovered}, {}
    )
    assert (summary["status"], summary["request_outcome"]) == ("COMPLETED", "RECOVERED")
    # A recovered result moves to the correction schedule: its next check is the
    # 7-day offset from kickoff, so an immediate automatic run downloads nothing.
    state = world.state(802)
    assert state[1] == "CORRECTION" and state[4] == RETRYING + timedelta(days=7)
    assert world.run()["selected_dates"] == 0 and len(world.calls) == 4

    missing = uuid4()
    summary = summarize_recovery(
        recovery_connection,
        RecoveryRequest(4, None, missing),
        {"api_football": world.run(fixture_id=missing)},
        {},
    )
    assert (summary["status"], summary["request_outcome"]) == (
        "COMPLETED_UNRESOLVED",
        "FIXTURE_NOT_FOUND",
    )
    assert len(world.calls) == 4


def test_newly_eligible_fixture_is_not_suppressed_by_checked_date_or_midnight(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    late = RETRYING - timedelta(hours=2)
    after_midnight = RETRYING + timedelta(minutes=20)  # next UTC date
    world = ApiFootballWorld(
        recovery_connection,
        tmp_path,
        monkeypatch,
        {802: (RETRYING, "NS"), 803: (late, "CANC"), 804: (after_midnight, "NS")},
    )
    first = world.run()
    # One shared request per UTC date; the cancelled fixture is not a candidate.
    assert sorted(world.calls) == [RETRYING.date(), after_midnight.date()]
    assert first["outcomes"] == {"NOT_YET_PUBLISHED": 2}
    checked = world.state(802)

    # The cancelled fixture is reinstated and now has a published result.
    recovery_connection.execute(
        "UPDATE football.product_fixtures SET status='SCHEDULED' WHERE fixture_id=%s",
        (world.fixture(803),),
    )
    recovery_connection.commit()
    world.finish(803, 1, 1)
    second = world.run()
    assert world.calls[2:] == [RETRYING.date()]
    assert second["outcomes"] == {"RECOVERED": 1}
    assert recovery_connection.execute(
        "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (world.fixture(803),),
    ).fetchone() == ("FINISHED", 1, 1)
    # The earlier check on that date was neither repeated nor rewritten.
    assert world.state(802) == checked


def test_provider_outage_does_not_block_later_dates_and_recovers(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = OLD - timedelta(days=3)
    world = ApiFootballWorld(
        recovery_connection, tmp_path, monkeypatch, {802: (OLD, "NS"), 805: (other, "NS")}
    )
    world.finish(805, 0, 1)
    world.failures.append(ApiFootballError("upstream 503"))
    result = world.run()
    assert len(world.calls) == 2
    assert result["outcomes"] == {"PROVIDER_UNAVAILABLE": 1, "RECOVERED": 1}
    assert result["failure_reasons"] == {"PROVIDER_REQUEST_FAILED": 1}
    outcome, _purpose, attempts, checked, following, _never = world.state(802)
    assert (outcome, attempts) == ("PROVIDER_UNAVAILABLE", 1)
    assert following - checked == timedelta(minutes=5)
    world.due_now(802)
    world.finish(802, 3, 2)
    assert world.run()["outcomes"] == {"RECOVERED": 1}


def test_autonomous_correction_discovery_is_bounded_and_keeps_history(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kickoff = (datetime.now(UTC) - timedelta(days=3)).replace(second=0, microsecond=0)
    world = ApiFootballWorld(recovery_connection, tmp_path, monkeypatch, {802: (kickoff, "NS")})
    fixture = world.fixture(802)
    world.finish(802, 2, 0)
    assert world.run()["outcomes"] == {"RECOVERED": 1}
    state = world.state(802)
    assert state[1] == "CORRECTION" and state[4] == kickoff + timedelta(days=7)
    assert world.run()["selected_dates"] == 0 and len(world.calls) == 1

    # The scheduled verification finds a provider correction without an operator.
    cutoff = recovery_connection.execute("SELECT clock_timestamp()").fetchone()[0]
    recovery_connection.commit()
    world.due_now(802)
    world.finish(802, 2, 2)
    corrected = world.run()
    assert corrected["outcomes"] == {"CORRECTED": 1} and corrected["corrected"] == 1
    assert recovery_connection.execute(
        """SELECT home_goals,away_goals,decided_at<=%s
           FROM football.product_match_history_decisions
           WHERE fixture_id=%s ORDER BY decided_at,decision_id""",
        (cutoff, fixture),
    ).fetchall() == [(2, 0, True), (2, 2, False)]
    assert world.state(802)[4] == kickoff + timedelta(days=7)

    world.due_now(802)
    assert world.run()["outcomes"] == {"VERIFIED_UNCHANGED": 1}
    assert len(world.calls) == 3


def test_failed_correction_fetch_cannot_confirm_an_existing_final(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = ApiFootballWorld(recovery_connection, tmp_path, monkeypatch, {803: (OLD, "NS")})
    fixture = world.fixture(803)
    world.finish(803, 1, 0)
    assert world.run(fixture_id=fixture)["outcomes"] == {"RECOVERED": 1}
    world.failures.append(ApiFootballError("provider temporarily unavailable"))

    failed = world.run(fixture_id=fixture)

    assert failed["outcomes"] == {"PROVIDER_UNAVAILABLE": 1}
    assert failed["attempted_requests"] == 1
    assert failed["verified_unchanged"] == 0
    assert world.state(803)[:2] == ("PROVIDER_UNAVAILABLE", "CORRECTION")
    assert recovery_connection.execute(
        """SELECT status,home_score,away_score,result_score_basis
           FROM football.product_fixtures WHERE fixture_id=%s""",
        (fixture,),
    ).fetchone() == ("FINISHED", 1, 0, "REGULATION_90")
    assert recovery_connection.execute(
        """SELECT home_goals,away_goals
           FROM football.product_match_history_decisions WHERE fixture_id=%s""",
        (fixture,),
    ).fetchall() == [(1, 0)]
    recovery_connection.commit()

    assert world.run(fixture_id=fixture)["outcomes"] == {"VERIFIED_UNCHANGED": 1}


def test_correction_after_the_schedule_is_reingested_by_a_targeted_request(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Past the 28-day schedule, automatic runs stop; targeted checks still correct.

    This is the P09 handoff: broad historical correction discovery selects fixtures or
    dates and submits them through the same request, without new architecture.
    """
    kickoff = (datetime.now(UTC) - timedelta(days=120)).replace(second=0, microsecond=0)
    world = ApiFootballWorld(recovery_connection, tmp_path, monkeypatch, {803: (kickoff, "NS")})
    fixture = world.fixture(803)
    world.finish(803, 1, 0)
    assert world.run()["outcomes"] == {"RECOVERED": 1}
    assert world.state(803)[5]  # No further scheduled check for a 120-day-old result.

    world.finish(803, 1, 1)
    assert world.run()["selected_dates"] == 0 and len(world.calls) == 1

    corrected = world.run(fixture_id=fixture)
    assert corrected["outcomes"] == {"CORRECTED": 1} and corrected["corrected"] == 1
    assert recovery_connection.execute(
        """SELECT home_goals,away_goals FROM football.product_match_history_decisions
           WHERE fixture_id=%s ORDER BY decided_at,decision_id""",
        (fixture,),
    ).fetchall() == [(1, 0), (1, 1)]
    assert world.run(day=kickoff.astimezone(UTC).date())["outcomes"] == {"VERIFIED_UNCHANGED": 1}
    assert world.state(803)[5] and len(world.calls) == 3


def test_retained_evidence_recovers_without_a_provider_request(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    connection = recovery_connection
    sync, fixture, _provisional, snapshot, live, kickoff, acquired = (
        seed_reviewed_operational_fixture(connection, tmp_path)
    )
    # Eligibility compares the observation to PostgreSQL's statement clock.
    checked = connection.execute("SELECT clock_timestamp()").fetchone()[0]
    connection.execute(
        """INSERT INTO football.product_result_recovery_state
           (fixture_id,provider_code,purpose,outcome,first_checked_at,last_checked_at,next_check_at)
           VALUES (%s,'pitchapi','RECOVERY','NOT_RETURNED',%s,%s,%s)""",
        (fixture, checked, checked, checked + timedelta(days=7)),
    )
    connection.commit()
    request = RecoveryRequest(2)
    assert fixture not in {
        item.fixture_id for item in due_fixtures(connection, "pitchapi", request)
    }

    final = replace(
        live,
        status="FINISHED",
        provider_status="finished",
        home_score=0,
        away_score=0,
        minute=None,
        period=None,
        source_updated_at=kickoff + timedelta(hours=2),
        observed_at=connection.execute("SELECT clock_timestamp()").fetchone()[0],
        result_score_basis="REGULATION_90",
    )
    # Evidence captured before the identity was trusted, never reconciled.
    with connection.transaction():
        assert sync._store_observation(final, snapshot, None)
    connection.commit()

    def fetch(day: object) -> PitchApiResponse:
        raise AssertionError("retained evidence must not trigger a provider request")

    assert fixture in {item.fixture_id for item in due_fixtures(connection, "pitchapi", request)}
    result = recover_provider_results(sync, fetch, normalize_pitchapi_matches, limit=2)
    assert result["attempted_requests"] == 0
    assert result["outcomes"] == {"RECOVERED": 1}
    assert result["stored_observations_reconciled"] == 1
    assert connection.execute(
        """SELECT status,home_score,away_score,result_score_basis
           FROM football.product_fixtures WHERE fixture_id=%s""",
        (fixture,),
    ).fetchone() == ("FINISHED", 0, 0, "REGULATION_90")
    original = connection.execute(
        """SELECT o.observed_at,s.acquired_at FROM football.product_provider_fixture_observations o
           JOIN football.source_snapshots s ON s.id=o.source_snapshot_id
           WHERE o.provider_code='pitchapi' AND o.canonical_status='FINISHED'"""
    ).fetchall()
    # Reconciliation may attach a copy, but never rewrites acquisition or revision time.
    assert set(original) == {(final.observed_at, acquired)}
    connection.commit()

    # Idempotent: replaying the same evidence again changes nothing.
    before = connection.execute(
        "SELECT count(*) FROM football.product_provider_fixture_observations"
    ).fetchone()
    from football.product.operational_support import SyncCounts
    from football.product.result_recovery import _replay_retained

    _replay_retained(sync, [live.provider_match_id], SyncCounts())
    assert (
        connection.execute(
            "SELECT count(*) FROM football.product_provider_fixture_observations"
        ).fetchone()
        == before
    )


def test_lease_coordinates_duplicate_requests_and_expires_after_restart(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = ApiFootballWorld(recovery_connection, tmp_path, monkeypatch, {802: (OLD, "NS")})
    fixture = world.fixture(802)
    world.finish(802, 1, 0)
    # A concurrent worker (or one that crashed) holds the date lease.
    recovery_connection.execute(
        """INSERT INTO football.product_provider_refresh_state
           (provider_code,resource_name,last_attempt_at,next_attempt_at)
           VALUES ('api_football',%s,now(),now()+interval '15 minutes')""",
        (f"result-recovery-{OLD.date()}",),
    )
    recovery_connection.commit()
    held = world.run(fixture_id=fixture)
    assert held["fixtures"] == {str(fixture): "IN_PROGRESS"} and held["coordinated"] == 1
    assert world.calls == []
    # The lease expires; the next request completes the work exactly once.
    recovery_connection.execute(
        "UPDATE football.product_provider_refresh_state SET next_attempt_at=now()"
    )
    recovery_connection.commit()
    assert world.run(fixture_id=fixture)["fixtures"] == {str(fixture): "RECOVERED"}
    assert world.run(fixture_id=fixture)["fixtures"] == {str(fixture): "VERIFIED_UNCHANGED"}
    assert len(world.calls) == 2
    assert recovery_connection.execute(
        "SELECT count(*) FROM football.product_team_match_history WHERE fixture_id=%s",
        (fixture,),
    ).fetchone() == (1,)


def test_api_football_retained_response_recovers_without_a_request(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = ApiFootballWorld(recovery_connection, tmp_path, monkeypatch, {802: (OLD, "NS")})
    fixture = world.fixture(802)
    # A later dated response was retained but never reached the result owners.
    world.finish(802, 1, 2)
    acquired = OLD + timedelta(hours=3)
    world.sync._record_response(f"fixtures-{OLD.date()}", world._response(OLD.date(), acquired))
    recovery_connection.commit()
    world.failures.append(AssertionError("retained evidence must not trigger a request"))

    result = world.run()
    assert result["attempted_requests"] == 0 and world.calls == []
    assert result["outcomes"] == {"RECOVERED": 1} and result["history_inserted"] == 1
    assert recovery_connection.execute(
        """SELECT f.status,f.home_score,f.away_score,h.source_snapshot_id IS NOT NULL,
                  s.acquired_at
           FROM football.product_fixtures f
           JOIN football.product_team_match_history h ON h.fixture_id=f.fixture_id
           JOIN football.source_snapshots s ON s.id=h.source_snapshot_id
           WHERE f.fixture_id=%s""",
        (fixture,),
    ).fetchone() == ("FINISHED", 1, 2, True, acquired)
    # Replaying the same retained response again changes nothing.
    world.due_now(802)
    world.failures.clear()
    again = world.run(fixture_id=fixture)
    assert again["fixtures"] == {str(fixture): "VERIFIED_UNCHANGED"}
    assert recovery_connection.execute(
        "SELECT count(*) FROM football.product_match_history_decisions WHERE fixture_id=%s",
        (fixture,),
    ).fetchone() == (1,)


def test_recovery_stops_at_the_horizon_and_wakes_for_new_evidence(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fixture stuck LIVE past the horizon becomes unavailable, never scored."""
    stale = (datetime.now(UTC) - timedelta(days=15)).replace(minute=0, second=0, microsecond=0)
    world = ApiFootballWorld(recovery_connection, tmp_path, monkeypatch, {891: (stale, "2H")})
    fixture = world.fixture(891)
    before = recovery_connection.execute(
        "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (fixture,),
    ).fetchone()
    recovery_connection.commit()

    class AheadApplicationClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return super().now(tz) + timedelta(minutes=1)

    # The recovery process and database can run on different machines. The
    # database must order a subsequent identity write after the recorded check.
    monkeypatch.setattr(result_recovery, "datetime", AheadApplicationClock)
    report = world.run(window_days=1)
    # Outside the provider window: no request, and the date refusal is final.
    assert world.calls == [] and report["unavailable"] == 1 and report["failed"] == 0
    outcome, purpose, _attempts, _checked, _following, never = world.state(891)
    assert (outcome, purpose, never) == ("RESULT_UNAVAILABLE", "RECOVERY", True)
    detail = recovery_connection.execute(
        "SELECT detail FROM football.product_result_recovery_state WHERE fixture_id=%s",
        (fixture,),
    ).fetchone()
    assert detail is not None and detail[0].startswith(
        "PROVIDER_UNAVAILABLE: OUTSIDE_PROVIDER_DATE_WINDOW"
    )
    # The stored status and score are untouched; elapsed time never produces a result.
    assert (
        recovery_connection.execute(
            "SELECT status,home_score,away_score FROM football.product_fixtures "
            "WHERE fixture_id=%s",
            (fixture,),
        ).fetchone()
        == before
    )
    # Still a recovery candidate for review.
    assert recovery_connection.execute(
        "SELECT recovery_reason FROM football.product_result_recovery_candidates "
        "WHERE fixture_id=%s",
        (fixture,),
    ).fetchone() == ("OVERDUE_UNFINISHED",)
    recovery_connection.commit()

    def due() -> list[UUID]:
        return [
            item.fixture_id
            for item in due_fixtures(recovery_connection, "api_football", RecoveryRequest(4))
        ]

    [case] = results_page(recovery_connection, {})["items"]
    assert case["fixture_id"] == str(fixture)
    assert case["status"] == "PROVIDER_WINDOW_EXPIRED"

    # Not scheduled again automatically.
    assert due() == []
    assert world.run(window_days=1)["selected_dates"] == 0
    # An operator request still checks it.
    manual = due_fixtures(
        recovery_connection, "api_football", RecoveryRequest(4, fixture_id=fixture)
    )
    recovery_connection.commit()
    assert [item.fixture_id for item in manual] == [fixture]
    # A newer identity decision for the fixture wakes it.
    recovery_connection.execute(
        """INSERT INTO football.fixture_identity_resolutions
           (canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
            resolution_status,resolution_reason,evidence_json,evidence_sha256,
            resolution_version,created_at)
           VALUES(%s,%s,%s,'UNIQUE','test','{}',repeat('0',64),'test',clock_timestamp())""",
        (fixture, fixture, fixture),
    )
    recovery_connection.commit()
    assert due() == [fixture]


def test_official_source_baseline_separates_current_regulation_score_disagreements(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection = recovery_connection
    world = ApiFootballWorld(
        connection, tmp_path, monkeypatch, {number: (OLD, "NS") for number in range(1, 5)}
    )
    fixtures = {number: world.fixture(number) for number in range(1, 5)}
    connection.execute(
        """UPDATE football.product_fixtures
           SET status='FINISHED', result_score_basis='REGULATION_90', home_score=2, away_score=1
           WHERE fixture_id=ANY(%s)""",
        (list(fixtures.values()),),
    )
    connection.execute(
        """UPDATE football.product_competitions
           SET metadata_status='VERIFIED'
           WHERE competition_id=(SELECT competition_id FROM football.matches WHERE id=%s)""",
        (fixtures[1],),
    )
    connection.execute(
        """UPDATE football.competition_provider_mappings cm
           SET provider_competition_scope='premier league'
           FROM football.providers p
           WHERE p.id=cm.provider_id AND p.code='api_football'
             AND cm.provider_competition_id='39'"""
    )
    connection.execute(
        """INSERT INTO football.competition_provider_mappings (
               competition_id, provider_id, provider_competition_id, provider_competition_scope,
               valid_from, first_seen_at, last_seen_at, mapping_method, mapping_confidence,
               source_snapshot_id
           )
           SELECT competition_id, provider_id, provider_competition_id, 'reserve division',
                  valid_from, first_seen_at, last_seen_at, mapping_method, mapping_confidence,
                  source_snapshot_id
           FROM football.competition_provider_mappings
           WHERE provider_competition_scope='premier league'"""
    )
    # Latest arrival may be a stale report or use an invalid publisher clock.
    # Extra time and reversed teams also cannot confirm a 90-minute disagreement.
    reports = [
        (1, 1, 0, "REGULATION_90", 10, 11, 170),
        (2, 3, 1, "EXTRA_TIME", 20, 21, 170),
        (3, 2, 1, "REGULATION_90", 30, 31, 160),
        (3, 1, 0, "REGULATION_90", 30, 31, 130),
        (3, 1, 0, "REGULATION_90", 30, 31, 185),
        (4, 1, 0, "REGULATION_90", 41, 40, 170),
    ]
    for index, (number, home, away, basis, home_team, away_team, updated_minute) in enumerate(
        reports
    ):
        observed = OLD + timedelta(hours=3, minutes=index)
        connection.execute(
            """INSERT INTO football.product_provider_fixture_observations (
                   semantic_sha256, provider_code, provider_match_id, provider_competition_id,
                   provider_competition_name, provider_home_team_id, provider_away_team_id,
                   canonical_fixture_id, source_snapshot_id, kickoff_at, canonical_status,
                   home_score, away_score, result_score_basis, source_updated_at,
                   observed_at, last_fetched_at, stale_after
               )
               SELECT %s,'api_football',m.provider_match_id,'39','Premier League',%s,%s,m.match_id,
                      m.source_snapshot_id,%s,'FINISHED',%s,%s,%s,%s,%s,%s,%s
               FROM football.match_provider_mappings m
               WHERE m.match_id=%s AND m.provider_match_id=%s""",
            (
                hashlib.sha256(f"baseline-census-{index}".encode()).hexdigest(),
                str(home_team),
                str(away_team),
                OLD,
                home,
                away,
                basis,
                OLD + timedelta(minutes=updated_minute),
                observed,
                observed,
                observed + timedelta(days=1),
                fixtures[number],
                str(number),
            ),
        )
    connection.commit()

    connection.execute(
        """INSERT INTO football.product_sync_runs (
               sync_type, status, requested_at, started_at, finished_at
           ) VALUES ('RESULT_RECOVERY','SUCCEEDED', now() - interval '5 minutes',
                     now() - interval '4 minutes', now() - interval '2 minutes')"""
    )
    connection.commit()
    connection.autocommit = True

    with connection.transaction(), pytest.raises(ValueError, match="requires an idle"):
        list(baseline_records(connection))

    records = list(baseline_records(connection))

    assert all(isinstance(row, dict) and isinstance(row.get("kind"), str) for row in records)
    assert records[0]["kind"] == "audit_snapshot"
    assert records[0]["read_only"]
    assert records[0]["isolation"] == "repeatable read"
    latency = next(row for row in records if row["kind"] == "sync_latency")
    assert (latency["runs"], latency["runtime_p95_seconds"]) == (1, 120)
    coverage = [row for row in records if row["kind"] == "provider_mapping_coverage"]
    assert sum(row["latest_native_observations"] for row in coverage) == 4
    score_conflicts = [
        row for row in records if row.get("category") == "REGULATION_SCORE_DISAGREEMENT"
    ]
    assert len(score_conflicts) == 1
    assert score_conflicts[0]["fixture_id"] == str(fixtures[1])
    assert score_conflicts[0]["resolution_eligibility"] == "REVIEW"
    assert score_conflicts[0]["provider_reports"][0]["observation_id"]
    assert score_conflicts[0]["provider_reports"][0]["source_snapshot_id"]

    identity_candidates = [
        row for row in records if row.get("category") == "TRUSTED_NATIVE_FACTS_DIFFER"
    ]
    assert [(row["fixture_id"], row["differences"]) for row in identity_candidates] == [
        (str(fixtures[4]), ["REVERSED_TEAMS"])
    ]


@pytest.mark.parametrize(
    ("error", "wait"),
    [
        (None, timedelta(0)),
        (
            "provider fetch failed for https://example.test/matches?date=20261205: attempt 1/4; "
            "exception=HTTPError; http_status=401; HTTP Error 401: Unauthorized",
            timedelta(hours=6),
        ),
        ("provider fetch failed: exception=URLError; timed out", timedelta(0)),
    ],
)
def test_a_refused_date_waits_instead_of_retrying_at_once(
    recovery_connection: psycopg.Connection[Any], error: str | None, wait: timedelta
) -> None:
    """A provider refusing access stops for hours, not one minute (#910); other failures
    keep the per-fixture schedule and a targeted retry."""
    from football.product.result_recovery import _claim_date, _release_date

    claimed = _claim_date(recovery_connection, "fotmob", OLD.date())
    assert claimed is not None
    _release_date(recovery_connection, "fotmob", OLD.date(), claimed, error, current_scope=True)
    (delay,) = recovery_connection.execute(
        """SELECT next_attempt_at-clock_timestamp() FROM football.product_provider_refresh_state
           WHERE provider_code='fotmob' AND resource_name=%s""",
        (f"result-recovery-{OLD.date()}",),
    ).fetchone()
    assert wait - timedelta(seconds=5) <= delay <= wait + timedelta(seconds=1)
    assert (_claim_date(recovery_connection, "fotmob", OLD.date()) is None) == (wait > timedelta(0))


def test_a_suspended_provider_sends_no_recovery_request(
    recovery_connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    """AUTHORIZE_FOTMOB_TEMPORARY_SUSPENSION_V1: once a provider may not fetch, result
    recovery refuses before any request and leaves its due fixtures for later."""
    from football.product.provider_admission import (
        ProviderDecision,
        ProviderSuspendedError,
        record_provider_decision,
    )

    connection = recovery_connection
    sync, fixture, *_ = seed_reviewed_operational_fixture(connection, tmp_path)
    seq = connection.execute(
        "SELECT control_seq FROM football.providers WHERE code='pitchapi'"
    ).fetchone()[0]
    record_provider_decision(
        connection,
        ProviderDecision(
            provider_code="pitchapi", kind="INTENT", state="DISABLED", cause="OPERATIONAL",
            actor="agent:test", reason="suspended", evidence={"test": True},
            expected_control_seq=seq,
        ),
    )  # fmt: skip
    connection.commit()
    before = connection.execute(
        "SELECT count(*) FROM football.product_result_recovery_state WHERE fixture_id=%s",
        (fixture,),
    ).fetchone()

    def fetch(day: object) -> PitchApiResponse:
        raise AssertionError("a suspended provider must not be requested")

    with pytest.raises(ProviderSuspendedError):
        recover_provider_results(sync, fetch, normalize_pitchapi_matches, limit=2)
    assert (
        connection.execute(
            "SELECT count(*) FROM football.product_result_recovery_state WHERE fixture_id=%s",
            (fixture,),
        ).fetchone()
        == before
    )
