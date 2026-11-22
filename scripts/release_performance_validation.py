"""Deferred release performance validation for the operation worker (#465).

Benchmarks taken while a release builds or the host swaps measure contention,
not the release path. This handler runs the existing build and restore
rehearsal benchmarks only when the release agent is idle and the host has
memory and CPU to spare. It never blocks a deployment: it waits as an open
post-deployment operation, and a run in progress stops as soon as a release
starts, then waits for the next idle window.

The benchmarks never touch the operating releases, services or database; they
use their own scratch releases root and a disposable PostgreSQL container.
"""

from __future__ import annotations

import json
import os
import platform
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

HANDLER = "release-performance-validation@1"
# Same threshold below which prepare_release.sh runs its stages serially.
MIN_AVAILABLE_MB = int(os.environ.get("MATCHFORGE_PERFORMANCE_VALIDATION_MIN_MB", "6144"))
# The 1-minute load average may use at most this share of the CPUs.
MAX_LOAD_SHARE = 0.75
RECHECK_SECONDS = 600
MAX_WAIT_SECONDS = 7 * 24 * 3600
# Below the supervisor's one-hour limit for a worker run.
RUN_BUDGET_SECONDS = 40 * 60
POLL_SECONDS = 10
SCAN = 40
KINDS = ("web", "api", "mixed")
RELEASE_IDLE = {"SUCCEEDED", "FAILED", "ROLLED_BACK", "SUPERSEDED", "PENDING", "BLOCKED"}


class Interrupted(Exception):
    """A release started, so the run was stopped."""


def available_mb() -> int:
    try:
        meminfo = Path("/proc/meminfo").read_text()
    except OSError:
        meminfo = ""
    for line in meminfo.splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) // 1024
    try:
        output = subprocess.run(
            ["vm_stat"], capture_output=True, text=True, timeout=10, check=True
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    size, pages = 4096, 0
    for line in output.splitlines():
        if "page size of" in line:
            size = int(line.split("page size of")[1].split()[0])
        elif line.startswith(("Pages free:", "Pages inactive:", "Pages speculative:")):
            pages += int(line.rsplit(maxsplit=1)[1].rstrip("."))
    return pages * size // 1_048_576


def host_snapshot() -> dict[str, Any]:
    return {
        "available_memory_mb": available_mb(),
        "load_average_1m": round(os.getloadavg()[0], 2),
        "cpus": os.cpu_count() or 1,
    }


def release_activity(state: dict[str, Any]) -> str | None:
    """Why the release agent counts as busy, or None when it is idle."""
    agent = state.get("agent") or {}
    if agent.get("activity") == "WORKING":
        return f"The release agent is working on {str(agent.get('target_sha'))[:12]}."
    for record in state.get("releases", []):
        if record.get("state") not in RELEASE_IDLE:
            return f"Release {record['sha'][:12]} is {record['state']}."
    return None


def busy_reason(state: dict[str, Any], host: dict[str, Any]) -> str | None:
    if reason := release_activity(state):
        return reason
    if host["available_memory_mb"] < MIN_AVAILABLE_MB:
        return (
            f"Only {host['available_memory_mb']} MB of memory available;"
            f" waiting for {MIN_AVAILABLE_MB} MB."
        )
    if host["load_average_1m"] > host["cpus"] * MAX_LOAD_SHARE:
        return f"Load average {host['load_average_1m']} on {host['cpus']} CPUs."
    return None


def change_kind(paths: list[str]) -> str:
    web = any(path.startswith("web/") for path in paths)
    api = any(path.startswith(("go/", "python/", "scripts/", "rust/")) for path in paths)
    return {(True, True): "mixed", (True, False): "web", (False, True): "api"}.get(
        (web, api), "other"
    )


def benchmark_commits(git: Callable[..., str], sha: str) -> list[dict[str, str]]:
    """Parent-then-commit pairs for the latest web, API and mixed merge.

    A warm build's cost depends on what changed since the previous build, so
    each measured commit is built right after its first parent. The first
    build of the run is cold.
    """
    latest: dict[str, str] = {}
    for commit in git("rev-list", "--first-parent", f"--max-count={SCAN}", sha).split():
        kind = change_kind(git("diff", "--name-only", f"{commit}^1", commit).splitlines())
        if kind in KINDS:
            latest.setdefault(kind, commit)
    commits = []
    for kind in KINDS:
        if measured := latest.get(kind):
            parent = git("rev-parse", f"{measured}^1").strip()
            commits += [{"sha": parent, "change": "baseline"}, {"sha": measured, "change": kind}]
    return commits


def run_stopping(
    command: list[str],
    *,
    cwd: Path,
    log: Path,
    deadline: float,
    should_stop: Callable[[], str | None],
) -> None:
    """Run a benchmark in its own process group; stop it when a release starts."""
    with log.open("ab") as output:
        process = subprocess.Popen(
            command, cwd=cwd, stdout=output, stderr=subprocess.STDOUT, start_new_session=True
        )
        try:
            while process.poll() is None:
                if reason := should_stop():
                    raise Interrupted(reason)
                if time.monotonic() > deadline:
                    raise TimeoutError("The validation run exceeded its 40-minute budget.")
                time.sleep(POLL_SECONDS)
        finally:
            if process.poll() is None:
                stop_group(process)
    if process.returncode != 0:
        tail = log.read_text(errors="replace").splitlines()[-20:]
        raise RuntimeError(f"{command[2]} exited {process.returncode}: " + " | ".join(tail))


def stop_group(process: subprocess.Popen[bytes]) -> None:
    """SIGTERM lets each benchmark remove its containers and scratch files."""
    for sig, wait in ((signal.SIGTERM, 90), (signal.SIGKILL, 10)):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def validate(
    *,
    release_dir: Path,
    mirror: Path,
    commits: list[dict[str, str]],
    scratch: Path,
    should_stop: Callable[[], str | None],
) -> dict[str, Any]:
    """Run the build and rehearsal benchmarks and return their measured results."""
    scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
    deadline = time.monotonic() + RUN_BUDGET_SECONDS
    python = sys.executable
    build_output, rehearsal_output = scratch / "build.json", scratch / "rehearsal.json"
    log = scratch / "benchmarks.log"
    before = host_snapshot()
    started = time.monotonic()
    run_stopping(
        [
            python, "-m", "scripts.benchmark_release_build",
            "--source", str(mirror),
            "--script", str(release_dir / "scripts/prepare_release.sh"),
            "--scratch-root", str(scratch),
            "--output", str(build_output),
            *(commit["sha"] for commit in commits),
        ],
        cwd=release_dir, log=log, deadline=deadline, should_stop=should_stop,
    )  # fmt: skip
    build_seconds = round(time.monotonic() - started, 1)
    started = time.monotonic()
    run_stopping(
        [
            python, "-m", "scripts.benchmark_release_rehearsal",
            "--server-settings",
            "--scratch-root", str(scratch),
            "--output", str(rehearsal_output),
        ],
        cwd=release_dir, log=log, deadline=deadline, should_stop=should_stop,
    )  # fmt: skip
    build = json.loads(build_output.read_text())
    for run, commit in zip(build["runs"], commits, strict=True):
        run["change"] = commit["change"]
    return {
        "host": {"platform": platform.platform()} | before,
        "host_after": host_snapshot(),
        "build": build,
        "build_benchmark_seconds": build_seconds,
        "rehearsal": json.loads(rehearsal_output.read_text()),
        "rehearsal_benchmark_seconds": round(time.monotonic() - started, 1),
    }


def summary(result: dict[str, Any]) -> str:
    runs = ", ".join(
        f"{run['change']} {run['web_build_cache'] or '-'} {run['wall_seconds']} s"
        for run in result["build"]["runs"]
    )
    rehearsal = result["rehearsal"]
    return (
        f"Uncontended prepare: {runs}. Rehearsal default"
        f" {rehearsal['default_server']['verify_and_rehearse_seconds']} s, bulk-load"
        f" {rehearsal['bulk_load_server']['verify_and_rehearse_seconds']} s"
        f" ({rehearsal['improvement_percent']}%)."
    )
