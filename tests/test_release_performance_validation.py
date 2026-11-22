"""Deferred release performance validation never blocks or contends with a release (#465)."""

from __future__ import annotations

import json
import os
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts import release_operations as operations
from scripts import release_performance_validation as performance
from scripts.release_agent import iso
from tests.test_release_operations import NOW, manifest, serving_state, stub_worker

IDLE = {"available_memory_mb": 12_000, "load_average_1m": 2.0, "cpus": 12}


def perf_operation(**overrides: Any) -> dict[str, Any]:
    return {
        "id": "release-performance-validation-465",
        "handler": performance.HANDLER,
        "classification": "AUTOMATIC",
        "purpose": "Benchmark release preparation and rehearsal on an idle host.",
        "environment": "operating",
        "database": "none",
        "migrations": [],
        "depends_on": [],
    } | overrides


def test_declaration_needs_no_migrations_and_stays_automatic() -> None:
    assert operations.parse_manifest(manifest(perf_operation()), set()) == [perf_operation()]
    for overrides, reason in (
        ({"migrations": ["20261118231118"]}, "takes no migrations"),
        ({"classification": "MANUAL"}, "Unsupported"),
        ({"database": "football"}, "differs from"),
    ):
        with pytest.raises(ValueError, match=reason):
            operations.parse_manifest(manifest(perf_operation(**overrides)), {"20261118231118"})


@pytest.mark.parametrize(
    ("state", "host", "reason"),
    [
        ({"agent": {"activity": "WORKING", "target_sha": "b" * 40}}, IDLE, "working on bbbb"),
        ({"releases": [{"sha": "c" * 40, "state": "PREPARING"}]}, IDLE, "is PREPARING"),
        ({}, IDLE | {"available_memory_mb": 2_500}, "Only 2500 MB"),
        ({}, IDLE | {"load_average_1m": 116.0}, "Load average 116.0"),
        ({"releases": [{"sha": "c" * 40, "state": "SUCCEEDED"}]}, IDLE, None),
        ({"agent": {"activity": "CHECKING"}, "releases": [{"state": "PENDING"}]}, IDLE, None),
    ],
)
def test_busy_reason(state: dict[str, Any], host: dict[str, Any], reason: str | None) -> None:
    found = performance.busy_reason(state, host)
    assert found is None if reason is None else reason in (found or "")


def test_benchmark_commits_pair_each_change_kind_with_its_parent() -> None:
    paths = {
        "e": "infrastructure/x.json",
        "d": "web/app/page.tsx",
        "c": "web/old.tsx",
        "b": "go/api/main.go",
        "a": "web/x.ts\npython/y.py",
    }

    def git(*args: str) -> str:
        if args[0] == "rev-list":
            return "e\nd\nc\nb\na"
        if args[0] == "rev-parse":
            return f"{args[1][0]}0\n"
        return paths[args[-1]]

    assert performance.benchmark_commits(git, "e") == [
        {"sha": "d0", "change": "baseline"},
        {"sha": "d", "change": "web"},
        {"sha": "b0", "change": "baseline"},
        {"sha": "b", "change": "api"},
        {"sha": "a0", "change": "baseline"},
        {"sha": "a", "change": "mixed"},
    ]


def perf_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: dict[str, Any]) -> Any:
    worker = stub_worker(tmp_path, serving_state(perf_operation(), releases=[]))
    worker.agent.config.max_attempts = 3  # type: ignore[misc]
    worker.agent.config.retry_seconds = 60  # type: ignore[misc]
    worker.agent.git = type("Git", (), {"mirror": tmp_path / "mirror", "run": None})()
    monkeypatch.setattr(performance, "host_snapshot", lambda: host)
    monkeypatch.setattr(performance, "benchmark_commits", lambda git, sha: [])
    monkeypatch.setattr(
        worker, "check_migrations", lambda *_: pytest.fail("never touches the database")
    )
    return worker


def status(worker: Any) -> dict[str, Any]:
    return operations.read_status(worker.directory, "release-performance-validation-465")


def test_busy_host_waits_without_running_and_gives_up_after_a_week(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = perf_worker(tmp_path, monkeypatch, IDLE | {"available_memory_mb": 1_000})
    monkeypatch.setattr(performance, "validate", lambda **_: pytest.fail("ran while busy"))
    worker.run_next(worker.agent.load())
    progress = status(worker)
    assert progress["status"] == "WAITING_FOR_RESOURCES"
    assert progress["next_attempt_at"] == iso(NOW + timedelta(seconds=600))
    assert "1000 MB" in progress["reason"]
    # A recheck before next_attempt_at does nothing.
    worker.run_next(worker.agent.load())
    assert status(worker)["updated_at"] == progress["updated_at"]
    # Still busy a week later: a final failure Admin can retry.
    worker.now = lambda: NOW + timedelta(days=8)
    worker.run_next(worker.agent.load())
    progress = status(worker)
    assert progress["status"] == "FAILED" and progress["retry_token"]
    assert "No idle host window" in progress["reason"] and "waiting_since" not in progress


def test_idle_host_records_evidence_and_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = perf_worker(tmp_path, monkeypatch, IDLE)
    result = {
        "build": {"runs": [{"change": "web", "web_build_cache": "WARM", "wall_seconds": 41.0}]},
        "rehearsal": {
            "default_server": {"verify_and_rehearse_seconds": 100.0},
            "bulk_load_server": {"verify_and_rehearse_seconds": 60.0},
            "improvement_percent": 40.0,
        },
    }

    def validate(**kwargs: Any) -> dict[str, Any]:
        assert status(worker)["status"] == "RUNNING"
        kwargs["scratch"].mkdir(parents=True)
        (kwargs["scratch"] / "left-over").write_text("x")
        assert kwargs["should_stop"]() is None
        return result

    monkeypatch.setattr(performance, "validate", validate)
    worker.run_next(worker.agent.load())
    progress = status(worker)
    assert progress["status"] == "COMPLETED" and progress["verified_sha"] == "a" * 40
    assert "web WARM 41.0 s" in progress["verification"] and "(40.0%)" in progress["verification"]
    evidence = worker.directory / progress["checkpoint"]
    assert json.loads(evidence.read_text())["serving_sha"] == "a" * 40
    assert not (worker.directory / "performance-validation/scratch").exists()


def test_a_starting_release_stops_the_run_and_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = perf_worker(tmp_path, monkeypatch, IDLE)

    def validate(**_: Any) -> dict[str, Any]:
        raise performance.Interrupted("Release cccccccccccc is PREPARING.")

    monkeypatch.setattr(performance, "validate", validate)
    worker.run_next(worker.agent.load())
    progress = status(worker)
    assert progress["status"] == "WAITING_FOR_RESOURCES" and progress["interruptions"] == 1
    assert "Stopped for a release" in progress["reason"]


def test_an_overrun_retries_with_backoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = perf_worker(tmp_path, monkeypatch, IDLE)

    def validate(**_: Any) -> dict[str, Any]:
        raise TimeoutError("The validation run exceeded its 40-minute budget.")

    monkeypatch.setattr(performance, "validate", validate)
    worker.run_next(worker.agent.load())
    progress = status(worker)
    assert progress["status"] == "RETRY_SCHEDULED" and progress["retry_attempts"] == 1


def test_run_stopping_kills_the_whole_benchmark_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(performance, "POLL_SECONDS", 0.1)
    marker = tmp_path / "grandchild.pid"
    calls = iter([None, None, "Release c is PREPARING."])
    started = time.monotonic()
    with pytest.raises(performance.Interrupted, match="PREPARING"):
        performance.run_stopping(
            ["sh", "-c", f"sleep 60 & echo $! > {marker}; wait"],
            cwd=tmp_path,
            log=tmp_path / "log",
            deadline=time.monotonic() + 60,
            should_stop=lambda: next(calls),
        )
    assert time.monotonic() - started < 10
    grandchild = int(marker.read_text())
    with pytest.raises(ProcessLookupError):
        for _ in range(50):
            os.kill(grandchild, 0)
            time.sleep(0.1)


def test_run_stopping_reports_failures_and_overruns(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="exited 3: boom"):
        performance.run_stopping(
            ["sh", "-c", "echo boom; exit 3"],
            cwd=tmp_path,
            log=tmp_path / "log",
            deadline=time.monotonic() + 60,
            should_stop=lambda: None,
        )
    with pytest.raises(TimeoutError):
        performance.run_stopping(
            ["sh", "-c", "sleep 30"],
            cwd=tmp_path,
            log=tmp_path / "log",
            deadline=time.monotonic() - 1,
            should_stop=lambda: None,
        )
