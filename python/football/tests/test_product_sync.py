import threading
import time
from collections import deque
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from football.product.api_football import ApiFootballError, ApiResponse, CapabilityStatus
from football.product.cli import build_parser
from football.product.domain import MINIMUM_HISTORY_MATCHES
from football.product.football_data_org import FootballDataResponse
from football.product.sync import ProductSync
from football.product.sync_support import (
    _api_football_score_basis,
    _fixture_sync_dates,
    _football_data_score_basis,
    _history_sync_candidates,
    _season_date_bounds,
)


class _Connection:
    def commit(self) -> None:
        pass


def test_fixture_sync_dates_include_previous_day_for_result_updates() -> None:
    assert _fixture_sync_dates(date(2026, 10, 3)) == (
        date(2026, 10, 2),
        date(2026, 10, 3),
    )


def test_fixture_sync_dates_honor_exact_inclusive_ranges() -> None:
    # Single day (from == to)
    assert _fixture_sync_dates(date(2026, 10, 3), date(2026, 10, 3)) == (date(2026, 10, 3),)
    # Short range spanning 5 days (no silent truncation)
    assert _fixture_sync_dates(date(2026, 10, 3), date(2026, 9, 29)) == (
        date(2026, 9, 29),
        date(2026, 9, 30),
        date(2026, 10, 1),
        date(2026, 10, 2),
        date(2026, 10, 3),
    )
    # Year boundary
    assert _fixture_sync_dates(date(2027, 1, 2), date(2026, 12, 30)) == (
        date(2026, 12, 30),
        date(2026, 12, 31),
        date(2027, 1, 1),
        date(2027, 1, 2),
    )
    # Leap day boundary
    assert _fixture_sync_dates(date(2024, 3, 1), date(2024, 2, 28)) == (
        date(2024, 2, 28),
        date(2024, 2, 29),
        date(2024, 3, 1),
    )
    # Long range (30 days)
    long_range = _fixture_sync_dates(date(2026, 11, 15), date(2026, 10, 17))
    assert (long_range[0], long_range[-1], len(long_range)) == (
        date(2026, 10, 17),
        date(2026, 11, 15),
        30,
    )


def test_fixture_sync_dates_reject_excessive_range() -> None:
    with pytest.raises(ValueError, match="at most 367 days"):
        _fixture_sync_dates(date(2027, 10, 5), date(2026, 10, 3))


def test_fixture_sync_dates_reject_backfill_start_after_end() -> None:
    with pytest.raises(ValueError, match="fixture backfill start date"):
        _fixture_sync_dates(date(2026, 10, 3), date(2026, 10, 4))


def test_api_football_season_bounds_preserve_valid_dates() -> None:
    assert _season_date_bounds("2026-07-01", "2027-06-30", "39", 2026, UUID(int=1)) == (
        date(2026, 7, 1),
        date(2027, 6, 30),
    )


def test_api_football_season_bounds_reject_malformed_bound(
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert _season_date_bounds("not-a-date", "2027-06-30", "39", 2026, UUID(int=1)) == (
        None,
        date(2027, 6, 30),
    )
    assert "invalid season bounds" in caplog.text


def test_api_football_season_bounds_reject_inverted_range(caplog: pytest.LogCaptureFixture) -> None:
    assert _season_date_bounds("2027-07-01", "2026-06-30", "39", 2026, UUID(int=1)) == (
        None,
        None,
    )
    assert "invalid season bounds" in caplog.text


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("FT", "REGULATION_90"),
        ("AET", "EXTRA_TIME"),
        ("PEN", "PENALTY_SHOOTOUT"),
        ("NS", "UNKNOWN"),
    ],
)
def test_api_football_score_basis(status: str, expected: str) -> None:
    assert _api_football_score_basis(status) == expected


@pytest.mark.parametrize(
    ("duration", "expected"),
    [
        ("REGULAR", "REGULATION_90"),
        ("EXTRA_TIME", "EXTRA_TIME"),
        ("PENALTY_SHOOTOUT", "PENALTY_SHOOTOUT"),
        (None, "UNKNOWN"),
    ],
)
def test_football_data_score_basis(duration: str | None, expected: str) -> None:
    assert _football_data_score_basis({"score": {"duration": duration}}) == expected


def test_history_sync_candidates_prioritize_without_truncating() -> None:
    older = datetime(2026, 10, 1, tzinfo=UTC)
    newer = datetime(2026, 10, 2, tzinfo=UTC)
    leagues = {(39, 2026), (40, 2026), (141, 2026), (999, 2026)}

    selected = _history_sync_candidates(
        leagues,
        {(39, 2026): newer, (40, 2026): older},
    )

    assert selected == [(141, 2026), (999, 2026), (40, 2026), (39, 2026)]


def test_mvp_and_all_sync_use_history_concurrency_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MVP_HISTORY_SYNC_CONCURRENCY", "4")
    parser = build_parser()

    assert parser.parse_args(["sync"]).history_concurrency == 4
    assert parser.parse_args(["sync-all"]).history_concurrency == 4
    assert parser.parse_args(["sync", "--history-concurrency", "2"]).history_concurrency == 2


def test_all_227_history_candidates_are_enqueued() -> None:
    statements: list[tuple[str, tuple[object, ...]]] = []

    class Cursor:
        def __enter__(self) -> "Cursor":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, statement: str, parameters: tuple[object, ...] = ()) -> None:
            statements.append((statement, parameters))

        def fetchone(self) -> tuple[datetime]:
            return (datetime.now(UTC),)

    class Connection:
        def cursor(self) -> Cursor:
            return Cursor()

    candidates = [(league_id, 2026) for league_id in range(1, 228)]
    sync = ProductSync(cast(Any, Connection()), cast(Any, object()), Path("data"), Path("artifact"))

    sync._enqueue_history_jobs(candidates)

    inserted = [parameters for statement, parameters in statements if "INSERT INTO" in statement]
    assert len(inserted) == 227
    assert {parameters[:2] for parameters in inserted} == {
        (str(league_id), 2026) for league_id in range(1, 228)
    }


def test_history_queue_honors_concurrency_and_isolates_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs = deque((UUID(int=league_id), league_id, 2026, 1) for league_id in range(1, 10))
    lock = threading.Lock()
    completed: list[int] = []
    failed: list[int] = []
    batch_started_at: list[datetime] = []

    class Connection:
        def rollback(self) -> None:
            pass

    class Worker:
        connection = Connection()

        def _claim_history_job(self, started_at: datetime) -> tuple[UUID, int, int, int] | None:
            batch_started_at.append(started_at)
            with lock:
                return jobs.popleft() if jobs else None

        def _sync_history_job(self, league_id: int, _season: int) -> tuple[int, int]:
            time.sleep(0.01)
            if league_id == 2:
                raise ValueError("bad competition")
            return league_id, 1

        def _complete_history_job(self, job_id: UUID) -> None:
            completed.append(job_id.int)

        def _retry_history_job(self, *_args: object) -> None:
            raise AssertionError("unexpected retry")

        def _fail_history_job(self, job_id: UUID, _error: Exception) -> None:
            failed.append(job_id.int)

    @contextmanager
    def worker_factory() -> Any:
        yield Worker()

    sync = ProductSync(
        cast(Any, _Connection()),
        cast(Any, object()),
        Path("data"),
        Path("artifact"),
        history_worker_factory=cast(Any, worker_factory),
    )
    monkeypatch.setattr(sync, "_history_queue_total", lambda: 9)
    monkeypatch.setattr(sync, "_database_now", lambda: datetime(2026, 10, 3, tzinfo=UTC))

    result = sync._process_history_queue(3)

    assert result["peak_concurrency"] == 3
    assert result["processed"] == 9
    assert result["succeeded"] == 8
    assert result["failed"] == 1
    assert failed == [2]
    assert sorted(completed) == [1, 3, 4, 5, 6, 7, 8, 9]
    assert len(set(batch_started_at)) == 1


def test_transient_queue_failure_returns_to_pending_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs = deque([(UUID(int=1), 39, 2026, 2)])
    retries: list[tuple[UUID, int, str]] = []

    class Connection:
        def rollback(self) -> None:
            pass

    class Worker:
        connection = Connection()

        def _claim_history_job(
            self, _batch_started_at: datetime
        ) -> tuple[UUID, int, int, int] | None:
            return jobs.popleft() if jobs else None

        def _sync_history_job(self, _league_id: int, _season: int) -> tuple[int, int]:
            raise ApiFootballError("rate limited")

        def _complete_history_job(self, _job_id: UUID) -> None:
            raise AssertionError("unexpected completion")

        def _retry_history_job(self, job_id: UUID, attempt_count: int, error: Exception) -> str:
            retries.append((job_id, attempt_count, str(error)))
            return "RETRY_WAIT"

        def _fail_history_job(self, *_args: object) -> None:
            raise AssertionError("transient failure must not become FAILED")

    @contextmanager
    def worker_factory() -> Any:
        yield Worker()

    sync = ProductSync(
        cast(Any, _Connection()),
        cast(Any, object()),
        Path("data"),
        Path("artifact"),
        history_worker_factory=cast(Any, worker_factory),
    )
    monkeypatch.setattr(sync, "_history_queue_total", lambda: 1)
    monkeypatch.setattr(sync, "_database_now", lambda: datetime(2026, 10, 3, tzinfo=UTC))

    result = sync._process_history_queue(1)

    assert result["pending_retry"] == 1
    assert result["failed"] == 0
    assert retries == [(UUID(int=1), 2, "rate limited")]


def test_history_queue_migration_enforces_states_deduplication_and_recovery() -> None:
    migration = Path(
        "infrastructure/migrations/202610040400_product_history_sync_queue.sql"
    ).read_text()
    implementation = Path("python/football/src/football/product/sync_history.py").read_text()

    assert "job_status IN ('PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED')" in migration
    assert "UNIQUE (provider_competition_id, season)" in migration
    assert "claimed_at < clock_timestamp()" in implementation
    adapter = Path("infrastructure/migrations/202610181800_history_work_execution.sql").read_text()
    assert "FOR UPDATE SKIP LOCKED" in adapter
    assert "next_attempt_at" in adapter and "item.available_at" in adapter
    assert "queue.updated_at<batch_started_at" in adapter
    assert "last_status" not in migration


def test_existing_sync_and_history_status_contracts_are_unchanged() -> None:
    sync_runs = Path(
        "infrastructure/migrations/202609300400_historical_backfill_admin_sync.sql"
    ).read_text()
    history_attempts = Path(
        "infrastructure/migrations/202610040200_product_history_sync_attempts.sql"
    ).read_text()

    cancellation = Path(
        "infrastructure/migrations/202610110200_sync_run_cancellation.sql"
    ).read_text()
    assert "status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED')" in sync_runs
    assert "'CANCELLED'" in cancellation
    assert "last_status IN ('STORED', 'EMPTY', 'UNAVAILABLE')" in history_attempts


def test_history_sync_requests_native_season_even_with_legacy_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed_at = datetime(2026, 10, 4, tzinfo=UTC)

    class PrimaryClient:
        def __init__(self) -> None:
            self.seasons: list[int] = []

        def finished_fixtures(self, _league_id: int, season: int) -> ApiResponse:
            self.seasons.append(season)
            row = {
                "fixture": {"id": 1, "date": "2026-09-12T15:00:00Z", "status": {"short": "FT"}},
                "league": {"id": _league_id, "season": season},
            }
            return ApiResponse("/fixtures", observed_at, b"{}", (row,), None)

    class FallbackClient:
        def __init__(self) -> None:
            self.seasons: list[int] = []

        def finished_matches(self, _competition_code: str, season: int) -> FootballDataResponse:
            self.seasons.append(season)
            return FootballDataResponse("/matches", observed_at, b"{}", ())

    monkeypatch.setenv("API_FOOTBALL_MAX_HISTORY_SEASON", "2024")
    client = PrimaryClient()
    fallback = FallbackClient()
    sync = ProductSync(
        cast(Any, _Connection()),
        cast(Any, client),
        Path("data"),
        Path("artifact"),
        cast(Any, fallback),
    )
    snapshot = UUID("10000000-0000-4000-8000-000000000001")
    monkeypatch.setattr(sync, "_local_history_result", lambda *_args: None)
    monkeypatch.setattr(sync, "_history_sufficient", lambda *_args: False)
    monkeypatch.setattr(sync, "_record_response", lambda *_args: snapshot)
    monkeypatch.setattr(sync, "_record_fallback_response", lambda *_args: snapshot)
    monkeypatch.setattr(sync, "_competition_id", lambda *_args: snapshot)
    crosswalks: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        sync, "_fallback_competition_mapping", lambda *args: crosswalks.append(args)
    )
    monkeypatch.setattr(sync, "_store_history", lambda *_args: 1)
    monkeypatch.setattr(sync, "_store_fallback_history", lambda *_args: 0)
    monkeypatch.setattr(sync, "_record_history_sync_attempt", lambda *_args: None)

    result = sync._sync_league_history(39, 2026)

    assert fallback.seasons == [2026, 2025]
    assert crosswalks == [("PL", snapshot, snapshot, observed_at)] * 2
    assert client.seasons == [2026]
    assert result == (snapshot, observed_at, 1)


def test_history_sync_uses_alternate_provider_after_transient_primary_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed_at = datetime(2026, 10, 4, tzinfo=UTC)

    class PrimaryClient:
        def finished_fixtures(self, _league_id: int, _season: int) -> ApiResponse:
            raise ApiFootballError("temporary timeout")

    class FallbackClient:
        def finished_matches(self, _competition_code: str, season: int) -> FootballDataResponse:
            assert season == 2026
            return FootballDataResponse("/matches", observed_at, b"{}", ({"id": 1},))

    sync = ProductSync(
        cast(Any, _Connection()),
        cast(Any, PrimaryClient()),
        Path("data"),
        Path("artifact"),
        cast(Any, FallbackClient()),
    )
    snapshot = UUID("10000000-0000-4000-8000-000000000001")
    monkeypatch.setattr(sync, "_local_history_result", lambda *_args: None)
    monkeypatch.setattr(sync, "_history_sufficient", lambda *_args: True)
    monkeypatch.setattr(sync, "_record_fallback_response", lambda *_args: snapshot)
    monkeypatch.setattr(sync, "_competition_id", lambda *_args: snapshot)
    crosswalks: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        sync, "_fallback_competition_mapping", lambda *args: crosswalks.append(args)
    )
    monkeypatch.setattr(sync, "_store_fallback_history", lambda *_args: 1)
    monkeypatch.setattr(sync, "_record_history_sync_attempt", lambda *_args: None)

    assert sync._sync_league_history(39, 2026) == (snapshot, observed_at, 1)
    assert crosswalks == [("PL", snapshot, snapshot, observed_at)]


def test_history_sync_records_plan_restriction_as_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts: list[tuple[object, ...]] = []

    class PrimaryClient:
        def finished_fixtures(self, _league_id: int, _season: int) -> ApiResponse:
            raise ApiFootballError(
                "season unavailable on plan",
                capability_status=CapabilityStatus.PLAN_RESTRICTION,
            )

    sync = ProductSync(
        cast(Any, _Connection()),
        cast(Any, PrimaryClient()),
        Path("data"),
        Path("artifact"),
    )
    monkeypatch.setattr(sync, "_local_history_result", lambda *_args: None)
    monkeypatch.setattr(sync, "_history_sufficient", lambda *_args: False)
    monkeypatch.setattr(
        sync,
        "_record_history_sync_attempt",
        lambda *args: attempts.append(args),
    )

    assert sync._sync_league_history(999, 2026) is None
    assert attempts[0][3:] == (
        "UNAVAILABLE",
        ("API_FOOTBALL_REQUESTED", "INSUFFICIENT_HISTORY"),
        (),
    )


def test_history_sync_uses_cross_competition_local_history_for_promoted_team(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed_at = datetime(2026, 10, 4, tzinfo=UTC)
    snapshot = UUID("10000000-0000-4000-8000-000000000001")
    sync = ProductSync(
        cast(Any, _Connection()),
        cast(Any, object()),
        Path("data"),
        Path("artifact"),
    )
    monkeypatch.setattr(sync, "_local_history_result", lambda *_args: (snapshot, observed_at, 0))
    recorded: list[tuple[object, ...]] = []
    monkeypatch.setattr(sync, "_record_history_sync_attempt", lambda *args: recorded.append(args))

    assert sync._sync_league_history(39, 2026) == (snapshot, observed_at, 0)
    assert recorded[0][-2:] == (("LOCAL_HISTORY",), ())


def test_history_sufficiency_counts_previous_competition_matches() -> None:
    class Cursor:
        statement = ""
        parameters: tuple[object, ...] = ()

        def __enter__(self) -> "Cursor":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, statement: str, parameters: tuple[object, ...]) -> None:
            self.statement = statement
            self.parameters = parameters

        def fetchone(self) -> tuple[bool]:
            return (True,)

    cursor = Cursor()

    class Connection:
        def cursor(self) -> Cursor:
            return cursor

    sync = ProductSync(
        cast(Any, Connection()),
        cast(Any, object()),
        Path("data"),
        Path("artifact"),
    )

    assert sync._history_sufficient(39, 2026)
    assert "history.competition_id" not in cursor.statement
    assert cursor.parameters[-1] == MINIMUM_HISTORY_MATCHES


def test_transient_history_failure_does_not_record_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class PrimaryClient:
        def finished_fixtures(self, _league_id: int, _season: int) -> ApiResponse:
            raise ApiFootballError("temporary timeout")

    sync = ProductSync(
        cast(Any, _Connection()),
        cast(Any, PrimaryClient()),
        Path("data"),
        Path("artifact"),
    )
    monkeypatch.setattr(sync, "_local_history_result", lambda *_args: None)
    monkeypatch.setattr(sync, "_history_sufficient", lambda *_args: False)
    recorded: list[tuple[object, ...]] = []
    monkeypatch.setattr(sync, "_record_history_sync_attempt", lambda *args: recorded.append(args))

    with pytest.raises(ApiFootballError, match="temporary timeout"):
        sync._sync_league_history(999, 2026)
    assert recorded == []


@pytest.mark.parametrize(
    "error",
    (
        ApiFootballError("temporary standings timeout"),
        ApiFootballError(
            "standings unavailable on plan",
            capability_status=CapabilityStatus.PLAN_RESTRICTION,
        ),
    ),
)
def test_history_job_calculates_standings_when_provider_request_fails(
    monkeypatch: pytest.MonkeyPatch, error: ApiFootballError
) -> None:
    snapshot = UUID("10000000-0000-4000-8000-000000000001")
    observed_at = datetime(2026, 10, 4, tzinfo=UTC)

    class PrimaryClient:
        def standings(self, _league_id: int, _season: int) -> ApiResponse:
            raise error

    sync = ProductSync(
        cast(Any, _Connection()),
        cast(Any, PrimaryClient()),
        Path("data"),
        Path("artifact"),
    )
    monkeypatch.setattr(sync, "_sync_league_history", lambda *_args: (snapshot, observed_at, 4))
    monkeypatch.setattr(sync, "_competition_id", lambda *_args: UUID(int=2))
    monkeypatch.setattr(sync, "_fallback_standings", lambda *_args: None)
    monkeypatch.setattr(sync, "_calculate_standings", lambda *_args: 7)

    assert sync._sync_history_job(39, 2026) == (4, 7)


def test_history_storage_deduplicates_cross_provider_fixture_and_keeps_xg_separate() -> None:
    migration = Path("infrastructure/migrations/202609290100_mvp_product.sql").read_text()
    implementation = Path("python/football/src/football/product/sync_storage.py").read_text()

    assert "fixture_id uuid PRIMARY KEY" in migration
    assert "ON CONFLICT (fixture_id) DO NOTHING" in implementation
    assert (
        "home_xg"
        not in implementation.split("def _store_fallback_history", 1)[1].split(
            "def _store_fallback_standings", 1
        )[0]
    )


def test_fixture_sync_includes_stored_future_competitions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sync = ProductSync(
        cast(Any, _Connection()),
        cast(Any, object()),
        Path("data"),
        Path("artifact"),
    )
    monkeypatch.setattr(
        sync, "_store_requested_fixtures", lambda _date, **_kwargs: (1, [(39, 2026)])
    )
    monkeypatch.setattr(sync, "_scheduled_history_leagues", lambda: {(999, 2026)})
    monkeypatch.setattr(sync, "_history_sync_attempts", lambda _leagues: {})

    fixture_count, leagues, _telemetry, _stats = sync._sync_fixtures((date(2026, 10, 4),))

    assert fixture_count == 1
    assert leagues == [(39, 2026), (999, 2026)]


@pytest.mark.parametrize("quota_exhausted", [False, True])
def test_run_uses_history_for_dates_before_live_provider_window(
    monkeypatch: pytest.MonkeyPatch, quota_exhausted: bool
) -> None:
    observed_at = datetime(2026, 10, 3, tzinfo=UTC)
    # Provider permission has its own tests; this fake connection runs no SQL.
    monkeypatch.setattr("football.product.sync.require_provider_permission", lambda *_: None)

    class PrimaryClient:
        def competitions(self) -> ApiResponse:
            if quota_exhausted:
                raise ApiFootballError("API-Football quota exhausted", retry_after=observed_at)
            return ApiResponse("/leagues", observed_at, b"{}", (), None)

    sync = ProductSync(
        cast(Any, _Connection()),
        cast(Any, PrimaryClient()),
        Path("data"),
        Path("artifact"),
    )
    if quota_exhausted:
        sync.history_fallback = cast(Any, object())
    provider_dates: list[date] = []
    history_ranges: list[tuple[date, date]] = []
    monkeypatch.setattr(
        sync,
        "_record_response",
        lambda *_args: UUID("10000000-0000-4000-8000-000000000001"),
    )
    monkeypatch.setattr(sync, "_store_competitions", lambda *_args: 0)

    def sync_fixtures(
        dates: tuple[date, ...], **_kwargs: object
    ) -> tuple[int, list[Any], dict[str, object], Any]:
        from football.product.sync_storage import MappingStats

        provider_dates.extend(dates)
        return 0, [], {}, MappingStats()

    def backfill_fixtures(start: date, end: date, _observed_at: datetime) -> int:
        history_ranges.append((start, end))
        return 0

    monkeypatch.setattr(sync, "_sync_fixtures", sync_fixtures)
    monkeypatch.setattr(sync, "_recover_abandoned_history_jobs", lambda: None)
    monkeypatch.setattr(sync, "_enqueue_history_jobs", lambda _candidates: None)
    monkeypatch.setattr(
        sync,
        "_process_history_queue",
        lambda _concurrency: {
            "total": 0,
            "processed": 0,
            "succeeded": 0,
            "failed": 0,
            "pending_retry": 0,
            "peak_concurrency": 0,
            "history_matches": 0,
            "standings_rows": 0,
        },
    )
    monkeypatch.setattr(sync, "backfill_fixtures_from_history", backfill_fixtures)
    monkeypatch.setattr(sync, "_settle_external_predictions", lambda *_args: 0)
    monkeypatch.setattr(sync, "refresh_forecasts", lambda *_args, **_kwargs: 0)
    monkeypatch.setattr(sync, "_database_now", lambda: datetime(2026, 10, 3, 8, tzinfo=UTC))
    admissions: list[str] = []
    monkeypatch.setattr(
        "football.product.sync.admit_provider_mappings",
        lambda _connection, _root, provider, **_kwargs: admissions.append(provider),
    )

    result = sync.run(date(2026, 10, 3), fixture_from_date=date(2026, 9, 29))

    if quota_exhausted:
        assert result["competition_discovery_error"] == "API-Football quota exhausted"
    assert provider_dates == [
        date(2026, 9, 29),
        date(2026, 9, 30),
        date(2026, 10, 1),
        date(2026, 10, 2),
        date(2026, 10, 3),
    ]
    assert history_ranges == [(date(2026, 9, 29), date(2026, 10, 3))]
    assert admissions == ["api_football", "football_data_org"]


def test_empty_primary_fixture_response_uses_configured_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed_at = datetime(2026, 10, 3, tzinfo=UTC)

    class PrimaryClient:
        def fixtures_for_date(self, _requested_date: date) -> ApiResponse:
            return ApiResponse("/fixtures", observed_at, b"{}", (), None)

    class FallbackClient:
        def fixtures_for_date(self, _requested_date: date) -> FootballDataResponse:
            return FootballDataResponse("/matches", observed_at, b"{}", ({"id": 1},))

    sync = ProductSync(
        cast(Any, None),
        cast(Any, PrimaryClient()),
        Path("data"),
        Path("artifact"),
        cast(Any, FallbackClient()),
    )
    snapshot_id = UUID("10000000-0000-4000-8000-000000000001")
    monkeypatch.setattr(sync, "_record_fallback_response", lambda *_args: snapshot_id)
    monkeypatch.setattr(
        sync,
        "_store_fallback_fixtures",
        lambda rows, snapshot, fetched_at, *, requested_day: (len(rows), [(39, 2026)]),
    )

    assert sync._store_requested_fixtures(date(2026, 10, 3)) == (1, [(39, 2026)])


def test_dated_fixture_write_commits_each_chunk_to_release_identity_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from football.product.sync import FIXTURE_COMMIT_CHUNK

    observed_at = datetime(2026, 11, 15, tzinfo=UTC)
    rows = tuple(
        {"league": {"id": 39, "season": 2026}, "fixture": {"id": index}}
        for index in range(FIXTURE_COMMIT_CHUNK * 2 + 1)
    )
    events: list[str] = []

    class Connection:
        def commit(self) -> None:
            events.append("commit")

    class Client:
        def fixtures_for_date(self, _requested_date: date) -> ApiResponse:
            return ApiResponse("/fixtures", observed_at, b"{}", rows, None)

    sync = ProductSync(cast(Any, Connection()), cast(Any, Client()), Path("data"), Path("artifact"))
    snapshot_id = UUID("10000000-0000-4000-8000-000000000002")
    monkeypatch.setattr(sync, "_record_response", lambda *_args: snapshot_id)

    def store(
        chunk: Any, _snapshot: UUID, _observed: datetime, *, requested_day: date, **_kwargs: object
    ) -> list[Any]:
        assert requested_day == date(2026, 11, 16)
        events.append(f"store:{len(chunk)}")
        return list(chunk)

    def qualify(_fixtures: Any, _snapshot: UUID, _observed: datetime) -> int:
        events.append("qualify")
        return 0

    monkeypatch.setattr(sync, "_store_fixtures", store)
    monkeypatch.setattr(sync, "_qualify_finished_history", qualify)

    count, leagues = sync._store_requested_fixtures(date(2026, 11, 16))

    assert count == len(rows)
    assert leagues == [(39, 2026)]
    chunk = FIXTURE_COMMIT_CHUNK
    assert events == [
        "commit",
        f"store:{chunk}", "qualify", "commit",
        f"store:{chunk}", "qualify", "commit",
        "store:1", "qualify", "commit",
    ]  # fmt: skip


def test_product_sync_reports_phases_through_its_progress_reporter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sync = ProductSync(cast(Any, _Connection()), cast(Any, None), Path("data"), Path("artifact"))
    phases: list[str] = []
    sync.progress = phases.append
    monkeypatch.setattr(sync, "_store_requested_fixtures", lambda _date, **_kwargs: (0, []))
    monkeypatch.setattr(sync, "_scheduled_history_leagues", lambda: set())
    monkeypatch.setattr(sync, "_history_sync_attempts", lambda _leagues: {})

    sync._sync_fixtures((date(2026, 11, 15), date(2026, 11, 16)))

    assert phases == ["Fetching fixtures for 2026-11-15", "Fetching fixtures for 2026-11-16"]


def test_sync_fixtures_reuses_cache_and_stops_cleanly_on_quota_exhaustion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from football.product.api_football_planner import (
        BudgetState,
        DateCoverageState,
        plan_acquisition,
    )

    now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    days = (date(2026, 12, 9), date(2026, 12, 10), date(2026, 12, 11))
    plan = plan_acquisition(
        days,
        now=now,
        budget=BudgetState(0, 100, 10, False, None),
        coverage_by_date={
            date(2026, 12, 9): DateCoverageState(
                day=date(2026, 12, 9),
                last_snapshot_at=datetime(2026, 12, 10, 1, 0, tzinfo=UTC),
                all_fixtures_terminal=True,
                latest_kickoff_at=datetime(2026, 12, 9, 20, 0, tzinfo=UTC),
            )
        },
    )
    sync = ProductSync(cast(Any, _Connection()), cast(Any, None), Path("data"), Path("artifact"))
    replayed: list[date] = []
    fetched: list[date] = []

    def replay(day: date, **_kwargs: object) -> tuple[int, list[tuple[int, int]]]:
        replayed.append(day)
        return 3, [(39, 2026)]

    def fetch(day: date, **_kwargs: object) -> tuple[int, list[tuple[int, int]]]:
        fetched.append(day)
        if day == date(2026, 12, 11):
            raise ApiFootballError("quota exhausted", retry_after=now + timedelta(hours=1))
        return 2, []

    monkeypatch.setattr(sync, "_replay_retained_date_snapshot", replay)
    monkeypatch.setattr(sync, "_store_requested_fixtures", fetch)
    monkeypatch.setattr(sync, "_scheduled_history_leagues", lambda: set())
    monkeypatch.setattr(sync, "_history_sync_attempts", lambda _leagues: {})

    count, leagues, telemetry, _stats = sync._sync_fixtures(days, plan=plan)

    assert count == 3
    assert leagues == [(39, 2026)]
    assert replayed == [date(2026, 12, 9)]
    # 2026-12-11 was prioritized first and hit quota -> 2026-12-10 was skipped without wasted call
    assert fetched == [date(2026, 12, 11)]
    assert telemetry["cached_dates"] == ["2026-12-09"]
    assert telemetry["fetched_dates"] == []
    assert telemetry["skipped_budget_dates"] == ["2026-12-11", "2026-12-10"]


def test_history_job_skips_standings_request_when_snapshot_is_fresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed_at = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)
    standings_calls: list[tuple[int, int]] = []

    class Client:
        def standings(self, league_id: int, season: int) -> ApiResponse:
            standings_calls.append((league_id, season))
            return ApiResponse("/standings", observed_at, b"{}", (), None)

    sync = ProductSync(
        cast(Any, _Connection()), cast(Any, Client()), Path("data"), Path("artifact")
    )
    monkeypatch.setattr(sync, "_sync_league_history", lambda *_args: (UUID(int=1), observed_at, 5))
    monkeypatch.setattr(sync, "_has_fresh_standings_snapshot", lambda _l, _s: True)

    assert sync._sync_history_job(39, 2026) == (5, 0)
    assert standings_calls == []


def test_normalize_standing_scope_distinguishes_league_phase_groups_and_domestic() -> None:
    from football.product.sync_storage import _normalize_standing_scope

    assert _normalize_standing_scope(None, "Premier League", multi_group=False) == ("", "")
    assert _normalize_standing_scope("LEAGUE_STAGE", None, multi_group=False) == (
        "LEAGUE_PHASE",
        "",
    )
    assert _normalize_standing_scope(None, "League Phase", multi_group=False) == (
        "LEAGUE_PHASE",
        "",
    )
    assert _normalize_standing_scope("GROUP_STAGE", "GROUP_A", multi_group=True) == (
        "GROUP",
        "group a",
    )
    assert _normalize_standing_scope(None, "Group B", multi_group=True) == ("GROUP", "group b")
    assert _normalize_standing_scope(None, "North Zone", multi_group=True) == (
        "GROUP",
        "north zone",
    )
    assert _normalize_standing_scope(None, None, multi_group=True) == ("", "")
