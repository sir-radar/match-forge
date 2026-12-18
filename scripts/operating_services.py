"""Stop or restore the launchd jobs that serve and release the operating workspace.

`stop` waits for any running release cycle to finish, then unloads and disables
the release agent, API and web jobs so they stay off after login or reboot.
`start` enables and loads them again and waits until both services answer.
Neither command changes releases, backups, the database or the property lists.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from scripts import host_resources, worktree_cleanup, worktree_services
from scripts.pr_controller_ops import ControllerJobs, OpsError, inspect_job, run_launchctl

AGENT = "com.matchforge.release-agent"
# The post-deployment operations service; the agent installs it on its first cycle.
OPERATIONS = "com.matchforge.operations"
SERVICES = ("com.matchforge.api", "com.matchforge.web")
DEFAULT_CONFIG = Path.home() / ".config" / "matchforge" / "release-agent.json"
DEFAULT_LAUNCH_AGENTS = Path.home() / "Library" / "LaunchAgents"

Runner = Callable[[list[str]], int]


class ServiceError(RuntimeError):
    pass


def launchctl(args: list[str]) -> int:
    return subprocess.run(
        ["launchctl", *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    ).returncode


class Jobs:
    def __init__(
        self,
        config: dict[str, Any],
        launch_agents: Path,
        run: Runner = launchctl,
        domain: str | None = None,
    ) -> None:
        self.config = config
        self.launch_agents = launch_agents
        self.run = run
        self.domain = domain or f"gui/{os.getuid()}"
        self.lock_path = Path(config["workspace"]) / ".local" / "release-agent" / "agent.lock"

    def loaded(self, label: str) -> bool:
        return self.run(["print", f"{self.domain}/{label}"]) == 0

    def must(self, args: list[str]) -> None:
        if self.run(args) != 0:
            raise ServiceError(f"launchctl {' '.join(args)} failed.")

    def turn_off(self, label: str) -> None:
        if self.loaded(label):
            self.must(["bootout", f"{self.domain}/{label}"])
        self.must(["disable", f"{self.domain}/{label}"])
        print(f"Stopped and disabled {label}.")

    def turn_on(self, label: str) -> None:
        self.must(["enable", f"{self.domain}/{label}"])
        if not self.loaded(label):
            self.must(["bootstrap", self.domain, str(self.plist(label))])
        print(f"Enabled and loaded {label}.")

    def plist(self, label: str) -> Path:
        return self.launch_agents / f"{label}.plist"

    @contextlib.contextmanager
    def cycle_lock(self, timeout: float, poll: float = 2.0) -> Iterator[None]:
        """Hold the agent lock so no release cycle is cut off midway."""
        self.lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        deadline = time.monotonic() + timeout
        with self.lock_path.open("a") as handle:
            announced = False
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise ServiceError(
                            "A release cycle is still running; nothing was stopped. "
                            "Try again later."
                        ) from None
                    if not announced:
                        print("Waiting for the running release cycle to finish...")
                        announced = True
                    time.sleep(poll)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def stop(self, timeout: float) -> None:
        with self.cycle_lock(timeout):
            self.turn_off(AGENT)
        if self.plist(OPERATIONS).is_file():
            self.turn_off(OPERATIONS)
            stop_operation_jobs(self.lock_path.parent)
        for label in SERVICES:
            self.turn_off(label)
        print("The operating services are off and stay off until `make services-start`.")

    def start(self, timeout: float, fetch: Callable[[str], dict[str, Any]] | None = None) -> None:
        labels = (*SERVICES, AGENT)
        missing = [str(self.plist(label)) for label in labels if not self.plist(label).is_file()]
        if missing:
            raise ServiceError("Missing launchd property lists: " + ", ".join(missing))
        for label in labels:
            self.turn_on(label)
        if self.plist(OPERATIONS).is_file():
            # Otherwise the agent installs and loads it on its next cycle.
            self.turn_on(OPERATIONS)
        else:
            self.must(["enable", f"{self.domain}/{OPERATIONS}"])
        for name, service in self.config["services"].items():
            body = wait_for(service["version_url"], timeout, fetch or fetch_json)
            print(f"{name} is serving {body.get('release_id', 'an unknown release')}.")


def fetch_json(url: str) -> dict[str, Any]:
    with urllib.request.urlopen(url, timeout=5) as response:
        body = json.load(response)
    if not isinstance(body, dict):
        raise ValueError(f"{url} did not return a JSON object")
    return body


def wait_for(
    url: str, timeout: float, fetch: Callable[[str], dict[str, Any]], poll: float = 2.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        try:
            return fetch(url)
        except (OSError, ValueError) as error:
            if time.monotonic() >= deadline:
                raise ServiceError(f"{url} did not answer within {timeout:g}s: {error}") from None
            time.sleep(poll)


def local_head(workspace: Path) -> str:
    try:
        head = subprocess.run(
            ["git", "-C", str(workspace), "rev-parse", "HEAD"],
            capture_output=True,
            check=True,
            text=True,
            timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return head[:12]


def release_summary(config_path: Path) -> list[str]:
    """Issue #448: remote merge, pending or blocked release and deployed SHA, read-only."""
    config = json.loads(config_path.read_text())
    state_path = Path(config["workspace"]) / ".local" / "release-agent" / "state.json"
    state = json.loads(state_path.read_text())
    running = state.get("running") or {}
    agent = state.get("agent") or {}
    releases = state.get("releases") or []
    lines = [
        f"  deployed: {str(running.get('sha', '-'))[:12]} ({running.get('release_id', '-')})",
        f"  latest merge seen on main: {str(releases[-1]['sha'])[:12] if releases else '-'}"
        f" (GitHub {agent.get('remote', 'UNKNOWN')}, last cycle {agent.get('last_cycle_at', '-')})",
        f"  local checkout (not used for releases): {local_head(Path(config['workspace']))}",
    ]
    shas = [record.get("sha") for record in releases]
    newer = shas.index(running.get("sha")) + 1 if running.get("sha") in shas else 0
    for record in releases[newer:]:  # Merges after the deployed one, oldest first.
        if record.get("state") == "SUPERSEDED":
            continue
        reason = record.get("blocked_reason") or record.get("outcome") or ""
        lines.append(
            f"  {str(record['sha'])[:12]}: {record.get('state')}"
            + (f" — {reason}" if reason else "")
        )
        lines.extend(stage_detail(record))
    lines.extend(operation_summary(state, state_path.parent))
    return lines


def stop_operation_jobs(directory: Path) -> None:
    """Stop detached operation jobs; each resumes from its run ledger when restarted."""
    for path in sorted((directory / "operation-jobs").glob("*/job.json")):
        try:
            job = json.loads(path.read_text())
            command = subprocess.run(
                ["ps", "-o", "command=", "-p", str(job["pid"])],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            ).stdout
            if job["exit_file"] in command:
                os.killpg(job["pid"], signal.SIGTERM)
                print(f"Stopped operation job {path.parent.name} (PID {job['pid']}).")
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            continue


def operation_summary(state: dict[str, Any], directory: Path) -> list[str]:
    """Issue #465: the operation worker's lifecycle and each open operation's live status."""
    activated = state.get("operation_activation") or {}
    progress = state.get("operation_progress") or {}
    open_ids = [key for key in activated if (progress.get(key) or {}).get("status") != "COMPLETED"]
    if not open_ids:
        return []
    try:
        worker = json.loads((directory / "operation-worker.json").read_text())
        line = (
            f"  operation worker: {worker['worker']} (checked {worker['checked_at']},"
            f" failures {worker['consecutive_failures']}) — {worker['reason']}"
        )
    except (OSError, ValueError, KeyError, TypeError):
        line = "  operation worker: no report yet (the supervisor has not started it)"
    lines = [line]
    for key in sorted(open_ids):
        try:
            status = json.loads((directory / "operation-status" / f"{key}.json").read_text())
        except FileNotFoundError:
            status = {"status": "PENDING", "reason": "No worker has checked it yet."}
        except (OSError, ValueError):
            status = {"status": "BLOCKED", "reason": "Checkpoint unreadable."}
        op_def = (state.get("operations") or {}).get(key) or {}
        lifecycle = status.get("lifecycle") or op_def.get("lifecycle")
        lifecycle_tag = f"[{lifecycle}] " if lifecycle in {"PERMANENT", "TEMPORARY"} else ""
        reason = status.get("reason") or ""
        lines.append(
            f"  operation {key}: {lifecycle_tag}{status.get('status')}"
            + (f" — {reason}" if reason else "")
        )
        if isinstance(prog := status.get("progress"), dict):
            pct = prog.get("progress_percent")
            pct_str = f"{pct}%" if isinstance(pct, (int, float)) else "indeterminate"
            done = prog.get("completed_units", 0)
            total = prog.get("total_units")
            rem = prog.get("remaining_units")
            counts = f"{done}/{total}" if isinstance(total, int) else f"{done} done"
            if isinstance(rem, int):
                counts += f", {rem} remaining"
            stage = prog.get("current_stage") or "execute"
            activity = prog.get("current_activity") or ""
            lines.append(f"    progress: {pct_str} ({counts}) · stage={stage}" + (f" · {activity}" if activity else ""))
        if isinstance(sched := status.get("scheduling"), dict) and sched.get("blocking_operations"):
            lines.append(
                f"    waiting on: {', '.join(sched['blocking_operations'])} "
                f"({', '.join(sched.get('conflicting_resources') or ())})"
            )
        if isinstance(stall := status.get("stall_assessment"), dict) and stall.get("state") not in {None, "HEALTHY"}:
            lines.append(f"    attention [{stall['state']}]: {stall.get('reason')}")
        if (yields := status.get("cutover_yields")) and yields.get("breaches"):
            lines.append(
                f"    gave way to releases late {yields['breaches']} time(s);"
                f" longest {yields.get('max_seconds')} s (limit 120 s)"
            )
        if job := status.get("job"):
            lines.append(f"    job PID {job.get('pid')} since {job.get('started_at')}")
    return lines


def stage_detail(record: dict[str, Any]) -> list[str]:
    """Issue #465: when the open step started and, for a backup, its measured phases."""
    if record.get("state") in {"SUCCEEDED", "FAILED", "ROLLED_BACK", "SUPERSEDED"}:
        return []
    lines = []
    if record.get("step_started_at"):
        lines.append(f"    {record.get('step')} step started {record['step_started_at']}")
    progress = record.get("backup_progress") or {}
    if progress and not progress.get("finished_at"):
        done = ", ".join(f"{p['phase']} {p['seconds']:.0f} s" for p in progress["completed"])
        lines.append(
            f"    backup phase {progress.get('phase')} since {progress.get('phase_started_at')}"
            + (f" (done: {done})" if done else "")
        )
    return lines


def host_lines(config_path: Path) -> list[str]:
    """Memory, swap, heavy-job slots and worktree stacks (Issue #468). Informational:
    an unreadable host never fails the status command."""
    try:
        workspace = worktree_services.workspace_from(config_path)
        return (
            host_resources.status_lines()
            + worktree_services.summary_lines(workspace)
            + worktree_cleanup.Cleaner(workspace).summary()
        )
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
        return [f"  host resources unavailable: {error}"]


def status(launch_agents: Path, config_path: Path = DEFAULT_CONFIG) -> int:
    """Read launchd without touching the release config or lifecycle locks."""
    controller = ControllerJobs(os.getuid(), launch_agents)
    failed = False
    print("Operating application and release jobs:")
    for label in (*SERVICES, AGENT, OPERATIONS):
        try:
            job = inspect_job(run_launchctl, f"{controller.domain}/{label}")
            print(f"  {label}: {'loaded' if job.loaded else 'unloaded'}, PID {job.pid or '-'}")
        except (OpsError, OSError, subprocess.SubprocessError):
            print(f"  {label}: launchd status unavailable.")
            failed = True
    print("Releases (deployed after a PR is merged on GitHub):")
    try:
        print("\n".join(release_summary(config_path)))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"  release state unavailable: {error}")
        failed = True
    print("Host resources:")
    print("\n".join(host_lines(config_path)))
    try:
        controller.status(controller.installation())
    except (OpsError, OSError, subprocess.SubprocessError):
        print(
            "GitHub controller: status unavailable. Run make github-controller-status for details."
        )
        failed = True
    return int(failed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stop or restore the operating launchd jobs.")
    parser.add_argument("command", choices=("stop", "start", "status"))
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--launch-agents", type=Path, default=DEFAULT_LAUNCH_AGENTS)
    parser.add_argument("--timeout", type=float, default=900.0, help="seconds to wait")
    args = parser.parse_args(argv)
    if args.command == "status":
        return status(args.launch_agents, args.config)
    try:
        config = json.loads(args.config.read_text())
    except OSError as error:
        print(f"error: cannot read the release agent config: {error}", file=sys.stderr)
        return 1
    jobs = Jobs(config, args.launch_agents)
    try:
        if args.command == "stop":
            jobs.stop(args.timeout)
        else:
            jobs.start(args.timeout)
    except ServiceError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
