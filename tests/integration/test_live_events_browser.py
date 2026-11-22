"""Committed events over the full path: PostgreSQL -> Go SSE -> Next -> React."""

import json
import os
import socket
import statistics
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from tests.integration import test_live_context as live
from tests.integration.test_team_identity_correction import isolated_database

ROUNDS = int(os.environ.get("MATCHFORGE_LIVE_EVENTS_ROUNDS", "5"))
RUN = "00000000-0000-4000-8000-0000000000e4"


def browser_addresses() -> tuple[str, str]:
    """Fixed loopback addresses, so the API can restart on the same port."""
    # Hold both sockets until the kernel has assigned distinct loopback ports.
    with socket.socket() as api, socket.socket() as web:
        api.bind(("127.0.0.1", 0))
        web.bind(("127.0.0.1", 0))
        return f"127.0.0.1:{api.getsockname()[1]}", str(web.getsockname()[1])


class Api:
    """The real Go API on a disposable database, restartable on the same port."""

    def __init__(self, database: str, log: Path) -> None:
        address, self.web_port = browser_addresses()
        self.backend = f"http://{address}"
        self.env = os.environ | {
            "DATABASE_URL": database,
            "API_ADDR": address,
            "WEB_ORIGIN": f"http://127.0.0.1:{self.web_port}",
            "MATCHFORGE_REPO_ROOT": str(Path.cwd()),
            "MATCHFORGE_OPERATIONAL_SYNC_INTERVAL": "0",
            "MATCHFORGE_HISTORY_SYNC_ENABLED": "false",
            # Only this test's own changes run; unrelated schedules stay off.
            "MATCHFORGE_RESULT_RECOVERY_INTERVAL": "0",
            "MATCHFORGE_RIVALRY_MAINTENANCE_INTERVAL": "0",
            "MATCHFORGE_STORAGE_POLICY": "",
            "MATCHFORGE_REAL_PROVIDER_E2E": "false",
        }
        self.log = log
        self.process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        with self.log.open("a") as output:
            self.process = subprocess.Popen(
                [str(Path.cwd() / ".local/bin/football-api")],
                env=self.env,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            assert self.process.poll() is None, self.log.read_text()
            try:
                with urllib.request.urlopen(f"{self.backend}/healthz", timeout=1):
                    return
            except (urllib.error.URLError, TimeoutError):
                time.sleep(0.05)
        raise TimeoutError(self.log.read_text())

    def stop(self) -> None:
        if self.process is None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=10)
        self.process = None


def _wait(signals: Path, name: str, cancelled: threading.Event) -> None:
    deadline = time.monotonic() + 90
    while not (signals / f"{name}.ready").exists():
        if time.monotonic() > deadline:
            raise TimeoutError(f"browser never reached {name}")
        if cancelled.wait(0.02):
            raise RuntimeError("browser run ended while waiting for a signal")


def _commit(database: str, query: str, *args: object) -> float:
    with psycopg.connect(database) as connection:
        connection.execute(query, args)
    return time.time() * 1000


def _drive(
    database: str, signals: Path, api: Api, committed: dict[str, float], cancelled: threading.Event
) -> None:
    fixture = str(live.FIXTURE)
    result = """UPDATE football.product_fixtures SET status='FINISHED',home_score=%s,away_score=%s,
        result_score_basis='REGULATION_90' WHERE fixture_id=%s"""
    for round_number in range(1, ROUNDS + 1):
        _wait(signals, f"result-{round_number}", cancelled)
        name = f"result-{round_number}"
        committed[name] = _commit(database, result, round_number + 1, 1, fixture)
        (signals / f"result-{round_number}.done").touch()
    # The API restarts while a correction commits; the open page must replay it.
    _wait(signals, "restart", cancelled)
    api.stop()
    _commit(database, result, 9, 9, fixture)
    api.start()
    (signals / "restart.done").touch()
    steps = {
        "sync-start": """INSERT INTO football.product_sync_runs(run_id,sync_type,status,parameters,
            requested_at,started_at,worker_id,heartbeat_at,summary)
            VALUES(%s,'RESULT_RECOVERY','RUNNING','{}',now(),now(),'live-events-test',now(),
            '{"current_phase":"Checking first fixture"}')""",
        "sync-progress": """UPDATE football.product_sync_runs SET heartbeat_at=now(),
            summary='{"current_phase":"Checking second fixture"}' WHERE run_id=%s""",
        "sync-finish": """UPDATE football.product_sync_runs SET status='SUCCEEDED',finished_at=now()
            WHERE run_id=%s""",
    }
    for name, query in steps.items():
        _wait(signals, name, cancelled)
        _commit(database, query, RUN)
        (signals / f"{name}.done").touch()


def _stream_until_change(backend: str, checkpoint: str, timeout: float = 10) -> dict[str, Any]:
    query = urllib.parse.urlencode({"scopes": "fixtures:2030-01-01", "checkpoint": checkpoint})
    with urllib.request.urlopen(f"{backend}/v1/events?{query}", timeout=timeout) as response:
        event = ""
        for raw in response:
            line = raw.decode().rstrip("\n")
            if line.startswith("event: "):
                event = line.removeprefix("event: ")
            elif line.startswith("data: ") and event == "change":
                return json.loads(line.removeprefix("data: "))
    raise AssertionError("stream ended without a change")


@pytest.fixture
def live_fixture(monkeypatch):
    # The public HTTP boundary requires RFC-compatible fixture UUIDs.
    monkeypatch.setattr(live, "FIXTURE", uuid4())
    with isolated_database() as url:
        with psycopg.connect(url) as connection:
            live._seed_fixture(connection)
            connection.execute(
                """UPDATE football.product_fixtures SET status='SCHEDULED',home_score=NULL,
                away_score=NULL,identity_status='VERIFIED' WHERE fixture_id=%s""",
                (live.FIXTURE,),
            )
        yield url


def test_committed_changes_reach_open_pages_without_polling(live_fixture, tmp_path):
    signals = tmp_path / "signals"
    signals.mkdir()
    api = Api(live_fixture, tmp_path / "api.log")
    committed: dict[str, float] = {}
    failure: list[BaseException] = []
    cancelled = threading.Event()

    def drive() -> None:
        try:
            _drive(live_fixture, signals, api, committed, cancelled)
        except BaseException as error:  # surfaced after the browser run
            failure.append(error)

    driver = threading.Thread(target=drive, daemon=True)
    try:
        api.start()
        driver.start()
        backend = api.backend
        result = subprocess.run(
            [
                *("pnpm", "exec", "playwright", "test", "live-events-backend.spec.ts"),
                *("--project=desktop", "--workers=1"),
            ],
            cwd=Path.cwd() / "web",
            env=os.environ
            | {
                "MATCHFORGE_LIVE_EVENTS_BACKEND": backend,
                "MATCHFORGE_REMEDIATION_BACKEND": backend,
                "PLAYWRIGHT_WEB_PORT": api.web_port,
                "MATCHFORGE_LIVE_EVENTS_SIGNALS": str(signals),
                "MATCHFORGE_LIVE_EVENTS_ROUNDS": str(ROUNDS),
            },
            capture_output=True,
            text=True,
            timeout=300,
        )
        driver.join(timeout=5)
        assert not failure, failure
        log = (tmp_path / "api.log").read_text()
        assert result.returncode == 0, result.stdout + result.stderr + log

        delays = [
            float((signals / f"{name}.seen").read_text()) - committed[name] for name in committed
        ]
        quantiles = (
            statistics.quantiles(delays, n=100, method="inclusive")
            if len(delays) > 1
            else delays * 99
        )
        print(
            "P04_LATENCY_MS",
            json.dumps(
                {
                    "samples": len(delays),
                    "p50": round(quantiles[49], 1),
                    "p95": round(quantiles[94], 1),
                    "p99": round(quantiles[98], 1),
                    "max": round(max(delays), 1),
                }
            ),
        )

        # With no browser open, backend publication continues and the log replays it.
        with psycopg.connect(live_fixture) as connection:
            head = connection.execute(
                "SELECT head_offset FROM football.product_event_streams "
                "WHERE scope='fixtures:2030-01-01'"
            ).fetchone()[0]
            connection.execute(
                "UPDATE football.product_fixtures SET home_score=4 WHERE fixture_id=%s",
                (live.FIXTURE,),
            )
        change = _stream_until_change(backend, f"v1;fixtures:2030-01-01={head}")
        assert change["entity_id"] == str(live.FIXTURE)
        assert change["offset"] == head + 1
        assert change["payload"]["home_score"] == 4
    finally:
        cancelled.set()
        if driver.ident is not None:
            driver.join()
        api.stop()
