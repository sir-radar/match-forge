import hashlib
import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from uuid import uuid4

import psycopg
import pytest
from football.product.history_requests import (
    HistoryDeferred,
    HistoryRequestBudget,
    record_history_check,
)
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.provider_history_scopes import (
    _scope_response,
    cached_response,
    claim_scope,
    discover_pitchapi,
    enqueue_seasons,
    run_scopes,
)
from football.providers.fotmob import FotmobClient, FotmobResponse
from football.providers.pitchapi import PitchApiClient, PitchApiHttpResponse, PitchApiResponse
from football.work.contracts import WorkClaim
from football.work.storage import WorkLeaseLost, WorkRegistry, claim_from_record
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

DATABASE_URL = os.environ["TEST_DATABASE_URL"]


def _scope_work(
    connection: psycopg.Connection[Any], league: str, season: str = "2024"
) -> dict[str, Any]:
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            "SELECT w.* FROM football.product_provider_scope_work b "
            "JOIN football.work_items w USING(work_id) "
            "WHERE b.provider_code='pitchapi' AND b.provider_competition_id=%s "
            "AND b.season_label=%s",
            (league, season),
        ).fetchone()
        assert row is not None
        return row


def _failed_policy_scope(
    connection: psycopg.Connection[Any],
    root: Path,
    league: str,
    *,
    status: str = "FAILED",
    error: str = "BLOCKED_IDENTITY",
    result_status: str = "BLOCKED_IDENTITY",
) -> tuple[OperationalProviderSync, WorkClaim]:
    sync = OperationalProviderSync(connection, root, provider_code="pitchapi")
    enqueue_seasons(sync, league, ["2024"])
    connection.commit()
    assert claim_scope(sync, league, "2024") == (league, "2024")
    previous = claim_from_record(_scope_work(connection, league))
    connection.execute(
        """UPDATE football.product_provider_history_scopes SET status=%s,
        last_error=%s,summary=%s,next_attempt_at=clock_timestamp()+interval '1 hour'
        WHERE provider_code='pitchapi' AND provider_competition_id=%s
          AND claim_token=current_setting('matchforge.history_claim_token')::uuid""",
        (status, error, Jsonb({"status": result_status}), league),
    )
    connection.execute("SELECT set_config('matchforge.history_claim_token','',false)")
    connection.commit()
    return sync, previous


def _remove_policy_scopes(connection: psycopg.Connection[Any], leagues: list[str]) -> None:
    connection.rollback()
    connection.execute("SELECT set_config('matchforge.history_claim_token','',false)")
    work_ids = connection.execute(
        "SELECT work_id FROM football.product_provider_scope_work "
        "WHERE provider_code='pitchapi' AND provider_competition_id=ANY(%s)",
        (leagues,),
    ).fetchall()
    connection.commit()
    for (work_id,) in work_ids:
        WorkRegistry(connection).cancel(work_id)
    connection.execute(
        "DELETE FROM football.product_provider_history_scopes "
        "WHERE provider_code='pitchapi' AND provider_competition_id=ANY(%s)",
        (leagues,),
    )
    connection.commit()


@pytest.mark.parametrize(
    ("status", "error", "result_status", "expected"),
    [
        ("FAILED", "BLOCKED_IDENTITY", "BLOCKED_IDENTITY", "BLOCKED"),
        ("FAILED", "BLOCKED_SCORE_BASIS", "BLOCKED_SCORE_BASIS", "BLOCKED"),
        ("FAILED", "BLOCKED_HISTORY_ADMISSION", "BLOCKED_HISTORY_ADMISSION", "BLOCKED"),
        ("FAILED", "BLOCKED_RESULT_CONFLICT", "BLOCKED_RESULT_CONFLICT", "BLOCKED"),
        ("FAILED", "ADVERTISED_BUT_UNUSABLE", "ADVERTISED_BUT_UNUSABLE", "RETRY_WAIT"),
        ("FAILED", "COMPLETED_WITH_ERRORS", "COMPLETED_WITH_ERRORS", "RETRY_WAIT"),
        ("FAILED", "HTTP 503", "FAILED", "RETRY_WAIT"),
        ("DEFERRED", "LIVE_SYNC_HAS_PRIORITY", "DEFERRED", "RETRY_WAIT"),
        ("FAILED", "BLOCKED_IDENTITY", "COMPLETED_WITH_ERRORS", "RETRY_WAIT"),
    ],
)
def test_provider_scope_failure_policy_preserves_qualification_holds_and_deadlines(
    tmp_path: Path, status: str, error: str, result_status: str, expected: str
) -> None:
    league = "l_Policy" + uuid4().hex
    with psycopg.connect(DATABASE_URL) as connection:
        try:
            sync, _ = _failed_policy_scope(
                connection,
                tmp_path,
                league,
                status=status,
                error=error,
                result_status=result_status,
            )
            work = _scope_work(connection, league)
            assert work["state"] == expected
            assert connection.execute(
                "SELECT next_attempt_at>clock_timestamp(),attempts,last_error,summary "
                "FROM football.product_provider_history_scopes "
                "WHERE provider_code='pitchapi' AND provider_competition_id=%s",
                (league,),
            ).fetchone() == (True, 1, error, {"status": result_status})
            connection.commit()
            assert claim_scope(sync, league, "2024") is None
        finally:
            _remove_policy_scopes(connection, [league])


def test_provider_scope_failure_policy_skips_held_scope_without_starving_siblings(
    tmp_path: Path,
) -> None:
    league = "l_Policy" + uuid4().hex
    with psycopg.connect(DATABASE_URL) as connection:
        try:
            sync, _ = _failed_policy_scope(connection, tmp_path, league)
            assert _scope_work(connection, league)["state"] == "BLOCKED"
            enqueue_seasons(sync, league, ["2023"])
            connection.execute(
                "UPDATE football.product_provider_history_scopes SET "
                "next_attempt_at=clock_timestamp(),attempts=CASE "
                "WHEN season_label='2024' THEN attempts ELSE 9 END "
                "WHERE provider_code='pitchapi' AND provider_competition_id=%s",
                (league,),
            )
            connection.commit()
            assert claim_scope(sync, league, None) == (league, "2023")
            assert _scope_work(connection, league)["state"] == "BLOCKED"
        finally:
            _remove_policy_scopes(connection, [league])


def test_provider_scope_failure_policy_refresh_releases_only_due_selected_work(
    tmp_path: Path,
) -> None:
    held, sibling = "l_PolicyA" + uuid4().hex, "l_PolicyB" + uuid4().hex
    with psycopg.connect(DATABASE_URL) as connection:
        try:
            sync, previous = _failed_policy_scope(connection, tmp_path, held)
            _failed_policy_scope(connection, tmp_path, sibling)
            held_work = _scope_work(connection, held)
            assert held_work["state"] == "BLOCKED"
            assert held_work["generation"] == previous.generation + 1
            assert (
                run_scopes(
                    sync, PitchApiClient("no-network"), budget=0, competition=held, refresh=True
                )
                == []
            )
            assert _scope_work(connection, held) == held_work
            connection.execute(
                "UPDATE football.product_provider_history_scopes "
                "SET next_attempt_at=clock_timestamp() "
                "WHERE provider_code='pitchapi' AND provider_competition_id=%s",
                (held,),
            )
            connection.commit()
            assert (
                run_scopes(
                    sync, PitchApiClient("no-network"), budget=0, competition=held, refresh=True
                )
                == []
            )
            released = _scope_work(connection, held)
            assert (released["state"], released["attempt_count"], released["generation"]) == (
                "PENDING",
                1,
                held_work["generation"] + 1,
            )
            assert _scope_work(connection, sibling)["state"] == "BLOCKED"
            assert (
                run_scopes(
                    sync, PitchApiClient("no-network"), budget=0, competition=held, refresh=True
                )
                == []
            )
            assert _scope_work(connection, held) == released
            assert claim_scope(sync, held, "2024") == (held, "2024")
            assert _scope_work(connection, held)["attempt_count"] == 2
            with pytest.raises(WorkLeaseLost):
                WorkRegistry(connection).heartbeat(previous, timedelta(minutes=30))
        finally:
            _remove_policy_scopes(connection, [held, sibling])


def _advance_shared_scope_retry(
    connection: psycopg.Connection[Any],
    league: str,
    season: str | None = None,
) -> None:
    """Simulate elapsed cooldown at the authoritative work deadline."""
    connection.execute(
        """UPDATE football.work_items SET available_at=clock_timestamp()
        WHERE state='RETRY_WAIT' AND work_id IN (
            SELECT work_id FROM football.product_provider_scope_work
            WHERE provider_code='pitchapi' AND provider_competition_id=%s
              AND (%s::text IS NULL OR season_label=%s))""",
        (league, season, season),
    )
    connection.commit()


def test_history_scope_claim_recovers_abandoned_owner(tmp_path: Path) -> None:
    league = "l_Claim01"
    with psycopg.connect(DATABASE_URL) as first, psycopg.connect(DATABASE_URL) as second:
        owner = OperationalProviderSync(first, tmp_path, provider_code="pitchapi")
        contender = OperationalProviderSync(second, tmp_path, provider_code="pitchapi")
        try:
            enqueue_seasons(owner, league, ["2021"])
            first.commit()
            assert claim_scope(owner, league, "2021") == (league, "2021")
            first_token = first.execute(
                "SELECT current_setting('matchforge.history_claim_token')"
            ).fetchone()[0]
            assert claim_scope(contender, league, "2021") is None
            first.execute(
                """UPDATE football.product_provider_history_scopes
                   SET claimed_at = now() - interval '31 minutes'
                   WHERE provider_competition_id = %s AND season_label = '2021'""",
                (league,),
            )
            first.commit()
            assert claim_scope(contender, league, "2021") is None
            second.execute(
                """UPDATE football.work_items SET
                heartbeat_at=clock_timestamp()-interval '32 minutes',
                lease_until=clock_timestamp()-interval '1 minute' WHERE work_id IN (
                    SELECT work_id FROM football.product_provider_scope_work
                    WHERE provider_code='pitchapi' AND provider_competition_id=%s)""",
                (league,),
            )
            second.commit()
            assert claim_scope(contender, league, "2021") == (league, "2021")
            second_token = second.execute(
                "SELECT current_setting('matchforge.history_claim_token')"
            ).fetchone()[0]
            assert first_token != second_token
            assert first.execute(
                """SELECT count(*) FROM football.product_provider_history_scopes
                   WHERE provider_competition_id = %s AND claim_token = %s""",
                (league, first_token),
            ).fetchone() == (0,)
        finally:
            first.rollback()
            first.execute(
                "DELETE FROM football.product_provider_history_scopes "
                "WHERE provider_competition_id = %s",
                (league,),
            )
            first.commit()


def test_cache_check_preserves_original_source_time_and_detects_tampering(tmp_path: Path) -> None:
    raw = b'{"data":{"matches":[]}}'
    acquired = datetime.now(UTC) - timedelta(days=2)
    response = PitchApiResponse(
        "/test", acquired, hashlib.sha256(raw).hexdigest(), raw, {"matches": []}
    )
    with psycopg.connect(DATABASE_URL) as connection:
        sync = OperationalProviderSync(
            connection, tmp_path, provider_code="pitchapi", minimum_interval_seconds=0
        )
        snapshot = sync._record_response("league-catalogue-test-cache", response)
        connection.commit()
        assert (
            cached_response(sync, "league-catalogue-test-cache", freshness=timedelta(days=1))
            is None
        )
        record_history_check(connection, "pitchapi", "league-catalogue-test-cache", snapshot)
        connection.commit()
        cached = cached_response(sync, "league-catalogue-test-cache", freshness=timedelta(days=1))
        assert cached is not None and cached.fetched_at == acquired
        assert connection.execute(
            "SELECT acquired_at FROM football.source_snapshots WHERE id = %s", (snapshot,)
        ).fetchone() == (acquired,)
        relative = connection.execute(
            "SELECT manifest_path FROM football.source_snapshots WHERE id = %s", (snapshot,)
        ).fetchone()[0]
        (tmp_path / relative).write_bytes(b"tampered")
        with pytest.raises(ValueError, match="checksum mismatch"):
            cached_response(sync, "league-catalogue-test-cache", freshness=timedelta(days=1))
        connection.rollback()


class EmptyLeagueTransport:
    def __init__(self) -> None:
        self.calls = 0
        self.seasons = [str(datetime.now(UTC).year)]
        self.matches: list[dict[str, Any]] = []

    def get(self, _url: str, **_kwargs: Any) -> PitchApiHttpResponse:
        self.calls += 1
        return PitchApiHttpResponse(
            json.dumps(
                {"data": {"leagues": [{"id": "l_Grow01", "seasons": self.seasons}]}}
                if _url.endswith("/v1/leagues")
                else {"data": {"matches": self.matches}}
            ).encode(),
            "application/json",
        )


def test_bounded_scopes_refetch_due_scopes_after_unusable_responses(tmp_path: Path) -> None:
    with psycopg.connect(DATABASE_URL) as connection:
        sync = OperationalProviderSync(
            connection, tmp_path, provider_code="pitchapi", minimum_interval_seconds=0
        )
        league = "l_Cach01"
        transport = EmptyLeagueTransport()
        client = PitchApiClient("test", transport=transport)
        try:
            enqueue_seasons(sync, league, ["2021", "2022", "2099"])
            connection.commit()
            first = run_scopes(sync, client, budget=2, competition=league)
            assert len(first) == transport.calls == 2
            assert {scope["status"] for scope in first} == {"ADVERTISED_BUT_UNUSABLE"}
            assert connection.execute(
                "SELECT count(*) FROM football.product_provider_history_scopes "
                "WHERE provider_competition_id=%s AND status='SUCCEEDED'",
                (league,),
            ).fetchone() == (0,)
            assert connection.execute(
                "SELECT count(*)"
                " FROM football.product_provider_history_scopes"
                " WHERE provider_competition_id = %s AND status = 'PENDING'",
                (league,),
            ).fetchone() == (1,)
            connection.commit()  # End assertion reads before the next owned claim batch.
            assert len(run_scopes(sync, client, budget=2, competition=league)) == 1
            assert transport.calls == 3
            assert run_scopes(sync, client, budget=2, competition=league) == []
            connection.execute(
                "UPDATE football.product_provider_history_scopes"
                " SET status = 'PENDING', next_attempt_at = now()"
                " WHERE provider_competition_id = %s AND season_label = '2021'",
                (league,),
            )
            connection.commit()
            assert run_scopes(sync, client, budget=2, competition=league) == []
            _advance_shared_scope_retry(connection, league, "2021")
            replay = run_scopes(sync, client, budget=2, competition=league)
            assert len(replay) == 1 and replay[0]["attempted_requests"] == 1
            assert transport.calls == 4
            connection.execute(
                "UPDATE football.product_provider_history_scopes SET next_attempt_at = now()"
                " WHERE provider_competition_id = %s AND season_label = '2099'",
                (league,),
            )
            connection.commit()

            assert run_scopes(sync, client, budget=2, competition=league) == []
            _advance_shared_scope_retry(connection, league, "2099")
            assert len(run_scopes(sync, client, budget=2, competition=league)) == 1
            assert transport.calls == 5
        finally:
            connection.rollback()
            connection.execute(
                "DELETE"
                " FROM football.product_provider_history_scopes WHERE provider_competition_id = %s",
                (league,),
            )
            connection.commit()


def test_due_catalogue_discovers_new_season_without_refetching_fresh_catalogue(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with psycopg.connect(DATABASE_URL) as connection:
        sync = OperationalProviderSync(
            connection, tmp_path, provider_code="pitchapi", minimum_interval_seconds=0
        )
        transport = EmptyLeagueTransport()
        client = PitchApiClient("test", transport=transport)
        fetch_leagues = client.leagues

        def leagues() -> PitchApiResponse:
            # Fake source time must not depend on host/PostgreSQL clock skew.
            return replace(fetch_leagues(), fetched_at=datetime(2026, 1, 1, tzinfo=UTC))

        monkeypatch.setattr(client, "leagues", leagues)
        try:
            assert discover_pitchapi(sync, client, refresh=False) == 1
            assert discover_pitchapi(sync, client, refresh=False) == 1
            assert transport.calls == 1
            transport.seasons.append(str(datetime.now(UTC).year + 1))
            connection.execute(
                "UPDATE football.product_provider_history_discovery"
                " SET last_attempt_at = now() - interval '25 hours'"
                " WHERE provider_code = 'pitchapi' AND resource_name = 'league-catalogue'"
            )
            connection.commit()
            assert discover_pitchapi(sync, client, refresh=False) == 2
            assert transport.calls == 2
            assert connection.execute(
                "SELECT count(*) FROM football.product_provider_history_scopes "
                "WHERE provider_competition_id = 'l_Grow01'"
            ).fetchone() == (2,)
        finally:
            connection.rollback()
            connection.execute(
                "DELETE"
                " FROM football.product_provider_history_scopes"
                " WHERE provider_competition_id = 'l_Grow01'"
            )
            connection.execute(
                "DELETE"
                " FROM football.product_provider_history_discovery"
                " WHERE provider_code = 'pitchapi' AND resource_name = 'league-catalogue'"
            )
            connection.commit()


def test_history_budget_counts_attempts_and_defers_retry_after() -> None:
    with psycopg.connect(DATABASE_URL) as connection:
        budget = HistoryRequestBudget(connection, "pitchapi")
        try:
            connection.execute(
                "DELETE FROM football.provider_request_budgets WHERE provider_code = 'pitchapi'"
            )
            connection.commit()

            budget.before_request()
            headers = Message()
            headers["Retry-After"] = "7200"
            with pytest.raises(HistoryDeferred) as failure:
                budget.record_http_error(
                    HTTPError("https://example.invalid", 429, "limited", headers, None)
                )
            assert failure.value.until > datetime.now(UTC) + timedelta(minutes=119)
            with pytest.raises(HistoryDeferred, match="RETRY_AFTER"):
                budget.before_request()
            assert connection.execute(
                "SELECT requests_used, historical_requests_used"
                " FROM football.provider_request_budgets WHERE provider_code = 'pitchapi'"
            ).fetchone() == (1, 1)
            connection.execute(
                "UPDATE football.provider_request_budgets"
                " SET deferred_until = NULL, remaining_requests = 3"
                " WHERE provider_code = 'pitchapi'"
            )
            connection.commit()
            budget.before_request()
            assert connection.execute(
                "SELECT remaining_requests FROM football.provider_request_budgets "
                "WHERE provider_code = 'pitchapi'"
            ).fetchone() == (2,)
        finally:
            connection.rollback()
            connection.execute(
                "DELETE FROM football.provider_request_budgets WHERE provider_code = 'pitchapi'"
            )
            connection.commit()


def test_live_sync_has_priority_over_history_requests() -> None:
    with psycopg.connect(DATABASE_URL) as connection:
        run = connection.execute(
            """INSERT INTO football.product_sync_runs (sync_type, status)
               VALUES ('PITCHAPI_SYNC', 'QUEUED') RETURNING run_id"""
        ).fetchone()[0]
        connection.commit()
        try:
            with pytest.raises(HistoryDeferred, match="LIVE_SYNC_HAS_PRIORITY"):
                HistoryRequestBudget(connection, "pitchapi").before_request()
            assert connection.execute(
                """SELECT requests_used FROM football.provider_request_budgets
                   WHERE provider_code = 'pitchapi' AND window_date = %s""",
                (datetime.now(UTC).date(),),
            ).fetchone() == (0,)
        finally:
            connection.rollback()
            connection.execute("DELETE FROM football.product_sync_runs WHERE run_id = %s", (run,))
            connection.execute(
                "DELETE FROM football.provider_request_budgets WHERE provider_code = 'pitchapi'"
            )
            connection.commit()


def test_retry_after_crosses_utc_midnight_without_resetting_the_deferral(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Clock(datetime):
        instant = datetime.now(UTC).replace(hour=23, minute=59, second=59)

        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return cls.instant.astimezone(tz or UTC)

    monkeypatch.setattr("football.product.history_requests.datetime", Clock)
    with psycopg.connect(DATABASE_URL) as connection:
        budget = HistoryRequestBudget(connection, "pitchapi")
        try:
            budget.before_request()
            first_day = Clock.instant.date()
            Clock.instant += timedelta(seconds=2)
            headers = Message()
            headers["Retry-After"] = "7200"
            with pytest.raises(HistoryDeferred):
                budget.record_http_error(
                    HTTPError("https://example.invalid", 429, "limited", headers, None)
                )
            with pytest.raises(HistoryDeferred, match="RETRY_AFTER"):
                budget.before_request()
            assert connection.execute(
                """SELECT window_date, requests_used FROM football.provider_request_budgets
                   WHERE provider_code = 'pitchapi' ORDER BY window_date"""
            ).fetchall() == [(first_day, 1), (Clock.instant.date(), 0)]
        finally:
            connection.rollback()
            connection.execute(
                "DELETE FROM football.provider_request_budgets WHERE provider_code = 'pitchapi'"
            )
            connection.commit()


def test_changing_season_records_new_rows_and_preserves_prior_snapshot(tmp_path: Path) -> None:
    with psycopg.connect(DATABASE_URL) as connection:
        sync = OperationalProviderSync(
            connection, tmp_path, provider_code="pitchapi", minimum_interval_seconds=0
        )
        league = "l_Grow02"
        season = str(datetime.now(UTC).year)
        transport = EmptyLeagueTransport()
        client = PitchApiClient("test", transport=transport)
        try:
            enqueue_seasons(sync, league, [season])
            connection.commit()
            assert run_scopes(sync, client, budget=2, competition=league)[0]["fetched"] == 0
            resource = f"league-{league}-{season}"
            original = connection.execute(
                "SELECT id, to_jsonb(s) FROM football.source_snapshots s "
                "WHERE source_identity = %s",
                (resource,),
            ).fetchone()
            transport.matches = [
                {
                    "id": identifier,
                    "league": {"id": league, "name": "Test League"},
                    "home_team": {"id": "t_Home01", "name": "Home"},
                    "away_team": {"id": "t_Away01", "name": "Away"},
                    "time_utc": (datetime.now(UTC) - timedelta(days=days)).isoformat(),
                    "status": "finished",
                    "score_home": 1,
                    "score_away": 0,
                }
                for identifier, days in (("m_Grow01", 2), ("m_Grow02", 1))
            ]
            connection.execute(
                """UPDATE football.product_provider_history_scopes SET next_attempt_at = now()
                   WHERE provider_competition_id = %s""",
                (league,),
            )
            connection.commit()
            assert run_scopes(sync, client, budget=2, competition=league) == []
            _advance_shared_scope_retry(connection, league)
            result = run_scopes(sync, client, budget=2, competition=league)
            assert len(result) == 1 and result[0]["fetched"] == 2
            assert transport.calls == 2
            assert (
                connection.execute(
                    "SELECT to_jsonb(s) FROM football.source_snapshots s WHERE id = %s",
                    (original[0],),
                ).fetchone()[0]
                == original[1]
            )
            assert connection.execute(
                """SELECT count(DISTINCT provider_match_id)
                   FROM football.product_provider_fixture_observations
                   WHERE provider_competition_id = %s""",
                (league,),
            ).fetchone() == (2,)
            assert connection.execute(
                """SELECT count(*) FROM football.product_eligible_match_history
                   WHERE source_provider_code = 'pitchapi'"""
            ).fetchone() == (0,)
        finally:
            connection.rollback()
            connection.execute(
                "DELETE FROM football.product_provider_history_scopes "
                "WHERE provider_competition_id = %s",
                (league,),
            )
            connection.commit()


def test_fotmob_catalogue_uses_retained_primary_relationships_and_preserves_cooldown(
    tmp_path: Path,
) -> None:
    from football.product.provider_history_scopes import _fotmob_primary_ids, discover_fotmob
    from football.providers.fotmob import FotmobClient, FotmobResponse

    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        sync = OperationalProviderSync(c, tmp_path, provider_code="fotmob")
        payload = {"leagues": [{"id": 943230, "primaryId": 42, "matches": []}]}
        raw = json.dumps(payload).encode()
        sync._record_response(
            "fixtures-primary-test",
            FotmobResponse(
                "test",
                c.execute("SELECT clock_timestamp()").fetchone()[0],
                hashlib.sha256(raw).hexdigest(),
                raw,
                payload,
            ),
        )
        assert _fotmob_primary_ids(sync, ["943230", "42", "47"]) == ["42", "47"]
        c.execute(
            """INSERT INTO football.product_provider_history_discovery (provider_code,
                   provider_competition_id,resource_name,last_attempt_at,next_attempt_at,last_error)
               VALUES ('fotmob','42','league-catalogue-42',now(),
                       now()+interval '1 hour','failed')"""
        )
        # No registered catalogue request may bypass an existing parent cooldown.
        result = discover_fotmob(sync, FotmobClient(), budget=0, refresh=False)
        assert result["requests"] == 0
        other = {"leagues": [{"id": 943230, "primaryId": 99, "matches": []}]}
        raw = json.dumps(other).encode()
        sync._record_response(
            "fixtures-primary-other",
            FotmobResponse(
                "test",
                c.execute("SELECT clock_timestamp()").fetchone()[0],
                hashlib.sha256(raw).hexdigest(),
                raw,
                other,
            ),
        )
        with pytest.raises(ValueError, match="conflicting retained"):
            _fotmob_primary_ids(sync, ["943230"])


def test_fotmob_scope_reuses_matching_catalogue_bytes_without_a_request(tmp_path: Path) -> None:
    from football.product.provider_history_scopes import _scope_response
    from football.providers.fotmob import FotmobAccessError, FotmobClient, FotmobResponse

    with psycopg.connect(DATABASE_URL) as c:
        sync = OperationalProviderSync(c, tmp_path, provider_code="fotmob")
        year = str(datetime.now(UTC).year)
        payload = {
            "details": {
                "id": 999999,
                "selectedSeason": year,
                "name": "Test league",
                "country": "ENG",
            },
            "fixtures": {"allMatches": []},
        }
        raw = json.dumps(payload).encode()
        acquired = c.execute("SELECT clock_timestamp()").fetchone()[0]
        sync._record_response(
            "league-catalogue-999999",
            FotmobResponse("test", acquired, hashlib.sha256(raw).hexdigest(), raw, payload),
        )
        c.commit()
        enqueue_seasons(sync, "999999", [year])
        c.commit()
        assert claim_scope(sync, "999999", year) == ("999999", year)
        # Disabled network access proves the exact retained catalogue satisfies this scope.
        response, network = _scope_response(sync, FotmobClient(), "999999", year, refresh=False)
        assert not network and response.raw == raw and response.fetched_at == acquired
        count = c.execute("SELECT count(*) FROM football.source_resources").fetchone()
        _, network = _scope_response(sync, FotmobClient(), "999999", year, refresh=False)
        assert not network
        assert c.execute("SELECT count(*) FROM football.source_resources").fetchone() == count
        older_season = str(int(year) - 1)
        enqueue_seasons(sync, "999999", [older_season])
        c.commit()
        assert claim_scope(sync, "999999", older_season) == ("999999", older_season)
        with pytest.raises(FotmobAccessError, match="disabled"):
            _scope_response(sync, FotmobClient(), "999999", older_season, refresh=False)


def test_cached_response_uses_database_clock_without_relaxing_future_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import football.product.provider_history_scopes as scopes

    class BehindClock(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:
            return datetime.now(UTC) - timedelta(days=1)

    with psycopg.connect(DATABASE_URL) as c, c.transaction(force_rollback=True):
        acquired = datetime.now(UTC) - timedelta(hours=1)
        raw = b'{"data":{"matches":[]}}'
        sync = OperationalProviderSync(c, tmp_path, provider_code="pitchapi")
        snapshot = sync._record_response(
            "clock-cache",
            PitchApiResponse(
                "test", acquired, hashlib.sha256(raw).hexdigest(), raw, {"data": {"matches": []}}
            ),
        )
        record_history_check(c, "pitchapi", "clock-cache", snapshot)
        monkeypatch.setattr(scopes, "datetime", BehindClock)
        cached = cached_response(sync, "clock-cache", freshness=timedelta(days=1))
        assert cached is not None and cached.fetched_at == acquired
        c.execute(
            "UPDATE football.product_provider_history_discovery "
            "SET last_attempt_at=clock_timestamp()+interval '1 day' "
            "WHERE provider_code='pitchapi' AND resource_name='clock-cache'"
        )
        with pytest.raises(ValueError, match="in the future"):
            cached_response(sync, "clock-cache")


@pytest.mark.parametrize("status", ["FAILED", "SUCCEEDED"])
@pytest.mark.parametrize("due", [False, True])
def test_explicit_refresh_preserves_attempt_history_and_retry_cooldown(
    tmp_path: Path, status: str, due: bool
) -> None:
    league = "l_RefreshPreserve" + status + str(due)
    with psycopg.connect(DATABASE_URL) as connection:
        sync = OperationalProviderSync(connection, tmp_path, provider_code="pitchapi")
        try:
            enqueue_seasons(sync, league, ["2024"])
            connection.execute(
                """UPDATE football.product_provider_history_scopes
                   SET status=%s,attempts=7,next_attempt_at=clock_timestamp()+%s::interval,
                       summary='{"retained_attempts":7}'::jsonb,last_error='preserved reason'
                   WHERE provider_code='pitchapi' AND provider_competition_id=%s""",
                (status, "-1 day" if due else "1 day", league),
            )
            before = connection.execute(
                "SELECT to_jsonb(s) FROM football.product_provider_history_scopes s "
                "WHERE provider_code='pitchapi' AND provider_competition_id=%s",
                (league,),
            ).fetchone()[0]
            connection.commit()
            assert (
                run_scopes(
                    sync,
                    PitchApiClient("retained-only"),
                    budget=0,
                    competition=league,
                    refresh=True,
                )
                == []
            )
            after = connection.execute(
                "SELECT to_jsonb(s) FROM football.product_provider_history_scopes s "
                "WHERE provider_code='pitchapi' AND provider_competition_id=%s",
                (league,),
            ).fetchone()[0]
            if status == "SUCCEEDED" and not due:
                assert after["next_attempt_at"] < before["next_attempt_at"]
                before["next_attempt_at"] = after["next_attempt_at"]
            assert after == {
                **before,
                "status": "PENDING" if due or status == "SUCCEEDED" else status,
            }
        finally:
            connection.rollback()
            connection.execute(
                "DELETE FROM football.product_provider_history_scopes "
                "WHERE provider_code='pitchapi' AND provider_competition_id=%s",
                (league,),
            )
            connection.commit()


@pytest.mark.parametrize("season", ["2024/2025 - Apertura", "2099/2100 - Clausura"])
def test_split_native_season_reuses_exact_cached_response(tmp_path: Path, season: str) -> None:
    data = {"details": {"id": 337, "selectedSeason": season}, "fixtures": {"allMatches": []}}
    raw = json.dumps(data).encode()
    response = FotmobResponse(
        "retained",
        datetime.now(UTC) - timedelta(minutes=1),
        hashlib.sha256(raw).hexdigest(),
        raw,
        data,
    )
    with psycopg.connect(DATABASE_URL) as connection:
        sync = OperationalProviderSync(connection, tmp_path, provider_code="fotmob")
        sync._record_response(f"league-337-{season}", response)
        enqueue_seasons(sync, "337", [season])
        connection.commit()
        try:
            assert claim_scope(sync, "337", season) == ("337", season)
            # Access is disabled: this fails if the exact retained response is missed.
            cached, acquired = _scope_response(sync, FotmobClient(), "337", season, refresh=False)
            assert not acquired
            assert cached.data["details"]["selectedSeason"] == season
            connection.execute(
                "UPDATE football.product_provider_history_scopes "
                "SET status='SUCCEEDED',next_attempt_at=clock_timestamp() "
                "WHERE provider_code='fotmob' AND provider_competition_id='337' "
                "AND season_label=%s",
                (season,),
            )
            connection.commit()
            assert claim_scope(sync, "337", season) is None
        finally:
            connection.rollback()
            connection.execute(
                "DELETE FROM football.product_provider_history_scopes "
                "WHERE provider_code='fotmob' AND provider_competition_id='337' "
                "AND season_label=%s",
                (season,),
            )
            connection.commit()


def test_completed_scope_can_fetch_fresh_evidence_same_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    league = "l_SameDy"
    season = "2024"
    with psycopg.connect(DATABASE_URL) as connection:
        sync = OperationalProviderSync(
            connection, tmp_path, provider_code="pitchapi", minimum_interval_seconds=0
        )
        transport = EmptyLeagueTransport()
        client = PitchApiClient("test", transport=transport)
        monkeypatch.setattr(sync, "_season_qualification", lambda *_: {"status": "COMPLETED"})
        try:
            enqueue_seasons(sync, league, [season])
            connection.execute(
                """UPDATE football.product_provider_history_scopes
                   SET status='SUCCEEDED', next_attempt_at=now()+interval '1 day',
                       completed_at=now(), attempts=1
                   WHERE provider_code='pitchapi' AND provider_competition_id=%s""",
                (league,),
            )
            connection.commit()
            assert run_scopes(sync, client, budget=2, competition=league, season=season) == []
            assert transport.calls == 0
            for request_count, score in enumerate((1, 2), start=1):
                transport.matches = [
                    {
                        "id": "m_SameDy",
                        "league": {"id": league, "name": "Test League"},
                        "home_team": {"id": "t_Home01", "name": "Home"},
                        "away_team": {"id": "t_Away01", "name": "Away"},
                        "time_utc": "2024-06-01T14:00:00+00:00",
                        "status": "finished",
                        "score_home": score,
                        "score_away": 0,
                    }
                ]
                results = run_scopes(
                    sync, client, budget=2, competition=league, season=season, refresh=True
                )
                assert len(results) == 1 and transport.calls == request_count, results
                assert results[0]["status"] == "COMPLETED"
            assert connection.execute(
                """SELECT DISTINCT home_score
                   FROM football.product_provider_fixture_observations
                   WHERE provider_code='pitchapi' AND provider_match_id='m_SameDy'
                   ORDER BY home_score"""
            ).fetchall() == [(1,), (2,)]
        finally:
            _remove_policy_scopes(connection, [league])


def test_fotmob_api_refusal_syncs_from_retained_public_pages(tmp_path: Path) -> None:
    """API 401 -> league pages; pages reused across runs; stage IDs cool down a week."""
    from datetime import date
    from types import SimpleNamespace

    from football.product.cli import _fotmob_web_options
    from football.providers.base import ProviderFetchError

    from tests.integration.provider_control import admit_provider
    from tests.integration.test_team_identity_correction import isolated_database

    day = datetime.now(UTC).date()
    row = {
        "id": "990001",
        "home": {"id": "991", "name": "Home FC"},
        "away": {"id": "992", "name": "Away FC"},
        "status": {
            "utcTime": f"{day.isoformat()}T12:00:00Z",
            "started": True,
            "finished": True,
            "cancelled": False,
            "scoreStr": "2 - 1",
            "reason": {"short": "FT"},
        },
    }
    league = {
        "details": {"id": 990047, "name": "Web League", "selectedSeason": "2026/2027"},
        "fixtures": {"allMatches": [row]},
    }
    requests: list[str] = []

    class Refusing:
        def get(self, url: str, *, timeout_seconds: float, max_bytes: int) -> bytes:
            raise ProviderFetchError(f"provider fetch failed for {url}; http_status=401")

    class Pages:
        def get(self, url: str, *, timeout_seconds: float, max_bytes: int) -> bytes:
            requests.append(url)
            props = league if url.endswith("/990047") else {"appFallback": {}}
            state = json.dumps({"props": {"pageProps": props}})
            return f'<script id="__NEXT_DATA__" type="application/json">{state}</script>'.encode()

    def client() -> FotmobClient:
        return FotmobClient(
            access_approved=True,
            transport=Refusing(),
            web_transport=Pages(),
            web_league_ids=lambda _: ["990047", "990048"],
            web_min_interval_seconds=0,
        )

    # The sync commits as it goes, so it runs in a disposable database.
    with isolated_database() as url, psycopg.connect(url) as c:
        admit_provider(c, "fotmob")
        c.commit()
        sync = OperationalProviderSync(c, tmp_path, provider_code="fotmob")
        result = sync.sync_fotmob(client(), day, day, details_limit=0, live_details_limit=0)
        assert result["acquisition"]["api"] == "REFUSED"
        observed = c.execute(
            """SELECT provider_competition_id, canonical_status, home_score, away_score
               FROM football.product_provider_fixture_observations
               WHERE provider_code = 'fotmob' AND provider_match_id = '990001'"""
        ).fetchone()
        assert observed == ("990047", "FINISHED", 2, 1)
        cooling = c.execute(
            """SELECT next_attempt_at - last_attempt_at > interval '6 days'
               FROM football.product_provider_history_discovery
               WHERE provider_code = 'fotmob' AND resource_name = 'league-page-990048'"""
        ).fetchone()
        assert cooling == (True,)
        assert len(requests) == 3
        assert "https://www.fotmob.com/leagues/990047" in requests
        assert "https://www.fotmob.com/leagues/990048" in requests
        backoff = c.execute(
            """SELECT next_attempt_at - last_attempt_at
               FROM football.product_provider_history_discovery
               WHERE provider_code = 'fotmob' AND resource_name = 'api-access'
                 AND last_error LIKE '%%http_status=401%%'"""
        ).fetchone()
        assert backoff is not None and backoff[0] >= timedelta(minutes=59)
        # The next run neither probes the API nor requests the retained page again.
        second = sync.sync_fotmob(client(), day, day, details_limit=0, live_details_limit=0)
        assert second["acquisition"]["api"] == "COOLING"
        assert requests.count("https://www.fotmob.com/leagues/990047") == 1
        # Routine scope includes the observed league and skips cooling stage IDs.
        budget = SimpleNamespace(before_request=lambda: None, record_http_error=lambda _: None)
        scope = _fotmob_web_options(c, budget)["web_league_ids"]  # type: ignore[arg-type]
        assert "990047" in scope(day) and "990048" not in scope(date.today())
