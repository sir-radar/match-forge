"""Stop abandoned worktree Docker Compose services after five idle hours.

Every linked worktree owns a Compose project `mf-wt-<slug>-<hash>`
(scripts/compose-project.sh). Storage lifecycle removes a merged worktree with
its stopped containers, but a running service blocks that removal, so a stack
started once kept PostgreSQL and Redis running for days. This job closes that
gap. It only ever runs `docker stop`: containers, volumes and the worktree stay,
and `./scripts/compose.sh up -d --wait` in the worktree brings the stack back.

A project is stopped only when all of these hold at the same check:

- its name is `mf-wt-…` and equals the name derived from the working directory
  Compose recorded, so the operating `football-forecasting` project, release
  rehearsal containers and CI projects are never selected;
- nothing uses it now: no client session in its PostgreSQL, no process working
  inside the worktree or naming it in its arguments;
- it has been seen at least twice, and for the policy's inactivity window
  (`lifecycle_cleanup.inactivity_seconds`, never under five hours) none of these
  changed: the container start, the worktree's HEAD or reflog, its newest file,
  and PostgreSQL's inserted, updated and deleted row counters.

`audit` prints every worktree project with its evidence, `reap` stops eligible
ones (at most ten a run, at most once per `--min-interval`), and `summary`
prints the lines `make services-status` shows. The release agent supervisor
runs `reap` after each cycle. Decisions are appended to
`.local/worktree-services/events.jsonl` in the workspace.
"""

from __future__ import annotations

import argparse
import calendar
import contextlib
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

OPERATING_PROJECT = "football-forecasting"
MIN_INACTIVITY = 5 * 60 * 60
MAX_PER_RUN = 10
SKIP_DIRS = {".git", "node_modules", "target", ".venv", ".next", ".local", "__pycache__", "dist"}
SCAN_LIMIT = 20_000
DEFAULT_CONFIG = Path.home() / ".config" / "matchforge" / "release-agent.json"

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def run(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(args), capture_output=True, text=True, timeout=60, check=False)


def expected_project(working_dir: str) -> str:
    """The name scripts/compose-project.sh gives the worktree at this physical path."""
    slug = re.sub(r"[^a-z0-9\n]", "-", Path(working_dir).name.lower())[:24]
    return f"mf-wt-{slug}-{hashlib.sha256(working_dir.encode()).hexdigest()[:12]}"


@dataclass
class Container:
    id: str
    name: str
    service: str
    running: bool
    started_at: float | None


@dataclass
class Project:
    name: str
    working_dir: str
    containers: list[Container] = field(default_factory=list)

    @property
    def running(self) -> list[Container]:
        return [c for c in self.containers if c.running]


def list_projects(runner: Runner = run) -> list[Project]:
    listed = runner(["docker", "ps", "-aq", "--filter", "label=com.docker.compose.project"])
    if listed.returncode != 0:
        raise RuntimeError(f"docker ps failed: {listed.stderr.strip()}")
    ids = listed.stdout.split()
    if not ids:
        return []
    inspected = runner(["docker", "inspect", *ids])
    if inspected.returncode != 0:
        raise RuntimeError(f"docker inspect failed: {inspected.stderr.strip()}")
    projects: dict[str, Project] = {}
    for item in json.loads(inspected.stdout):
        labels = item.get("Config", {}).get("Labels") or {}
        name = labels.get("com.docker.compose.project", "")
        if not name.startswith("mf-wt-"):
            continue
        project = projects.setdefault(
            name, Project(name, labels.get("com.docker.compose.project.working_dir", ""))
        )
        state = item.get("State") or {}
        started = state.get("StartedAt", "")
        project.containers.append(
            Container(
                id=item["Id"][:12],
                name=item.get("Name", "").lstrip("/"),
                service=labels.get("com.docker.compose.service", ""),
                running=bool(state.get("Running")),
                started_at=_utc(started),
            )
        )
    return sorted(projects.values(), key=lambda p: p.name)


def _utc(value: str) -> float | None:
    match = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", value or "")
    if not match or value.startswith("0001-"):
        return None
    return float(calendar.timegm(time.strptime(match.group(1), "%Y-%m-%dT%H:%M:%S")))


@dataclass
class Evidence:
    project: str
    working_dir: str
    worktree_exists: bool
    owned: bool
    running: int
    stopped: int
    sessions: int | None = None
    row_changes: int | None = None
    processes: int = 0
    last_start: float | None = None
    last_git: float | None = None
    last_file: float | None = None
    postgres_unreadable: bool = False
    activity_error: str | None = None
    use: list[str] = field(default_factory=list)


def database_activity(project: Project, runner: Runner) -> tuple[int | None, int | None]:
    """Open client sessions and cumulative inserted+updated+deleted rows, or None."""
    postgres = next((c for c in project.running if c.service == "postgres"), None)
    if postgres is None:
        return None, None
    user = runner(["docker", "exec", postgres.id, "printenv", "POSTGRES_USER"]).stdout.strip()
    if not user:
        return None, None
    query = (
        "SELECT (SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend' "
        "AND pid<>pg_backend_pid()), (SELECT COALESCE(sum(tup_inserted+tup_updated+tup_deleted),0) "
        "FROM pg_stat_database)"
    )
    result = runner(
        [
            "docker",
            "exec",
            postgres.id,
            "psql",
            "-U",
            user,
            "-d",
            "postgres",
            "-XAtF",
            " ",
            "-c",
            query,
        ]
    )
    parts = result.stdout.split()
    if result.returncode != 0 or len(parts) != 2:
        return None, None
    return int(parts[0]), int(parts[1])


def processes_using(path: str, runner: Runner) -> int:
    """Processes working inside the worktree or naming it in their arguments."""
    count = 0
    cwd = runner(["lsof", "-a", "-d", "cwd", "-Fn"])
    for line in cwd.stdout.splitlines():
        if line.startswith("n") and (line[1:] == path or line[1:].startswith(path + "/")):
            count += 1
    me = os.getpid()
    for line in runner(["ps", "-axo", "pid=,args="]).stdout.splitlines():
        pid, _, args = line.strip().partition(" ")
        if pid.isdigit() and int(pid) != me and path in args and "worktree_services" not in args:
            count += 1
    return count


def git_activity(path: str, runner: Runner) -> float | None:
    """Newest change to HEAD or the reflog. The index is left out: `git status`
    from any observer rewrites it without anyone working."""
    result = runner(["git", "-C", path, "rev-parse", "--path-format=absolute", "--git-dir"])
    if result.returncode != 0:
        return None
    git_dir = Path(result.stdout.strip())
    times = []
    for name in ("HEAD", "logs/HEAD"):
        with contextlib.suppress(OSError):
            times.append((git_dir / name).stat().st_mtime)
    return max(times) if times else None


def newest_file(path: str, limit: int = SCAN_LIMIT) -> float | None:
    """Newest mtime among at most `limit` entries, skipping build and dependency trees."""
    newest = None
    seen = 0
    stack = [path]
    while stack and seen < limit:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    seen += 1
                    if seen >= limit:
                        break
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name not in SKIP_DIRS:
                                stack.append(entry.path)
                            continue
                        mtime = entry.stat(follow_symlinks=False).st_mtime
                    except OSError:
                        continue
                    newest = mtime if newest is None else max(newest, mtime)
        except OSError:
            continue
    return newest


def observe(project: Project, runner: Runner = run) -> Evidence:
    path = project.working_dir
    exists = bool(path) and Path(path).is_dir()
    evidence = Evidence(
        project=project.name,
        working_dir=path,
        worktree_exists=exists,
        owned=bool(path) and expected_project(path) == project.name,
        running=len(project.running),
        stopped=len(project.containers) - len(project.running),
    )
    starts = [c.started_at for c in project.running if c.started_at]
    evidence.last_start = max(starts) if starts else None
    if not project.running or not evidence.owned:
        return evidence
    try:
        evidence.sessions, evidence.row_changes = database_activity(project, runner)
        evidence.postgres_unreadable = evidence.row_changes is None and any(
            c.service == "postgres" for c in project.running
        )
        if evidence.sessions:
            evidence.use.append(f"{evidence.sessions} PostgreSQL client session(s)")
        if exists:
            evidence.processes = processes_using(path, runner)
            if evidence.processes:
                evidence.use.append(f"{evidence.processes} process(es) in or naming the worktree")
            evidence.last_git = git_activity(path, runner)
            evidence.last_file = newest_file(path)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        evidence.activity_error = str(error)
    return evidence


# ---------------------------------------------------------------------------
# Durable state: the last observation of each project, so an unchanged row
# counter can prove idleness across checks and restarts.


@dataclass
class Decision:
    project: str
    action: str  # STOP, KEEP, SKIP
    reason: str
    idle_seconds: float | None = None


def inactivity_seconds(policy_path: Path | None) -> int:
    seconds = MIN_INACTIVITY
    if policy_path and policy_path.is_file():
        with contextlib.suppress(ValueError, OSError, AttributeError):
            configured = json.loads(policy_path.read_text()).get("lifecycle_cleanup", {})
            seconds = int(configured.get("inactivity_seconds", seconds))
    return max(MIN_INACTIVITY, seconds)


def decide(
    evidence: Evidence, previous: dict[str, Any] | None, now: float, window: int
) -> tuple[Decision, dict[str, Any]]:
    """Pure decision from this observation and the stored one."""
    record = record_activity(evidence, previous, now)
    last_activity = record["last_activity"]
    idle = now - last_activity if last_activity else None
    action, reason = judge(evidence, record, idle, window)
    return Decision(evidence.project, action, reason, idle), record


def record_activity(
    evidence: Evidence, previous: dict[str, Any] | None, now: float
) -> dict[str, Any]:
    """Fold this observation into the stored record; any change is activity now."""
    record = dict(previous or {})
    record.setdefault("first_seen", now)
    last_activity = record.get("last_activity", 0.0)
    if evidence.row_changes is not None and evidence.row_changes != record.get("row_changes"):
        if "row_changes" in record:
            last_activity = max(last_activity, now)
        record["row_changes"] = evidence.row_changes
    for value in (evidence.last_start, evidence.last_git, evidence.last_file):
        if value:
            last_activity = max(last_activity, value)
    if evidence.use:
        last_activity = now
    # Without any timestamp (a deleted worktree) the window starts when first seen.
    record["last_activity"] = last_activity or record["first_seen"]
    record["last_seen"] = now
    usable = not (evidence.activity_error or evidence.postgres_unreadable)
    record["observations"] = int(record.get("observations", 0)) + int(usable)
    return record


def judge(
    evidence: Evidence, record: dict[str, Any], idle: float | None, window: int
) -> tuple[str, str]:
    if not evidence.owned:
        return "SKIP", "project name does not match its working directory"
    if not evidence.running:
        return "KEEP", "no running containers"
    if evidence.use:
        return "KEEP", "in use: " + "; ".join(evidence.use)
    if evidence.activity_error:
        return "KEEP", f"activity check failed: {evidence.activity_error}"
    if evidence.postgres_unreadable:
        return "KEEP", "PostgreSQL activity could not be read"
    if record["observations"] < 2:
        return "KEEP", "first observation; idleness not yet proven"
    if idle is None or idle < window:
        return "KEEP", f"active within the last {window // 3600}h"
    return "STOP", f"idle for {idle / 3600:.1f}h"


@contextlib.contextmanager
def exclusive(path: Path) -> Iterator[bool]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def state_dir(workspace: Path) -> Path:
    return workspace / ".local" / "worktree-services"


def load_state(directory: Path) -> dict[str, Any]:
    try:
        state = json.loads((directory / "state.json").read_text())
    except (OSError, ValueError):
        state = None
    return state if isinstance(state, dict) else {"projects": {}}


def save_state(directory: Path, state: dict[str, Any]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / "state.json.tmp"
    temporary.write_text(json.dumps(state, indent=1, sort_keys=True))
    temporary.replace(directory / "state.json")


def append_event(directory: Path, event: dict[str, Any]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "events.jsonl").open("a") as handle:
        handle.write(json.dumps(event, sort_keys=True) + "\n")


def stop_idle_project(
    project_name: str,
    record: dict[str, Any],
    window: int,
    runner: Runner,
    now: Callable[[], float],
) -> tuple[Decision, dict[str, Any]]:
    # Re-read the containers as well as activity. A database write, restart or
    # failed observation between selection and this check must prevent a stop.
    try:
        recent = next((p for p in list_projects(runner) if p.name == project_name), None)
        if recent is None:
            return Decision(project_name, "KEEP", "project no longer present"), record
        decision, record = decide(observe(recent, runner), record, now(), window)
        if decision.action != "STOP":
            return decision, record
        result = runner(["docker", "stop", *(c.id for c in recent.running)])
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as error:
        return Decision(project_name, "KEEP", f"could not verify or stop project: {error}"), record
    if result.returncode != 0:
        return Decision(
            project_name, "KEEP", f"docker stop failed: {result.stderr.strip()}"
        ), record
    record["stopped_at"] = now()
    return decision, record


def reap(
    workspace: Path,
    policy_path: Path | None,
    *,
    dry_run: bool = False,
    min_interval: float = 0,
    runner: Runner = run,
    now: Callable[[], float] = time.time,
) -> list[Decision]:
    directory = state_dir(workspace)
    with exclusive(directory / "reap.lock") as acquired:
        if not acquired:
            return []
        state = load_state(directory)
        started = now()
        if min_interval and started - float(state.get("last_run", 0)) < min_interval:
            return []
        window = inactivity_seconds(policy_path)
        decisions = []
        stop_attempts = 0
        known = state.setdefault("projects", {})
        projects = list_projects(runner)
        for project in projects:
            evidence = observe(project, runner)
            decision, record = decide(evidence, known.get(project.name), now(), window)
            if decision.action == "STOP" and (dry_run or stop_attempts >= MAX_PER_RUN):
                decision = Decision(
                    decision.project,
                    "KEEP",
                    ("dry run: would stop, " if dry_run else "run limit reached, ")
                    + decision.reason,
                    decision.idle_seconds,
                )
            if decision.action == "STOP":
                stop_attempts += 1
                decision, record = stop_idle_project(project.name, record, window, runner, now)
                append_event(
                    directory,
                    {
                        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now())),
                        "evidence": asdict(evidence),
                        **asdict(decision),
                    },
                )
            known[project.name] = record
            decisions.append(decision)
        live = {project.name for project in projects}
        for name in [n for n in known if n not in live]:
            del known[name]
        if not dry_run:
            state["last_run"] = started
        save_state(directory, state)
        return decisions


def summary_lines(workspace: Path, runner: Runner = run) -> list[str]:
    projects = list_projects(runner)
    running = [p for p in projects if p.running]
    containers = sum(len(p.running) for p in projects)
    stopped = sum(len(p.containers) - len(p.running) for p in projects)
    lines = [
        f"  worktree Compose stacks: {len(running)} running ({containers} containers),"
        f" {stopped} stopped containers"
    ]
    state = load_state(state_dir(workspace))
    last = state.get("last_run")
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(last)) if last else "never"
    lines.append(f"  idle-stack check: last run {stamp}; stops stacks idle for 5h or more")
    for project in running:
        record = state.get("projects", {}).get(project.name, {})
        activity = record.get("last_activity")
        idle = f"{(time.time() - activity) / 3600:.1f}h idle" if activity else "not yet observed"
        lines.append(f"    {project.name}: {len(project.running)} running, {idle}")
    return lines


def workspace_from(config: Path) -> Path:
    try:
        return Path(json.loads(config.read_text())["workspace"])
    except (OSError, ValueError, KeyError):
        common = run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"]
        ).stdout.strip()
        return Path(common).parent if common else Path.cwd()


def default_policy() -> Path | None:
    configured = os.environ.get("MATCHFORGE_STORAGE_POLICY")
    return Path(configured) if configured else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Stop worktree Compose stacks idle for five hours."
    )
    parser.add_argument("action", choices=("audit", "reap", "summary"))
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--policy", type=Path, help="storage policy with lifecycle_cleanup")
    parser.add_argument("--min-interval", type=float, default=0, help="seconds between reap runs")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    workspace = args.workspace or workspace_from(args.config)
    try:
        if args.action == "summary":
            print("\n".join(summary_lines(workspace)))
            return 0
        if args.action == "audit":
            window = inactivity_seconds(args.policy or default_policy())
            state = load_state(state_dir(workspace)).get("projects", {})
            for project in list_projects():
                evidence = observe(project)
                decision, _ = decide(evidence, state.get(project.name), time.time(), window)
                print(
                    json.dumps({**asdict(evidence), "decision": asdict(decision)}, sort_keys=True)
                )
            return 0
        decisions = reap(
            workspace,
            args.policy or default_policy(),
            dry_run=args.dry_run,
            min_interval=args.min_interval,
        )
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        print(f"worktree services: {error}", file=sys.stderr)
        return 1
    for decision in decisions:
        if decision.action == "STOP" or args.dry_run:
            print(f"{decision.action} {decision.project}: {decision.reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
