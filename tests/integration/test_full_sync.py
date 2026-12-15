"""Full Sync on a real database: live stage record, retry from it, and lane joining."""

import argparse
import contextlib
import os
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import cli, full_sync
from psycopg.types.json import Jsonb

DATABASE_URL = os.environ["TEST_DATABASE_URL"]
TODAY = cli._lagos_today()
STARTED: list[UUID] = []


def _owner() -> psycopg.Connection[Any]:
    """A connection of the API process, which never carries a worker's run identity."""
    return psycopg.connect(DATABASE_URL, autocommit=True, options="")


def _start(parameters: dict[str, Any], sync_type: str = "ALL_DATA") -> UUID:
    run_id = uuid4()
    STARTED.append(run_id)
    with _owner() as owner:
        owner.execute(
            """INSERT INTO football.product_sync_runs
               (run_id,sync_type,status,worker_id,heartbeat_at,parameters,requested_date)
               VALUES (%s,%s,'QUEUED',%s,clock_timestamp(),%s,%s)""",
            (run_id, sync_type, str(run_id), Jsonb(parameters), TODAY),
        )
        owner.execute(
            """UPDATE football.product_sync_runs SET status='RUNNING',
               started_at=clock_timestamp() WHERE run_id=%s""",
            (run_id,),
        )
    return run_id


def _finish(run_id: UUID, status: str, summary: dict[str, Any] | None = None) -> None:
    with _owner() as owner:
        owner.execute(
            """UPDATE football.product_sync_runs SET status=%s,finished_at=clock_timestamp(),
               summary=coalesce(%s,summary),error_message=%s
               WHERE run_id=%s AND status='RUNNING'""",
            (
                status,
                Jsonb(summary) if summary else None,
                "test failure" if status == "FAILED" else None,
                run_id,
            ),
        )


def _pipeline(run_id: UUID) -> dict[str, str]:
    with _owner() as reader:
        row = reader.execute(
            "SELECT summary->'pipeline' FROM football.product_sync_runs WHERE run_id=%s", (run_id,)
        ).fetchone()
    assert row is not None and row[0] is not None
    return {step["name"]: step["status"] for s in row[0]["stages"] for step in s["steps"]}


@pytest.fixture
def providers(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Callable[[], Any]]]:
    """Providers are stand-ins; connections, run rows, guards and lanes are real."""
    behaviour: dict[str, Callable[[], Any]] = {}

    def provider(name: str, default: Any) -> Callable[..., Any]:
        return lambda *_a, **_k: behaviour.get(name, lambda: default)()

    for name in ("FOTMOB", "SOCCERVITAL"):
        monkeypatch.setenv(f"MATCHFORGE_{name}_ENABLED", "true")
    for name in ("PITCHAPI", "SOCCERWAY"):
        monkeypatch.setenv(f"MATCHFORGE_{name}_ENABLED", "false")
    monkeypatch.setattr(cli, "_full_sync_mvp", provider("mvp", {"fixtures_from_history": 0}))
    monkeypatch.setattr(
        cli, "_full_sync_api_football_history", provider("history", {"history_queue_total": 0})
    )
    monkeypatch.setattr(cli, "_full_sync_pressure", lambda _url: None)
    monkeypatch.setattr(full_sync, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(cli, "_openfootball", provider("openfootball", {}))
    monkeypatch.setattr(cli, "_football_data_uk", provider("football_data_uk", {}))
    monkeypatch.setattr(cli, "_soccervital_sync", lambda *_a: (object(), object()))
    monkeypatch.setattr(
        cli,
        "sync_soccervital",
        provider("soccervital", {"attempted_requests": 1, "successful_requests": 1}),
    )
    monkeypatch.setattr(
        cli, "_external_collection_summary", provider("external", ({"status": "COMPLETED"}, 0))
    )
    monkeypatch.setattr(cli, "_refresh", provider("forecasts", 5))
    monkeypatch.setattr(cli, "_repair_mappings", provider("repair", {}))
    monkeypatch.setattr(cli, "_converge_mappings", provider("converge", {}))
    monkeypatch.setattr(cli, "_live_fotmob_client", lambda *_a, **_k: object())
    monkeypatch.setattr(
        cli.OperationalProviderSync, "sync_fotmob", lambda *_a, **_k: provider("fotmob", {})()
    )
    yield behaviour
    with _owner() as owner:
        owner.execute(
            """UPDATE football.product_sync_runs SET status='CANCELLED',
               finished_at=clock_timestamp(),error_message='test ended'
               WHERE status IN ('QUEUED','RUNNING') AND run_id=ANY(%s)""",
            (STARTED,),
        )
        owner.execute("DELETE FROM football.product_sync_runs WHERE run_id=ANY(%s)", (STARTED,))


def _run(run_id: UUID, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    # The identity the API gives every worker process and all its connections.
    monkeypatch.setenv("MATCHFORGE_SYNC_RUN_ID", str(run_id))
    monkeypatch.setenv(
        "PGOPTIONS", f"-c matchforge.sync_run_id={run_id} -c matchforge.sync_worker_id={run_id}"
    )
    args = argparse.Namespace(
        database_url=DATABASE_URL,
        data_root=Path("data"),
        date=TODAY,
        from_date=None,
        history_concurrency=1,
    )
    try:
        with psycopg.connect(DATABASE_URL) as connection:
            return cli._sync_all(connection, args)
    finally:
        monkeypatch.delenv("PGOPTIONS")


def test_stages_are_visible_while_running_and_a_retry_resumes_at_fotmob(
    providers: dict[str, Callable[[], Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = _start({})
    seen: dict[str, dict[str, str]] = {}

    def fotmob() -> Any:
        seen["fotmob"] = _pipeline(run_id)
        raise ValueError("FotMob 401")

    def external() -> Any:
        seen["external"] = _pipeline(run_id)
        return {"status": "COMPLETED"}, 0

    providers |= {"external": external, "fotmob": fotmob}
    first = _run(run_id, monkeypatch)
    _finish(run_id, "FAILED", first)

    ended = {
        "mvp": "SUCCEEDED",
        "api_football_history": "SUCCEEDED",
        "openfootball": "SUCCEEDED",
        "football_data_uk": "SUCCEEDED",
        "soccerway": "SKIPPED",
        "pitchapi": "SKIPPED",
        "soccervital": "SUCCEEDED",
        "fixture_history": "SUCCEEDED",
        "external_predictions": "SUCCEEDED",
        "forecasts": "SUCCEEDED",
        "late_forecasts": "SKIPPED",
    }
    assert seen["external"]["external_predictions"] == "RUNNING"
    assert seen["external"]["soccervital"] == "SUCCEEDED"
    assert seen["external"]["fotmob"] == "PENDING"
    assert seen["fotmob"] == ended | {"fotmob": "RUNNING"}
    assert first["pipeline"]["outcome"] == "PARTIAL"

    calls: list[str] = []
    for name in ("mvp", "history", "soccervital", "external", "forecasts"):
        providers[name] = lambda name=name: calls.append(name)
    providers["fotmob"] = lambda: {"canonical_fixtures_created": 1}
    retried = _start({"retry_of_run_id": str(run_id)})
    result = _run(retried, monkeypatch)
    _finish(retried, "SUCCEEDED", result)

    assert calls == []
    assert result["status"] == "COMPLETED"
    assert result["operational_providers"]["fotmob"]["canonical_fixtures_created"] == 1


def test_a_second_full_sync_cannot_start_while_one_runs(
    providers: dict[str, Callable[[], Any]],
) -> None:
    del providers
    _start({})
    with pytest.raises(psycopg.errors.UniqueViolation):
        _start({})


def test_fotmob_joins_its_running_lane_instead_of_duplicating_it(
    providers: dict[str, Callable[[], Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    providers["fotmob"] = lambda: pytest.fail("the running lane already reads FotMob")
    lane = _start({"from_date": (TODAY - timedelta(days=1)).isoformat()}, "FOTMOB_SYNC")
    run_id = _start({})

    def end_lane() -> None:
        # Only once Full Sync has queued its FotMob step behind the running lane.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            with contextlib.suppress(AssertionError):
                if _pipeline(run_id)["fotmob"] == "WAITING":
                    break
            time.sleep(0.05)
        _finish(lane, "SUCCEEDED", {})

    owner = threading.Thread(target=end_lane)
    owner.start()
    result = _run(run_id, monkeypatch)
    owner.join()

    assert result["operational_providers"]["fotmob"] == {"status": "JOINED", "run_id": str(lane)}
    assert result["pipeline"]["outcome"] == "SUCCEEDED"


def test_pressure_and_last_successes_read_the_live_database() -> None:
    finished = _start({}, "PITCHAPI_SYNC")
    _finish(finished, "SUCCEEDED", {})
    with _owner() as connection:
        assert full_sync.last_successes(connection)["PITCHAPI_SYNC"]
        reason = full_sync.resource_pressure(connection)
    # The host running the tests may be loaded; the database itself is idle.
    assert reason is None or reason.startswith("host load")


def test_only_providers_admitted_to_canonical_data_hold_back_forecasts() -> None:
    with psycopg.connect(DATABASE_URL) as connection:
        assert cli._feeds_forecasts(connection, "soccervital") is False
        assert cli._feeds_forecasts(connection, "api_football") is True
