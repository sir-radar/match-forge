"""Operate only the installed, commit-pinned GitHub delivery LaunchAgent."""

from __future__ import annotations

import argparse
import os
import plistlib
import re
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.delivery_policy import MERGE_ON_GITHUB
from scripts.pr_service_state import exclusive, read_state

LABEL = "com.matchforge.pr-delivery"
LAUNCH_AGENTS = Path.home() / "Library" / "LaunchAgents"
HEARTBEAT_LIMIT = 420
UNLOAD_TIMEOUT = 15
# Every bounded operation finishes well inside this: GitHub reads retry within
# about 75 s and a Git fetch has a 180 s budget. Longer means a real stall.
STALL_LIMIT = 600
# A reconciliation runs at least every 300 s; three missed cycles is degraded.
RECONCILE_LIMIT = 900
# A release build and verified cutover take minutes; hours means it is stuck.
RELEASE_STALL_LIMIT = 7200
SAFE_TEXT = re.compile(r"[A-Za-z0-9 _.,:;'()/#{}+-]{1,300}")
REASON = r"[A-Za-z0-9 _.,:;'()/#{}+-]{1,200}"
Runner = Callable[[list[str]], subprocess.CompletedProcess[str]]
LOG_LINE = re.compile(
    r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} (?:INFO|WARNING|ERROR) "
    r"(?:Merged PR #\d+ at [0-9a-f]{40}\.|"
    r"Requested the branch update for PR #\d+\.|"
    r"PR #\d+ already has an update in flight\.|"
    r"Validated without merging \(paused or shadow mode\)\.|"
    r"No eligible merge or branch update\.|"
    r"Controller (?:started|reconciled) \(pid \d+, pin [0-9a-f]{40}\)\.|"
    rf"Delivery reconciliation failed: {REASON}\.|"
    r"Local main sync (?:BLOCKED|RETRY|UP_TO_DATE|FAST_FORWARDED) for GitHub main [0-9a-f]{40}\.|"
    r"Local main sync state could not be saved\.)$"
)


class OpsError(RuntimeError):
    pass


def run_launchctl(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/launchctl", *args], capture_output=True, text=True, timeout=20, check=False
    )


def own_file(path: Path, uid: int) -> bool:
    return (
        path.resolve() == path
        and path.is_file()
        and path.stat().st_uid == uid
        and (path.stat().st_mode & 0o022 == 0)
    )


@dataclass(frozen=True)
class Installation:
    state: Path
    pin: str
    primary: Path | None
    release_state: Path | None = None


def load_installation(plist: Path, uid: int) -> Installation | None:
    if not plist.exists() and not plist.is_symlink():
        return None
    if not own_file(plist, uid):
        raise OpsError("Use the owner-controlled delivery LaunchAgent plist at its standard path.")
    try:
        value = plistlib.loads(plist.read_bytes())
        args = value["ProgramArguments"]
        state, directory = Path(args[4]), Path(value["WorkingDirectory"])
        primary = Path(args[8]) if len(args) >= 9 and args[7] == "--primary" else None
    except (IndexError, KeyError, TypeError, ValueError, plistlib.InvalidFileException):
        raise OpsError(
            "Invalid delivery LaunchAgent plist. Inspect the trusted installation."
        ) from None
    if not trusted_job(value, args, state, directory, primary, uid):
        raise OpsError(
            "Unexpected delivery LaunchAgent configuration. Inspect the trusted installation."
        )
    return Installation(state, directory.name, primary, Path(args[6]))


def trusted_job(
    value: dict[str, Any],
    args: list[str],
    state: Path,
    directory: Path,
    primary: Path | None,
    uid: int,
) -> bool:
    expected = ["-m", "scripts.pr_service", "--state", str(state), "--release-state"]
    if len(args) < 7 or args[1:6] != expected or not Path(args[6]).is_absolute():
        return False
    if primary is not None and (
        args[7:9] != ["--primary", str(primary)] or not primary.is_absolute()
    ):
        return False
    optional = args[9:] if primary is not None else args[7:]
    if optional and (
        len(optional) != 2 or optional[0] != "--ci-window" or not Path(optional[1]).is_absolute()
    ):
        return False
    log = state / "service.log"
    if log.is_symlink() or (log.exists() and not own_file(log, uid)):
        return False
    environment = value.get("EnvironmentVariables")
    if not isinstance(environment, dict) or set(environment) != {"PATH"}:
        return False
    return (
        value.get("Label") == LABEL
        and not {"Program", "BundleProgram", "RootDirectory", "UserName"}.intersection(value)
        and Path(args[0]).is_absolute()
        and state.is_absolute()
        and state.is_dir()
        and state.stat().st_uid == uid
        and state.stat().st_mode & 0o022 == 0
        and directory.parent == state / "deployments"
        and re.fullmatch(r"[0-9a-f]{40}", directory.name) is not None
        and own_file(directory / "scripts/pr_service.py", uid)
        and value.get("StandardOutPath") == value.get("StandardErrorPath") == str(log)
    )


@dataclass(frozen=True)
class Job:
    loaded: bool
    pid: int | None = None
    last_exit: int | None = None


def inspect_job(run: Runner, target: str) -> Job:
    result = run(["print", target])
    if result.returncode:
        if result.returncode == 113 and "Could not find service" in result.stderr:
            return Job(False)
        raise OpsError(
            f"launchctl print failed (exit {result.returncode}). Check the macOS GUI session."
        )
    pid = re.search(r"(?m)^\s*pid = ([1-9]\d*)$", result.stdout)
    running = re.search(r"(?m)^\s*state = running$", result.stdout)
    last_exit = re.search(r"(?m)^\s*last exit code = (-?\d+)$", result.stdout)
    return Job(
        True, int(pid[1]) if pid and running else None, int(last_exit[1]) if last_exit else None
    )


class ControllerJobs:
    def __init__(self, uid: int, agents: Path = LAUNCH_AGENTS, run: Runner = run_launchctl):
        self.uid, self.run = uid, run
        self.plist = agents / f"{LABEL}.plist"
        self.domain = f"gui/{uid}"
        self.target = f"{self.domain}/{LABEL}"

    def installation(self) -> Installation | None:
        return load_installation(self.plist, self.uid)

    def must(self, *args: str) -> str:
        result = self.run(list(args))
        if result.returncode:
            raise OpsError(
                f"launchctl {args[0]} failed (exit {result.returncode}). "
                "Check the macOS GUI session."
            )
        return result.stdout

    def job(self) -> Job:
        return inspect_job(self.run, self.target)

    def disabled(self) -> bool:
        output = self.must("print-disabled", self.domain)
        match = re.search(rf'"{re.escape(LABEL)}"\s*=>\s*(\w+)', output)
        return bool(match and match[1] in {"disabled", "true"})

    def start(self) -> None:
        if self.disabled():
            self.must("enable", self.target)
        if not self.job().loaded:
            self.must("bootstrap", self.domain, str(self.plist))
        if not self.job().loaded:
            raise OpsError("Delivery job did not load. Inspect GitHub controller status and logs.")

    def unload(
        self, installation: Installation, *, persist: bool, legacy_drained: bool = False
    ) -> None:
        job = self.job()
        if (
            job.loaded
            and installation.primary is None
            and (not legacy_drained or not (installation.state / "pause").is_file())
        ):
            raise OpsError(
                "Legacy controller has no drain lock. Follow the pinned refresh runbook."
            )
        with exclusive(installation.state / "reconcile.lock") as idle:
            if not idle:
                raise OpsError("Delivery reconciliation is in flight. Let it finish and retry.")
            if persist and not self.disabled():
                self.must("disable", self.target)
            if job.loaded:
                self.must("bootout", self.target)
            self.wait_for_unload()
            self.wait_for_exit(installation)

    def wait_for_unload(self) -> None:
        # launchd finishes bootout asynchronously, so the job can stay visible briefly.
        deadline = time.monotonic() + UNLOAD_TIMEOUT
        while self.job().loaded:
            if time.monotonic() >= deadline:
                raise OpsError("Delivery job is still loaded. Inspect status before retrying.")
            time.sleep(0.25)

    @staticmethod
    def wait_for_exit(installation: Installation) -> None:
        deadline = time.monotonic() + 15
        while True:
            with exclusive(installation.state / "service.lock") as stopped:
                if stopped:
                    return
            if time.monotonic() >= deadline:
                raise OpsError(
                    "Controller still holds service.lock. "
                    "Inspect the in-flight job before retrying."
                )
            time.sleep(0.25)

    def operate(self, command: str, installation: Installation) -> None:
        with exclusive(installation.state / "lifecycle.lock") as acquired:
            if not acquired:
                raise OpsError(
                    "Another controller lifecycle command is running. Retry after it exits."
                )
            if self.installation() != installation:
                raise OpsError("Controller installation changed. Retry using the current pin.")
            if command in {"stop", "restart"}:
                self.unload(installation, persist=command == "stop")
            if command in {"start", "restart"}:
                if not self.job().loaded:
                    self.wait_for_exit(installation)
                self.start()
            if command == "restart":
                self.verify_running(installation)
        if command == "stop":
            print(
                "GitHub controller stopped and disabled. "
                "Automatic PR merges and follow-up reconciliation are stopped."
            )
        else:
            print(f"GitHub controller {command} completed at pin {installation.pin}.")

    def verify_running(self, installation: Installation) -> None:
        deadline = time.monotonic() + 20
        while True:
            job = self.job()
            health, _ = process_health(installation, job)
            if health == "healthy":
                return
            if time.monotonic() >= deadline:
                raise OpsError(f"Controller process health is {health}. Inspect status and logs.")
            time.sleep(0.25)

    def status(self, installation: Installation | None) -> None:
        if installation is None:
            print("GitHub controller: not installed.")
            return
        job, disabled = self.job(), self.disabled()
        health, heartbeat = process_health(installation, job)
        mode = delivery_mode(installation.state)
        print(f"GitHub controller: installed pin {installation.pin}")
        print(
            f"  launchd: {'disabled' if disabled else 'enabled'}, "
            f"{'loaded' if job.loaded else 'unloaded'}, PID {job.pid or '-'}"
        )
        print(f"  process: {health}. Local delivery mode: {mode}.")
        print(
            f"  heartbeat: {timestamp(heartbeat.get('heartbeat_at'))}. "
            f"Last reconciliation: {timestamp(heartbeat.get('last_success_at'))}."
        )
        if job.last_exit is not None:
            print(f"  launchd last exit code: {job.last_exit}.")
        if disabled and not job.loaded:
            # Stopped on purpose (Issue #446). Its old sync and PR state is stale
            # and nothing waits for it, so report that instead of a repair step.
            print(f"  intentionally stopped. {MERGE_ON_GITHUB}")
        else:
            print_reconciliation(installation, heartbeat, health)
            print_sync(installation.state)
            print_branches(installation.state)
        if installation.release_state is not None:
            print_release(installation.release_state)


def delivery_mode(state: Path) -> str:
    if (state / "pause").exists():
        return "paused"
    return "active" if (state / "active").is_file() else "shadow"


def timestamp(value: Any) -> str:
    if type(value) in {int, float} and 0 < value < 253402300799:
        return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(value))
    return "unavailable"


def process_health(installation: Installation, job: Job) -> tuple[str, dict[str, Any]]:
    heartbeat = read_state(installation.state / "controller-status.json")
    if not job.loaded:
        return "stopped", heartbeat
    if job.pid is None:
        return "no running PID", heartbeat
    if heartbeat.get("pid") != job.pid or heartbeat.get("pin") != installation.pin:
        return "unverified heartbeat", heartbeat
    at = heartbeat.get("heartbeat_at")
    if not isinstance(at, (int, float)) or not 0 <= time.time() - at < HEARTBEAT_LIMIT:
        return "stale heartbeat", heartbeat
    return "healthy", heartbeat


def elapsed(seconds: float) -> str:
    minutes, second = divmod(int(max(seconds, 0)), 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours}h{minute:02d}m" if hours else f"{minute}m{second:02d}s"


def safe(value: Any) -> str | None:
    return value if isinstance(value, str) and SAFE_TEXT.fullmatch(value) else None


def lock_holders(path: Path, run: Callable[..., Any] = subprocess.run) -> list[str]:
    """Processes with a lock file open, from lsof; an open file is not proof of flock."""
    if not path.is_file():
        return []
    try:
        found = run(
            ["/usr/sbin/lsof", "-t", "--", str(path)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ["lsof unavailable"]
    holders = []
    for pid in sorted({line for line in found.stdout.split() if line.isdecimal()}, key=int):
        try:
            info = run(
                ["/bin/ps", "-o", "etime=,command=", "-p", pid],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            info = ""
        etime, _, command = info.partition(" ")
        module = re.search(r"-m (scripts\.[a-z_]+)(?: --config \S+)?(?: (cycle|run))?", command)
        label = (
            " ".join(filter(None, module.groups()))
            if module
            else Path(command.split(" ")[0] or "?").name
        )
        holders.append(f"PID {pid} ({label}, running {etime.strip() or '?'})")
    return holders


def print_reconciliation(
    installation: Installation, heartbeat: dict[str, Any], health: str, now: float | None = None
) -> None:
    """Reconciliation progress, independent of process liveness."""
    now = time.time() if now is None else now

    def number(key: str) -> float | None:
        value = heartbeat.get(key)
        return float(value) if isinstance(value, (int, float)) and type(value) is not bool else None

    success, failure = number("last_success_at"), number("last_failure_at")
    progress, started = number("progress_at"), number("phase_started_at")
    phase = safe(heartbeat.get("phase")) or "unknown"
    pr = heartbeat.get("pr") if type(heartbeat.get("pr")) is int else None
    target = f" for PR #{pr}" if pr else ""
    raw = heartbeat.get("last_error")
    reason = raw if isinstance(raw, str) and re.fullmatch(REASON, raw) else None
    count = heartbeat.get("consecutive_failures")
    failures = count if type(count) is int and count > 0 else int(reason is not None)
    failing = reason is not None and (success is None or (failure or 0) >= success)
    if health != "healthy":
        label = "UNKNOWN"
        action = "Restore process health first." + (f" Last error: {reason}." if reason else "")
    elif phase != "idle" and progress is not None and now - progress > STALL_LIMIT:
        holders = ", ".join(lock_holders(installation.state / "reconcile.lock")) or "none found"
        label = "STALLED"
        action = (
            f"'{phase}'{target} made no progress for {elapsed(now - progress)} "
            f"(phase began {timestamp(started)}); reconcile.lock open by {holders}. "
            + (f"Check PR #{pr} on GitHub for a completed merge or update, then " if pr else "")
            + "run make github-controller-restart; it refuses while reconciliation holds the lock."
        )
    elif failing and reason is not None and reason.startswith("Blocked"):
        label = "BLOCKED"
        action = f"{reason}. Inspect make github-controller-logs for the gate and resolve it."
    elif failing:
        label = "DEGRADED"
        action = (
            f"{failures} consecutive failure{'s' * (failures != 1)}; last: {reason}. "
            f"Retrying automatically at {timestamp(heartbeat.get('next_attempt_at'))}."
        )
    elif success is not None and now - success <= RECONCILE_LIMIT:
        label, action = "HEALTHY", ""
    elif success is not None:
        label = "DEGRADED"
        action = (
            f"No completed reconciliation for {elapsed(now - success)}. "
            "Check logs and GitHub access."
        )
    else:
        label, action = "UNKNOWN", "No completed reconciliation recorded yet."
    if "phase" not in heartbeat:
        current = ""  # A pin from before #437 records no phase.
    elif phase != "idle" and started is not None:
        current = f" Current: {phase}{target} for {elapsed(now - started)}."
    else:
        current = f" Current: {phase}{target}."
    print(f"  reconciliation: {label}.{current}" + (f" {action}" if action else ""))


def mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def release_age(record: dict[str, Any], now: float) -> float | None:
    try:
        found = datetime.strptime(str(record.get("discovered_at")), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    return float(now - found.replace(tzinfo=UTC).timestamp())


def print_release(path: Path, now: float | None = None) -> None:
    """Release-agent health from its own state: deployed, in-flight and failed releases."""
    now = time.time() if now is None else now
    state = read_state(path)
    if not state:
        print("  release: UNKNOWN. Release agent state is unavailable.")
        return
    running, agent = mapping(state.get("running")), mapping(state.get("agent"))
    listed = state.get("releases")
    releases = [mapping(r) for r in listed] if isinstance(listed, list) else []
    deployed = display_sha(running.get("sha"))
    verified = " (verified)." if running.get("verified") is True else " (unverified)."
    print(
        f"  release agent: {safe(agent.get('activity')) or 'unknown'}, "
        f"target {display_sha(agent.get('target_sha'))}. Deployed {deployed}{verified}"
    )
    if holders := lock_holders(path.parent / "agent.lock"):
        print(f"  agent.lock open by: {', '.join(holders)}.")
    latest = releases[-1] if releases else {}
    sha, phase = display_sha(latest.get("sha")), safe(latest.get("state")) or "unknown"
    action = safe(mapping(latest.get("retry_action")).get("reason")) or ""
    if phase == "SUCCEEDED" and latest.get("sha") == running.get("sha"):
        print(f"  release: HEALTHY. {sha} deployed.")
    elif phase == "FAILED":
        raw = latest.get("outcome")
        outcome = re.sub(r"[^\x20-\x7e]", " ", raw)[:300] if isinstance(raw, str) else ""
        failed = 0
        for record in reversed(releases):
            if record.get("state") != "FAILED":
                break
            failed += 1
        print(
            f"  release: BLOCKED (Admin: Intervention required). {sha} FAILED: "
            f"{outcome or 'no outcome recorded.'} "
            f"Action: {action or 'follow the release recovery procedure.'}"
            + (
                f" {failed} consecutive releases failed; deployed stays {deployed}."
                if failed > 1
                else ""
            )
        )
    elif phase in {"SUPERSEDED", "SUCCEEDED"}:
        print(f"  release: {phase} {sha}. Deployed {deployed}.")
    else:
        age = release_age(latest, now)
        stalled = age is not None and age > RELEASE_STALL_LIMIT
        print(
            f"  release: {'STALLED' if stalled else 'WORKING'}. {sha} {phase}"
            + (f" for {elapsed(age)}." if age is not None else ".")
            + (f" {action}" if action else "")
            + (" Exceeds the release bound; inspect the release agent log." if stalled else "")
        )


def print_sync(state: Path) -> None:
    status = read_state(state / "main-sync.json")
    outcome = status.get("outcome")
    if outcome not in ("BLOCKED", "RETRY", "UP_TO_DATE", "FAST_FORWARDED"):
        print("  local main: no sync recorded.")
        return
    remote, local = (status.get(key) for key in ("remote_sha", "local_sha"))
    print(
        f"  local main: {outcome}. Observed GitHub main {display_sha(remote)}. "
        f"Local {display_sha(local)}."
    )
    success, attempted = (status.get(key) for key in ("last_success_at", "attempted_at"))
    print(f"  sync attempt: {iso_timestamp(attempted)}. Last success: {iso_timestamp(success)}.")
    reason = status.get("reason")
    if isinstance(reason, str) and re.fullmatch(r"[A-Za-z .,-]{1,150}", reason):
        print(f"  sync reason: {reason}")


def print_branches(state: Path) -> None:
    records = read_state(state / "branch-freshness.json")
    if not records:
        return
    print("  PR branch freshness")
    for number, data in records.items():
        if not number.isdecimal() or not isinstance(data, dict):
            continue
        print(
            f"    PR #{number} {data.get('state', '-')} {data.get('review', '')} "
            f"head {display_sha(data.get('head'))} base {display_sha(data.get('base'))} "
            f"at {timestamp(data.get('at'))}"
        )
        print(f"      Author: {data.get('owner', '-')}. {data.get('reason', '')}")
        if data.get("attempted_head"):
            print(
                f"      Last update request: head {display_sha(data.get('attempted_head'))} "
                f"base {display_sha(data.get('attempted_base'))} at "
                f"{timestamp(data.get('attempted_at'))}"
            )


def display_sha(value: Any) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) else "-"


def iso_timestamp(value: Any) -> str:
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:.]+\+00:00", value):
        return value
    return "unavailable"


def logs(installation: Installation, uid: int, lines: int, follow: bool) -> None:
    path = installation.state / "service.log"
    if not own_file(path, uid):
        raise OpsError(
            "No trusted controller log is available. Inspect installation and launchd status."
        )
    args = ["/usr/bin/tail", "-n", str(lines)]
    if follow:
        args.append("-F")
    with subprocess.Popen(
        [*args, str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as process:
        assert process.stdout is not None
        try:
            shown = 0
            for raw in process.stdout:
                line = raw.decode("utf-8", errors="replace").rstrip("\n")
                if LOG_LINE.fullmatch(line):
                    print(line, flush=True)
                    shown += 1
            if process.wait() != 0:
                raise OpsError("Controller log could not be read.")
            if shown == 0:
                print("No recognized controller messages in the selected lines.")
        except KeyboardInterrupt:
            process.terminate()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("start", "stop", "restart", "status", "logs"))
    parser.add_argument("--lines", type=int, default=50, choices=range(1, 1001), metavar="1-1000")
    parser.add_argument("--follow", action="store_true")
    args = parser.parse_args(argv)
    jobs = ControllerJobs(os.getuid())
    try:
        installation = jobs.installation()
        if args.command == "status":
            jobs.status(installation)
        elif installation is None:
            raise OpsError(
                "GitHub controller is not installed. Follow docs/ci.md to install the trusted pin."
            )
        elif args.command == "logs":
            logs(installation, jobs.uid, args.lines, args.follow)
        else:
            jobs.operate(args.command, installation)
    except OpsError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError):
        print(
            "error: controller operation failed. "
            "Check service state permissions and the macOS GUI session.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
