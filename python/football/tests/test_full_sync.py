"""Full Sync order: API-Football, the other providers, predictions, then FotMob."""

import argparse
import json
import re
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from email.message import Message
from pathlib import Path
from typing import Any, Self, cast
from urllib.error import HTTPError

import psycopg
import pytest
from football.product import cli, full_sync
from football.product.api_football import ApiFootballError
from football.product.history_requests import HistoryDeferred
from football.product.provider_admission import ProviderSuspendedError
from football.product.result_recovery import RECOVERY_PROVIDERS
from football.providers.base import ProviderFetchError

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
        monkeypatch.delenv("MATCHFORGE_PROVIDER_HOLDS", raising=False)
        monkeypatch.setattr("psycopg.connect", lambda *_a, **_k: Connection())
        monkeypatch.setattr(cli, "_full_sync_pressure", lambda _url: None)
        # As in operation: SoccerVital is admitted for staging only.
        monkeypatch.setattr(
            cli, "_feeds_forecasts", lambda _connection, code: code != "soccervital"
        )
        monkeypatch.setattr(full_sync, "POLL_SECONDS", 0.01)
        monkeypatch.setattr(full_sync, "BACKOFF_INITIAL_SECONDS", 0.01)

    def _replace_sync_classes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        harness = self

        class Product:
            progress: object = None

            def __init__(self, *_args: object, **_kwargs: object) -> None:
                pass

            def run(self, _day: date, **kwargs: object) -> Any:
                assert kwargs["refresh"] is False and kwargs["process_history"] is False
                return harness.call("mvp", {"fixtures_from_history": 1})

            def process_history(self, _concurrency: int) -> Any:
                return harness.call("api_football_history", {"history_queue_total": 7})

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


def test_independent_providers_run_at_once_and_fotmob_runs_last(sync: FullSync) -> None:
    # Every one of these must be inside its step at the same moment to pass.
    together = threading.Barrier(4, timeout=10)

    def concurrent() -> dict[str, int]:
        together.wait()
        return {"attempted_requests": 1, "successful_requests": 1}

    for name in ("api_football_history", "openfootball", "soccerway", "pitchapi"):
        sync.behaviour[name] = concurrent

    result = sync.run()

    assert sync.started()[0] == "mvp"
    assert sync.position("end", "mvp") < min(sync.position("start", name) for name in FAST)
    # The two archives share one sync lane, so they never overlap.
    assert sync.position("end", "openfootball") < sync.position("start", "football_data_uk")
    for name in FAST - {"soccervital"}:
        assert sync.position("end", name) < sync.position("start", "forecasts")
    # SoccerVital's fixtures and predictions come from one site, read one at a time.
    assert sync.position("end", "soccervital") < sync.position("start", "external_predictions")
    # Nothing follows FotMob except its own mapping work; no prediction runs twice.
    assert sync.started()[-3:] == ["repair", "fotmob", "converge"]
    assert sync.position("end", "external_predictions") < sync.position("start", "repair")
    assert sync.started().count("forecasts") == 1

    assert result["status"] == "COMPLETED"
    assert result["pipeline"]["outcome"] == "SUCCEEDED"
    assert [stage["name"] for stage in result["pipeline"]["stages"]] == [
        "API_FOOTBALL",
        "FAST_PROVIDERS",
        "EXTERNAL_PREDICTIONS",
        "INTERNAL_PREDICTIONS",
        "FOTMOB",
    ]
    assert steps(result)["late_forecasts"]["status"] == "SKIPPED"
    assert result["mvp"]["fixtures_from_history"] == 3
    assert result["forecasts_created"] == 3
    assert sync.windows == {
        "pitchapi": (FROM, TO),
        "soccervital": (FROM, TO),
        "fotmob": (FROM, TO),
    }
    # The Soccerway lane keeps the far lookahead while it runs on its own schedule.
    assert sync.soccerway_options == {"incremental": True}


def test_every_provider_the_api_can_sync_has_a_full_sync_step() -> None:
    source = Path(__file__).parents[3] / "go/api/internal/app/provider_permission.go"
    declared = re.search(r"var syncProviders = \[\]string\{([^}]*)\}", source.read_text())
    assert declared is not None
    registry = set(re.findall(r'"(\w+)"', declared.group(1)))
    codes = {provider.code for provider in cli.full_sync_providers()}
    assert codes == registry
    assert {*RECOVERY_PROVIDERS} <= codes | {"api_football"}


def test_disabled_providers_are_not_read(sync: FullSync, monkeypatch: pytest.MonkeyPatch) -> None:
    disabled = {"fotmob", "pitchapi", "soccerway", "soccervital"}
    for name in disabled:
        monkeypatch.setenv(f"MATCHFORGE_{name.upper()}_ENABLED", "false")

    result = sync.run()

    assert result["operational_providers"] == {}
    assert not disabled & set(sync.started())
    assert {steps(result)[name]["status"] for name in disabled} == {"SKIPPED"}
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

    assert result["status"] == "COMPLETED_WITH_ERRORS"
    assert result["pipeline"]["outcome"] == "PARTIAL"
    assert {name: step["status"] for name, step in steps(result).items()} == {
        "mvp": "FAILED",
        "api_football_history": "SUCCEEDED",
        "openfootball": "SKIPPED",
        "football_data_uk": "SUCCEEDED",
        "soccerway": "FAILED",
        "pitchapi": "SUCCEEDED",
        "soccervital": "FAILED",
        "fixture_history": "SUCCEEDED",
        "external_predictions": "SUCCEEDED",
        "forecasts": "SUCCEEDED",
        "late_forecasts": "SKIPPED",
        "fotmob": "FAILED",
    }
    assert set(result["errors"]) == {"mvp", "soccerway", "soccervital", "fotmob"}
    # A refusal or a defect is never repeated.
    assert sync.started().count("fotmob") == 1
    # The refreshed predictions stand, and say what they were made without.
    assert result["forecasts_created"] == 3
    assert (
        steps(result)["forecasts"]["detail"] == "started without: API-Football fixtures, Soccerway"
    )


def test_forecasts_are_deferred_when_no_input_could_be_refreshed(sync: FullSync) -> None:
    # The archives succeed from their cache, which says nothing about current fixtures.
    for name in ("mvp", "soccerway", "pitchapi"):
        sync.behaviour[name] = fail(ValueError("refused"))

    result = sync.run()

    assert "forecasts" not in sync.started()
    assert steps(result)["forecasts"]["status"] == "DEFERRED"
    assert "API-Football fixtures" in steps(result)["forecasts"]["detail"]
    assert "fotmob" in sync.started()


def test_failed_prediction_refresh_fails_the_pipeline(sync: FullSync) -> None:
    sync.behaviour["forecasts"] = fail(ValueError("model artifact unreadable"))

    result = sync.run()

    assert result["pipeline"]["outcome"] == "FAILED"
    assert "fotmob" in sync.started()


def test_predictions_do_not_wait_for_a_slow_input_and_run_again_when_it_arrives(
    sync: FullSync, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_FULL_SYNC_INPUT_WAIT", timedelta(seconds=0.2))
    predicted = threading.Event()

    def forecasts() -> int:
        predicted.set()
        return 3

    def history() -> dict[str, int]:
        # The queue ends only after the first forecasts, so waiting for it would hang.
        assert predicted.wait(10)
        return {"history_queue_total": 7}

    sync.behaviour |= {"forecasts": forecasts, "api_football_history": history}

    result = sync.run()

    assert steps(result)["forecasts"]["detail"] == (
        "started without: API-Football history queue, Fixtures from history"
    )
    assert steps(result)["late_forecasts"]["status"] == "SUCCEEDED"
    assert sync.started().count("forecasts") == 2
    assert sync.started()[-2:] == ["fotmob", "converge"]
    assert result["mvp"]["history_queue_total"] == 7


def test_forecasts_do_not_wait_for_a_provider_they_cannot_read(sync: FullSync) -> None:
    predicted = threading.Event()

    def forecasts() -> int:
        predicted.set()
        return 3

    def soccervital() -> dict[str, int]:
        assert predicted.wait(10)
        return {"attempted_requests": 2, "successful_requests": 2}

    sync.behaviour |= {"forecasts": forecasts, "soccervital": soccervital}

    result = sync.run()

    assert steps(result)["soccervital"]["status"] == "SUCCEEDED"
    assert steps(result)["forecasts"]["detail"] is None


def test_lock_timeouts_are_retried_with_backoff(sync: FullSync) -> None:
    answers = iter([psycopg.errors.QueryCanceled("statement timeout"), None])

    def fotmob() -> dict[str, int]:
        if (error := next(answers)) is not None:
            raise error
        return {"canonical_fixtures_created": 4}

    sync.behaviour["fotmob"] = fotmob

    result = sync.run()

    assert steps(result)["fotmob"]["status"] == "SUCCEEDED"
    assert steps(result)["fotmob"]["attempts"] == 2
    assert result["errors"] == {}


def test_retries_are_bounded(sync: FullSync) -> None:
    sync.behaviour["pitchapi"] = fail(psycopg.errors.LockNotAvailable("lock timeout"))

    result = sync.run()

    assert sync.started().count("pitchapi") == full_sync.MAX_ATTEMPTS
    assert steps(result)["pitchapi"]["status"] == "FAILED"


@pytest.mark.parametrize(("code", "again"), [(401, False), (403, False), (429, False), (503, True)])
def test_refusals_are_not_transient(code: int, again: bool) -> None:
    error = RuntimeError("provider HTTP error")
    error.__cause__ = HTTPError("https://provider.test", code, "", Message(), None)
    assert full_sync.transient(error) is again


@pytest.mark.parametrize(
    ("status", "again"), [("503", True), ("none", True), ("403", False), ("429", False)]
)
def test_pooled_transport_errors_are_classified_by_their_message(status: str, again: bool) -> None:
    error = ProviderFetchError(f"provider fetch failed: attempt 3/3; http_status={status}")
    assert full_sync.transient(error) is again


def test_retry_delay_grows_within_its_bounds() -> None:
    for attempts, ceiling in ((1, 30), (2, 60), (3, 120), (9, 300)):
        assert ceiling / 2 <= full_sync.retry_delay(attempts) <= ceiling


def test_a_provider_hold_is_respected_and_reported(
    sync: FullSync, monkeypatch: pytest.MonkeyPatch
) -> None:
    until = datetime.now(UTC) + timedelta(hours=3)
    monkeypatch.setenv("MATCHFORGE_PROVIDER_HOLDS", json.dumps({"fotmob": until.isoformat()}))
    sync.behaviour["pitchapi"] = fail(HistoryDeferred("PROVIDER_RETRY_AFTER", until))

    result = sync.run()

    assert "fotmob" not in sync.started()
    for name in ("fotmob", "pitchapi"):
        assert steps(result)[name]["status"] == "DEFERRED"
        assert steps(result)[name]["next_retry_at"] == until.isoformat()
    assert result["pipeline"]["outcome"] == "PARTIAL"
    assert result["errors"] == {}


def test_a_step_displaced_by_its_schedule_goes_back_to_the_queue(sync: FullSync) -> None:
    until = datetime.now(UTC) + timedelta(hours=1)
    answers = iter([HistoryDeferred("LIVE_SYNC_HAS_PRIORITY", until), None])

    def fotmob() -> dict[str, int]:
        if (error := next(answers)) is not None:
            raise error
        return {"canonical_fixtures_created": 4}

    sync.behaviour["fotmob"] = fotmob

    assert steps(sync.run())["fotmob"]["status"] == "SUCCEEDED"


def test_fewer_steps_run_at_once_under_pressure(
    sync: FullSync, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_full_sync_pressure", lambda _url: "sessions wait for locks")

    result = sync.run()

    running = peak = 0
    for event, _name in sync.events:
        running += 1 if event == "start" else -1
        peak = max(peak, running)
    assert peak <= full_sync.PRESSURED_CONCURRENCY
    assert result["pipeline"]["outcome"] == "SUCCEEDED"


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

    assert sync.started()[0] == "pitchapi"
    assert {"external_predictions", "forecasts"} <= set(sync.started())
    assert not {"mvp", "soccerway", "soccervital"} & set(sync.started())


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
    ("status", "parameters", "joined"),
    [
        ("SUCCEEDED", {"from_date": "2026-10-08"}, True),
        ("SUCCEEDED", {"from_date": "2026-10-09"}, False),
        ("SUCCEEDED", {"from_date": "2026-10-08", "competition": "47"}, False),
        ("FAILED", {"from_date": "2026-10-08"}, False),
    ],
)
def test_a_busy_lane_is_joined_only_when_it_did_the_same_work(
    status: str, parameters: dict[str, str], joined: bool
) -> None:
    until = date(2026, 10, 10)
    connection = Connection(
        [(RUN,), ("RUNNING", until, parameters), (status, until, parameters), None]
    )
    gate = full_sync.LaneGate(lambda: cast(Any, connection), "FOTMOB_SYNC", (FROM, TO))

    assert isinstance(gate(), full_sync.Hold)
    assert isinstance(gate(), full_sync.Hold)
    assert gate() == ({"status": "JOINED", "run_id": RUN} if joined else None)


def _one_step(gate: full_sync.Gate, patience: timedelta) -> dict[str, Any]:
    pipeline = full_sync.FullSyncPipeline(
        [("S", "Stage")],
        [
            full_sync.FullSyncStep(
                "pitchapi",
                "PitchAPI",
                "S",
                lambda: pytest.fail("a busy lane must not be duplicated"),
                gate=gate,
                patience=patience,
            )
        ],
        window=(FROM, TO),
        publish=lambda _record: None,
    )
    pipeline.run()
    return cast(dict[str, Any], pipeline.record()["stages"][0]["steps"][0])


def test_a_lane_that_never_ends_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(full_sync, "POLL_SECONDS", 0.01)

    step = _one_step(lambda: full_sync.Hold("its lane is busy"), timedelta(seconds=0.05))

    assert (step["status"], step["detail"]) == ("TIMED_OUT", "gave up waiting: its lane is busy")


def test_waiting_for_a_slot_does_not_use_up_patience(
    sync: FullSync, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One slot, held for longer than the next step may wait for its busy lane.
    monkeypatch.setattr(full_sync, "MAX_CONCURRENCY", 1)
    monkeypatch.setattr(full_sync, "PRESSURED_CONCURRENCY", 1)
    lane = iter([full_sync.Hold("its lane is busy"), None])
    blocker = threading.Event()

    def step(name: str, operation: Callable[[], Any], **options: Any) -> full_sync.FullSyncStep:
        return full_sync.FullSyncStep(
            name, name, "S", lambda: full_sync.StepResult(operation()), **options
        )

    pipeline = full_sync.FullSyncPipeline(
        [("S", "Stage")],
        [
            step("slow", lambda: blocker.wait(0.4)),
            step("quick", dict, gate=lambda: next(lane), patience=timedelta(seconds=0.2)),
        ],
        window=(FROM, TO),
        publish=lambda _record: None,
    )
    pipeline.run()

    assert pipeline.record()["outcome"] == "SUCCEEDED"


def test_steps_may_only_need_earlier_steps() -> None:
    step = full_sync.FullSyncStep("a", "A", "S", lambda: full_sync.StepResult(None), after=("b",))
    with pytest.raises(ValueError, match="not declared before it"):
        full_sync.FullSyncPipeline(
            [("S", "Stage")], [step], window=(FROM, TO), publish=lambda _record: None
        )


def test_steps_say_why_they_did_not_run_and_what_they_read(
    sync: FullSync, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MATCHFORGE_PITCHAPI_ENABLED", "false")
    until = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    monkeypatch.setenv("MATCHFORGE_PROVIDER_HOLDS", json.dumps({"soccervital": until}))
    sync.behaviour["openfootball"] = fail(
        ProviderSuspendedError("openfootball", "suspended (INTEGRITY)")
    )
    sync.behaviour["fotmob"] = lambda: {"fetched": 9, "matched": 7}

    found = steps(sync.run())

    reasons = {name: (step["status"], step["reason"]) for name, step in found.items()}
    assert reasons["pitchapi"] == ("SKIPPED", "DISABLED")
    assert reasons["openfootball"] == ("SKIPPED", "SUSPENDED")
    assert reasons["soccervital"] == ("DEFERRED", "UNAVAILABLE")
    assert reasons["soccerway"] == ("SUCCEEDED", None)
    assert found["fotmob"]["records"] == {"acquired": 9, "processed": 7}
    assert found["fotmob"]["sync_type"] == "FOTMOB_SYNC"
    assert found["fixture_history"]["sync_type"] is None


def test_api_football_runs_first_and_both_its_steps_can_be_retried(sync: FullSync) -> None:
    result = sync.run()

    first = result["pipeline"]["stages"][0]
    assert first["name"] == "API_FOOTBALL"
    assert [step["name"] for step in first["steps"]] == ["mvp", "api_football_history"]
    # No other provider starts before API-Football's fixtures have ended.
    others = [name for name in sync.started() if name not in {"mvp", "api_football_history"}]
    assert all(sync.position("end", "mvp") < sync.position("start", name) for name in others)
    # A manual MVP_SYNC reads the fixtures and works through the history queue.
    found = steps(result)
    assert found["mvp"]["sync_type"] == found["api_football_history"]["sync_type"] == "MVP_SYNC"


@pytest.mark.parametrize(
    ("value", "records"),
    [
        (3, (None, 3)),
        ({"summary": {"fetched": 5, "mapped": 4}, "status": "COMPLETED"}, (5, 4)),
        ({"matches_parsed": 8, "matches_inserted": 2, "matches_existing": 6}, (8, 8)),
        ({"sources": [{"detected": 4, "parsed": 3}, {"detected": 1, "parsed": 1}]}, (5, 4)),
        ({"fixtures": 12}, (12, 12)),
    ],
)
def test_record_counts_are_read_from_each_kind_of_result(
    value: object, records: tuple[int | None, int]
) -> None:
    assert full_sync.step_records(value) == {"acquired": records[0], "processed": records[1]}


def test_a_result_without_counts_claims_none() -> None:
    assert full_sync.step_records({"status": "COMPLETED"}) is None
    assert full_sync.step_records(None) is None
