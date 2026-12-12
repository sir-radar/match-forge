"""Full Sync order: API-Football, the other providers, predictions, then FotMob."""

import argparse
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Self, cast

import pytest
from football.product import cli, full_sync
from football.product.api_football import ApiFootballError
from football.product.history_requests import HistoryDeferred
from football.product.provider_admission import ProviderSuspendedError

FAST = {"openfootball", "football_data_uk", "soccerway", "pitchapi", "soccervital"}
FROM, TO = date(2026, 10, 8), date(2026, 10, 9)


class Rows:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.row = row

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.row


class Connection:
    """A connection on which no provider lane is busy unless ``rows`` says so."""

    def __init__(self, rows: list[tuple[Any, ...] | None] | None = None) -> None:
        self.rows = rows or []

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_error: object) -> None:
        pass

    def execute(self, *_args: object) -> Rows:
        return Rows(self.rows.pop(0) if self.rows else None)

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass


class FullSync:
    """Runs ``sync-all`` with every provider replaced by a recorded stand-in."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.events: list[tuple[str, str]] = []
        self.behaviour: dict[str, Callable[[], Any]] = {}
        self.windows: dict[str, tuple[date, date]] = {}
        self.soccerway_options: dict[str, object] = {}
        self._lock = threading.Lock()
        self._replace_sync_classes(monkeypatch)
        self._replace_providers(monkeypatch)
        for name in ("FOTMOB", "PITCHAPI", "SOCCERWAY", "SOCCERVITAL"):
            monkeypatch.setenv(f"MATCHFORGE_{name}_ENABLED", "true")
        monkeypatch.setenv("API_FOOTBALL_API_KEY", "test-key")
        monkeypatch.delenv("MATCHFORGE_SOCCERWAY_FIXTURES_INTERVAL", raising=False)
        monkeypatch.delenv("MATCHFORGE_SYNC_RUN_ID", raising=False)
        monkeypatch.setattr("psycopg.connect", lambda *_a, **_k: Connection())

    def _replace_sync_classes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        harness = self

        class Product:
            progress: object = None

            def __init__(self, *_args: object, **_kwargs: object) -> None:
                pass

            def run(self, _day: date, **kwargs: object) -> Any:
                assert kwargs["refresh"] is False
                return harness.call("mvp", {"fixtures_from_history": 1})

            def backfill_fixtures_from_history(self, *_args: object) -> Any:
                return harness.call("fixture_history", 2)

            def refresh_forecasts(self, *, commit_batches: bool = False) -> Any:
                assert commit_batches
                return harness.call("forecasts", 3)

        class Operational:
            progress: object = None

            def __init__(self, *_args: object, provider_code: str, **_kwargs: object) -> None:
                pass

            def sync_fotmob(self, _client: object, start: date, end: date) -> Any:
                harness.windows["fotmob"] = (start, end)
                return harness.call("fotmob", {"canonical_fixtures_created": 4})

            def sync_pitchapi(self, _client: object, start: date, end: date) -> Any:
                harness.windows["pitchapi"] = (start, end)
                return harness.call("pitchapi", {"inserted": 1})

        monkeypatch.setattr(cli, "_product_sync", lambda: Product)
        monkeypatch.setattr(cli, "OperationalProviderSync", Operational)
        monkeypatch.setattr(cli, "_live_fotmob_client", lambda *_a, **_k: object())
        monkeypatch.setattr(cli, "_live_pitchapi_client", lambda *_a, **_k: object())
        monkeypatch.setattr(cli, "_soccervital_sync", lambda *_a: (Product(), object()))
        monkeypatch.setattr(cli, "_soccerway_sync", lambda *_a, **_k: (Product(), object()))

    def _replace_providers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        harness = self

        def soccervital(_sync: object, _client: object, start: date, end: date) -> Any:
            harness.windows["soccervital"] = (start, end)
            return harness.call("soccervital", {"attempted_requests": 2, "successful_requests": 2})

        def soccerway(*_args: object, **options: object) -> Any:
            harness.soccerway_options = options
            return harness.call("soccerway", {"status": "COMPLETED"})

        def external(args: argparse.Namespace) -> tuple[dict[str, object], int]:
            assert args.from_date == FROM and args.source is None
            return cast(
                tuple[dict[str, object], int],
                harness.call("external_predictions", ({"status": "COMPLETED"}, 0)),
            )

        monkeypatch.setattr(cli, "sync_soccervital", soccervital)
        monkeypatch.setattr(cli, "acquire_soccerway_fixtures", soccerway)
        monkeypatch.setattr(cli, "_openfootball", lambda *_a: harness.call("openfootball", {}))
        monkeypatch.setattr(
            cli, "_football_data_uk", lambda *_a: harness.call("football_data_uk", {})
        )
        monkeypatch.setattr(cli, "_external_collection_summary", external)
        monkeypatch.setattr(
            cli, "repair_retained_mappings", lambda *_a: harness.call("repair", {"repaired": 1})
        )
        monkeypatch.setattr(
            cli, "converge_all_providers", lambda *_a: harness.call("converge", {"bound": 1})
        )

    def call(self, name: str, default: Any) -> Any:
        with self._lock:
            self.events.append(("start", name))
        try:
            return self.behaviour[name]() if name in self.behaviour else default
        finally:
            with self._lock:
                self.events.append(("end", name))

    def run(self) -> dict[str, Any]:
        args = argparse.Namespace(
            database_url="postgresql://test",
            data_root=Path("data"),
            date=TO,
            from_date=FROM,
            history_concurrency=1,
        )
        return cast(dict[str, Any], cli._sync_all(cast(Any, Connection()), args))

    def started(self) -> list[str]:
        return [name for event, name in self.events if event == "start"]

    def position(self, event: str, name: str) -> int:
        return self.events.index((event, name))


@pytest.fixture
def sync(monkeypatch: pytest.MonkeyPatch) -> FullSync:
    return FullSync(monkeypatch)


def steps(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["name"]: s for stage in result["pipeline"]["stages"] for s in stage["steps"]}


def fail(error: Exception) -> Callable[[], Any]:
    def operation() -> Any:
        raise error

    return operation


def test_full_sync_runs_its_stages_in_order_and_fast_providers_at_once(sync: FullSync) -> None:
    # Every independent provider must be inside its step at the same moment to pass.
    together = threading.Barrier(4, timeout=10)

    def concurrent() -> dict[str, int]:
        together.wait()
        return {"attempted_requests": 1, "successful_requests": 1}

    for name in ("openfootball", "soccerway", "pitchapi", "soccervital"):
        sync.behaviour[name] = concurrent

    result = sync.run()

    assert sync.started()[0] == "mvp"
    fast_start = min(sync.position("start", name) for name in FAST)
    fast_end = max(sync.position("end", name) for name in FAST)
    assert sync.position("end", "mvp") < fast_start
    # The two archives share one sync lane, so they never overlap.
    assert sync.position("end", "openfootball") < sync.position("start", "football_data_uk")
    assert fast_end < sync.position("start", "fixture_history")
    # Nothing follows FotMob except its own mapping work; no prediction runs twice.
    assert sync.started()[len(FAST) + 1 :] == [
        "fixture_history",
        "external_predictions",
        "forecasts",
        "repair",
        "fotmob",
        "converge",
    ]
    assert sync.position("end", "external_predictions") < sync.position("start", "forecasts")
    assert sync.position("end", "forecasts") < sync.position("start", "repair")

    assert result["status"] == "COMPLETED"
    assert result["pipeline"]["outcome"] == "SUCCEEDED"
    assert [stage["name"] for stage in result["pipeline"]["stages"]] == [
        "API_FOOTBALL",
        "FAST_PROVIDERS",
        "EXTERNAL_PREDICTIONS",
        "INTERNAL_PREDICTIONS",
        "FOTMOB",
    ]
    assert all(step["duration_seconds"] is not None for step in steps(result).values())
    assert result["mvp"]["fixtures_from_history"] == 3
    assert result["forecasts_created"] == 3
    assert sync.windows == {
        "pitchapi": (FROM, TO),
        "soccervital": (FROM, TO),
        "fotmob": (FROM, TO),
    }
    # The Soccerway lane keeps the far lookahead while it runs on its own schedule.
    assert sync.soccerway_options == {"incremental": True}


def test_disabled_providers_are_left_out(sync: FullSync, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("FOTMOB", "PITCHAPI", "SOCCERWAY", "SOCCERVITAL"):
        monkeypatch.setenv(f"MATCHFORGE_{name}_ENABLED", "false")

    result = sync.run()

    assert result["operational_providers"] == {}
    assert result["pipeline"]["stages"][-1]["status"] == "SKIPPED"
    assert result["pipeline"]["outcome"] == "SUCCEEDED"


def test_provider_failures_are_reported_and_do_not_stop_the_rest(sync: FullSync) -> None:
    sync.behaviour |= {
        "mvp": fail(ApiFootballError("request limit reached")),
        "openfootball": fail(ProviderSuspendedError("openfootball", "suspended (INTEGRITY)")),
        # An unexpected error in one thread must not take the other providers with it.
        "soccerway": fail(RuntimeError("parser broke")),
        "soccervital": lambda: {"attempted_requests": 2, "successful_requests": 0},
        "fotmob": fail(ValueError("FotMob 401")),
    }

    result = sync.run()

    assert {"pitchapi", "external_predictions", "forecasts", "fotmob"} <= set(sync.started())
    assert result["status"] == "COMPLETED_WITH_ERRORS"
    assert result["pipeline"]["outcome"] == "PARTIAL"
    assert {name: step["status"] for name, step in steps(result).items()} == {
        "mvp": "FAILED",
        "openfootball": "SKIPPED",
        "football_data_uk": "SUCCEEDED",
        "soccerway": "FAILED",
        "pitchapi": "SUCCEEDED",
        "soccervital": "FAILED",
        "fixture_history": "SUCCEEDED",
        "external_predictions": "SUCCEEDED",
        "forecasts": "SUCCEEDED",
        "fotmob": "FAILED",
    }
    assert set(result["errors"]) == {"mvp", "soccerway", "soccervital", "fotmob"}
    # FotMob failing last leaves the refreshed predictions as they were reported.
    assert result["forecasts_created"] == 3


def test_failed_prediction_refresh_fails_the_pipeline(sync: FullSync) -> None:
    sync.behaviour["forecasts"] = fail(ValueError("model artifact unreadable"))

    result = sync.run()

    assert result["pipeline"]["outcome"] == "FAILED"
    assert "fotmob" in sync.started()


def test_live_sync_priority_is_reported_as_deferred(sync: FullSync) -> None:
    until = datetime(2026, 10, 9, 12, tzinfo=UTC)
    sync.behaviour["fotmob"] = fail(HistoryDeferred("LIVE_SYNC_HAS_PRIORITY", until))

    result = sync.run()

    assert steps(result)["fotmob"]["status"] == "DEFERRED"
    assert result["pipeline"]["outcome"] == "PARTIAL"
    assert result["errors"] == {}


def _retry(
    sync: FullSync, monkeypatch: pytest.MonkeyPatch, previous: dict[str, Any]
) -> dict[str, Any]:
    sync.events.clear()
    sync.behaviour.clear()
    monkeypatch.setattr(cli, "previous_pipeline", lambda *_args: previous)
    return sync.run()


def test_retry_after_a_fotmob_failure_repeats_only_fotmob(
    sync: FullSync, monkeypatch: pytest.MonkeyPatch
) -> None:
    sync.behaviour["fotmob"] = fail(ValueError("FotMob 401"))
    first = sync.run()

    result = _retry(sync, monkeypatch, first["pipeline"])

    assert sync.started() == ["repair", "fotmob", "converge"]
    assert result["pipeline"]["outcome"] == "SUCCEEDED"
    assert steps(result)["mvp"]["reused"] is True


def test_retry_refreshes_predictions_again_after_new_data(
    sync: FullSync, monkeypatch: pytest.MonkeyPatch
) -> None:
    sync.behaviour["pitchapi"] = fail(ValueError("PitchAPI 503"))
    first = sync.run()

    _retry(sync, monkeypatch, first["pipeline"])

    assert sync.started() == ["pitchapi", "fixture_history", "external_predictions", "forecasts"]


@pytest.mark.parametrize("stale", ["window", "age"])
def test_retry_repeats_everything_when_the_earlier_data_does_not_apply(
    sync: FullSync, monkeypatch: pytest.MonkeyPatch, stale: str
) -> None:
    previous = sync.run()["pipeline"]
    if stale == "window":
        previous["window"]["date"] = "2026-10-08"
    else:
        old = (datetime.now(UTC) - full_sync.RESUME_WINDOW - timedelta(minutes=1)).isoformat()
        for stage in previous["stages"]:
            for step in stage["steps"]:
                step["finished_at"] = old

    _retry(sync, monkeypatch, previous)

    assert {"mvp", "forecasts", "fotmob"} | FAST <= set(sync.started())


RUN = "10000000-0000-4000-8000-000000000001"


@pytest.mark.parametrize(
    ("status", "parameters", "outcome"),
    [
        ("SUCCEEDED", {"from_date": "2026-10-08"}, "JOINED"),
        ("SUCCEEDED", {"from_date": "2026-10-09"}, "ACQUIRED"),
        ("SUCCEEDED", {"from_date": "2026-10-08", "competition": "47"}, "ACQUIRED"),
        ("FAILED", {"from_date": "2026-10-08"}, "ACQUIRED"),
    ],
)
def test_a_busy_lane_is_joined_only_when_it_did_the_same_work(
    monkeypatch: pytest.MonkeyPatch, status: str, parameters: dict[str, str], outcome: str
) -> None:
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    connection = Connection([(RUN, date(2026, 10, 10), parameters), ("RUNNING",), (status,)])

    result = full_sync.acquire_or_join(
        cast(Any, connection),
        "FOTMOB_SYNC",
        (FROM, TO),
        lambda: {"status": "ACQUIRED"},
        wait=timedelta(minutes=1),
        report=lambda _phase: None,
    )

    assert result["status"] == outcome


def test_a_lane_that_never_ends_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter(range(0, 1000, 40))
    monkeypatch.setattr("time.monotonic", lambda: next(clock))
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    connection = Connection([(RUN, TO, {}), *[("RUNNING",)] * 10])

    result = full_sync.acquire_or_join(
        cast(Any, connection),
        "PITCHAPI_SYNC",
        (FROM, TO),
        lambda: pytest.fail("a busy lane must not be duplicated"),
        wait=timedelta(minutes=1),
        report=lambda _phase: None,
    )

    assert result["status"] == "TIMED_OUT"
    assert cli._structured_failures(result) == ["its own sync was still running after 1 minutes"]
