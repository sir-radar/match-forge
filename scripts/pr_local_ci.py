"""Run the selected CI plan locally for one exact merge tree (Issue #393).

The runner is trusted host code. It builds the merge preview of a reviewed head
into an exact main commit, selects jobs with the trusted CI classifier, prepares
locked dependencies with network access, and then runs the candidate's checks
inside a macOS sandbox without internet, keychain, operating ports or secrets.
The signed evidence names the base, merge tree, plan, job results and runner.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts import ci_coverage, release_operations, release_risk

EVIDENCE_VERSION = 1
LOG = logging.getLogger("matchforge-local-ci")
ROOT = Path(__file__).resolve().parents[1]
RUNNER_SOURCES = (
    "scripts/pr_local_ci.py",
    "scripts/ci_coverage.py",
    "scripts/ci_selection.py",
    ".github/scripts/classify_makefile.py",
)
JOB_TIMEOUT = 45 * 60
# Browser pages load Google Fonts, as on hosted runners. These jobs may reach the
# internet; every file, keychain and operating-port denial still applies.
INTERNET_JOBS = frozenset({"browser", "integration-live"})
# merge-tree --write-tree needs Git 2.38+. Homebrew's Git on the operating host
# is older and first on the release agent's PATH; the system Git is current.
GIT = "/usr/bin/git"
# Plan job → integration shard used by `make integration-check`.
SHARDS = {
    "storage": "core",
    "storage-identity": "identity",
    "storage-recovery": "recovery",
    "go-serving": "serving",
    "live": "live",
}
POLICY_TESTS = (
    "tests/test_ci_change_classification.py tests/test_ci_performance.py "
    "tests/test_pr_delivery.py tests/test_pr_review_refresh.py tests/test_pr_ci_window.py "
    "tests/test_release_risk.py "
    "tests/test_release_operations.py tests/test_database_isolation.py"
)
RECOVERY_TESTS = (
    "tests/test_release_rehearsal.py tests/test_release_backup_store.py "
    "tests/test_release_agent.py::test_configuration_repair_resumes_verified_backup_and_real_migration"
)
# Classifier comparisons spent searching earlier authenticated runs for reusable
# job results. Every record is screened; the most relevant are compared first.
REUSE_COMPARISONS = 40
# Plan jobs whose shard ci_selection can narrow to a focused integration test list.
FOCUSED_SHARDS = ("storage", "storage-identity", "storage-recovery", "live")
# Plan flags that add commands to a job: a reused result must have run them too.
FLAGS = ("numerical", "integration", "go_checks", "go_database")
# Per-job flags: only a job whose own behaviour depends on a flag requires it on reuse.
JOB_FLAGS: dict[str, frozenset[str]] = {
    "python": frozenset({"numerical"}),
    "go": frozenset({"go_checks", "integration"}),
    "integration-core": frozenset({"go_database"}),
}
ALL_REPORT_JOBS = ("policy", "python", "go", "rust", "frontend", "browser", *SHARDS)
ENV_NAMES = ("python", "go", "rust", "frontend", "database")
FOCUS_LIST = re.compile(r"[A-Za-z0-9_./ -]+")
# Jobs whose build outputs later jobs in the same checkout use.
PRODUCERS = {
    "go": frozenset(f"integration-{shard}" for shard in SHARDS.values()),
    "frontend": frozenset({"browser", "integration-live"}),
}
# Cheap or merge-specific checks that always run; "coverage" combines the evidence of
# the jobs below (scripts/ci_coverage.py).
UNREUSABLE = frozenset({"release-safety", "dependencies", "baseline", "coverage"})
# Jobs whose pytest runs are measured for combined unit and integration coverage.
MEASURED = frozenset({"python", *(f"integration-{shard}" for shard in SHARDS.values())})
# Coverage verdicts that measured too little to serve as a baseline.
COVERAGE_UNUSABLE = ("coverage incomplete", "coverage unverifiable")
# Percentage points of timing-dependent lines (retries, races) two runs may differ by.
COVERAGE_TOLERANCE = 0.1
# Records whose finished jobs count: completed runs, and runs a crash, reboot, error or
# stop interrupted ("running" is the checkpoint a live run rewrites after every job).
# Only a job's own success is adopted; the run's overall status never is.
RESUMABLE = frozenset({"success", "failure", "running", "error"})
# What a merge gate accepts as a finished run of every planned job.
FINISHED = frozenset({"success", "failure"})
FIXED_COMMIT = {
    "GIT_AUTHOR_NAME": "MatchForge local CI",
    "GIT_AUTHOR_EMAIL": "local-ci@matchforge.invalid",
    "GIT_AUTHOR_DATE": "2026-11-21T00:00:00Z",
    "GIT_COMMITTER_NAME": "MatchForge local CI",
    "GIT_COMMITTER_EMAIL": "local-ci@matchforge.invalid",
    "GIT_COMMITTER_DATE": "2026-11-21T00:00:00Z",
}


# Lines that name one failure, normalized so the same failure on the base and on a
# PR compare equal: pytest node IDs, Go/Rust test names, and lint findings without
# line numbers. A failed job without such lines cannot be shown to be pre-existing.
FAILURE_LINES = (
    (re.compile(r"^(?:FAILED|ERROR) (\S+)"), r"\1"),
    (re.compile(r"^--- FAIL: (\S+)"), r"go test \1"),
    (re.compile(r"^test (\S+) \.\.\. FAILED$"), r"rust test \1"),
    (re.compile(r"^(Coverage failure: total of \d+ is less than fail-under=\d+)$"), r"\1"),
    (re.compile(r"^.*?/(\.venv/\S+\.py):\d+(?::\d+)?: (.+)$"), r"\1: \2"),
    (re.compile(r"^(\S+\.\w+):\d+(?::\d+)?: (.+)$"), r"\1: \2"),
    (re.compile(r"^.*goose run: ERROR (\S+?):"), r"migration \1"),
    (re.compile(r"^\s*\[(\w+)\] › (\S+?):\d+:\d+ › (.+?)\s*$"), r"playwright [\1] \2 › \3"),
)


def failure_signatures(text: str) -> list[str]:
    """The normalized failures a job's log names, sorted and unique."""
    found = set()
    for line in text.splitlines():
        for pattern, replacement in FAILURE_LINES:
            matched = pattern.match(line)
            if matched:
                found.add(matched.expand(replacement).strip())
                break
    return sorted(found)[:500]


# A pytest run that reached its summary: some test executed and reported.
TESTS_RAN = re.compile(r"^=*\s*(?:\d+ \w+, )*\d+ (?:passed|failed)\b.* in [\d.]+s", re.MULTILINE)


def setup_failures(name: str, text: str) -> list[str]:
    """A test job that failed before its tests reported: initialization, an empty
    or skipped suite, or a crash. It verifies nothing, so it is never pre-existing."""
    if (name == "python" or name.startswith("integration")) and not TESTS_RAN.search(text):
        return [f"setup {name}: tests did not run"]
    return []


NO_COMPARISON = "0" * 40  # no such commit: the trusted classifier selects every job


class JobFailed(Exception):
    """A selected check exited unsuccessfully: the change is not verified."""


def result_name(job: str) -> str:
    """The evidence name of a plan job."""
    return f"integration-{SHARDS[job]}" if job in SHARDS else job


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def runner_digest() -> str:
    digest = hashlib.sha256()
    for relative in RUNNER_SOURCES:
        digest.update(relative.encode() + b"\0" + (ROOT / relative).read_bytes())
    return digest.hexdigest()


def config_digest(state: Path) -> str:
    """The runner configuration (tool PATH, workspace, protected ports) a result used."""
    return hashlib.sha256((state / "config.json").read_bytes()).hexdigest()


def python_tests_cover(earlier: str, current: str) -> bool:
    """An earlier Python result stands for this run only if it ran at least these tests."""
    if earlier == "all" or current == "none":
        return True
    if current == "all" or earlier == "none":
        return False
    return set(current.split()) <= set(earlier.split())


def integration_focus(plan: dict[str, Any]) -> dict[str, str]:
    """Each focused shard job's test list; plans before per-shard focus share one list."""
    raw = plan.get("integration_focus")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    shared = plan.get("integration_tests", "all")
    found = raw if isinstance(raw, dict) else {}
    return {job: str(found.get(job, shared)) for job in FOCUSED_SHARDS}


def narrowed(current: str, changed: str) -> str:
    """The tests to rerun: the current selection that the later change can affect."""
    if changed == "none":
        return "none"
    if changed == "all":
        return current
    if current == "all":
        return changed
    return " ".join(sorted(set(current.split()) & set(changed.split()))) or "none"


def required_environments(selected: Iterable[str]) -> tuple[list[str], list[str]]:
    """Return (required, skipped) environment setups for the selected un-reused jobs."""
    jobs = set(selected)
    needed_map = {
        "python": bool(jobs & {"python", "policy", *SHARDS}),
        "go": bool(jobs & {"go", *SHARDS}),
        "rust": bool(jobs & {"rust"}),
        "frontend": bool(jobs & {"frontend", "browser", "live"}),
        "database": bool(jobs & set(SHARDS)),
    }
    return (
        [name for name in ENV_NAMES if needed_map[name]],
        [name for name in ENV_NAMES if not needed_map[name]],
    )


def describe(
    plan: dict[str, Any],
    *,
    reused: dict[str, str] | None = None,
    partial: dict[str, tuple[str, str]] | None = None,
    skipped_envs: list[str] | None = None,
    full: bool = False,
) -> str:
    """The plan as people read it, logged before any job starts."""

    def count(tests: str) -> str:
        return tests if tests in {"all", "none"} else f"{len(tests.split())} file(s)"

    selected = list(plan["plan"])
    omitted = sorted(set(ALL_REPORT_JOBS) - set(selected))
    lines = [
        f"CI plan ({plan.get('reason')}): {', '.join(selected) or 'baseline only'}",
    ]
    if plan.get("base") or plan.get("paths") is not None:
        changed_count = len(plan.get("paths") or ())
        base_label = str(plan.get("base", ""))[:12] or "none"
        lines.append(f"  Base: {base_label} ({changed_count} path(s))")
    lines.append(f"  Omitted subsystems: {', '.join(omitted) or 'none'}")
    lines.append(f"  Python unit tests: {count(plan.get('python_tests', 'all'))}")
    focus = integration_focus(plan)
    for job in FOCUSED_SHARDS:
        if job in selected:
            extra = (
                " + Go database suites"
                if job == "storage" and plan.get("go_database") == "true"
                else ""
            )
            lines.append(f"  integration-{SHARDS[job]}: {count(focus[job])}{extra}")
    if reused:
        lines.append(f"  Reused signed jobs: {', '.join(sorted(reused))}")
    if partial:
        items = ", ".join(
            f"{name} ({count(tests)})" for name, (_key, tests) in sorted(partial.items())
        )
        lines.append(f"  Partially reused jobs: {items}")
    if skipped_envs is not None:
        needed_envs = [name for name in ENV_NAMES if name not in skipped_envs]
        lines.append(f"  Environments required: {', '.join(needed_envs) or 'none'}")
        lines.append(f"  Environments skipped: {', '.join(skipped_envs) or 'none'}")
    if full:
        lines.append("  Full regression mode: yes (no change-based exclusions)")
    wide = plan.get("wide_reasons") or []
    lines.append(
        "  Full-scope reasons:" if wide else "  Full-scope reasons: none (focused throughout)"
    )
    lines += [f"    {reason}" for reason in wide]
    return "\n".join(lines)


def key_for(base: str, tree: str) -> str:
    return f"{base}-{tree}"


def canonical(record: dict[str, Any]) -> bytes:
    return json.dumps({k: v for k, v in record.items() if k != "mac"}, sort_keys=True).encode()


def signing_key(state: Path) -> bytes:
    path = state / "evidence.key"
    info = path.lstat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("evidence.key must be an owner-only file")
    return bytes.fromhex(path.read_text().strip())


def sign(state: Path, record: dict[str, Any]) -> dict[str, Any]:
    record["mac"] = hmac.new(signing_key(state), canonical(record), hashlib.sha256).hexdigest()
    return record


def read_evidence(state: Path, base: str, tree: str) -> dict[str, Any] | None:
    """Return authentic evidence for this exact base and merge tree, if any."""
    path = state / "evidence" / f"{key_for(base, tree)}.json"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Local CI evidence must be owner-only")
    record = dict(json.loads(path.read_text()))
    expected = hmac.new(signing_key(state), canonical(record), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(str(record.get("mac", "")), expected):
        raise ValueError(f"Local CI evidence {path.name} failed authentication")
    if (record["version"], record["base"], record["tree"]) != (EVIDENCE_VERSION, base, tree):
        raise ValueError(f"Local CI evidence {path.name} does not match its key")
    return record


def write_evidence(state: Path, record: dict[str, Any]) -> None:
    directory = state / "evidence"
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / f"{key_for(record['base'], record['tree'])}.json"
    staging = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    staging.write_text(json.dumps(sign(state, record), indent=2, sort_keys=True) + "\n")
    staging.chmod(0o600)
    staging.replace(path)


def git(gitdir: Path, *args: str, env: dict[str, str] | None = None) -> str:
    return subprocess.run(
        [GIT, f"--git-dir={gitdir}", "-c", "core.hooksPath=/dev/null", *args],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
        env={**os.environ, **(env or {})},
    ).stdout.strip()


def merge_tree(gitdir: Path, base: str, head: str) -> str:
    """The tree GitHub's merge of head into base produces, or ValueError on conflict."""
    result = subprocess.run(
        [GIT, f"--git-dir={gitdir}", "merge-tree", "--write-tree", base, head],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode == 1:
        raise ValueError("MERGE_CONFLICT")
    result.check_returncode()
    return result.stdout.split()[0]


# Selections this large start pytest-xdist workers (as `make test-coverage` does).
PARALLEL_FROM = 8
PYTEST_WORKERS = 6


class Runner:
    def __init__(
        self,
        state: Path,
        source: Path,
        base: str,
        head: str,
        full: bool = False,
        only: frozenset[str] = frozenset(),
    ) -> None:
        self.state, self.source, self.base, self.head = state, source, base, head
        self.full = full  # a baseline: every job, as when no comparison is available
        # A targeted baseline reproduces only these jobs (evidence names) of the full plan.
        self.only = only
        config = json.loads((state / "config.json").read_text())
        self.workspace = Path(config["workspace"])
        self.path = config["path"]
        # Host-side Git calls (selector, release-safety checks) use the same tools.
        os.environ["PATH"] = self.path
        self.protected_ports = [int(port) for port in config["protected_ports"]]
        self.mirror = state / "mirror.git"
        self.cache = state / "cache"
        self.tmp = state / "run-tmp"
        self.run_tmp = self.tmp
        self.stop = threading.Event()
        self.results: list[dict[str, Any]] = []
        self.reused: dict[str, str] = {}
        # Jobs that rerun only the tests a later change affects: name -> (evidence, tests).
        self.partial: dict[str, tuple[str, str]] = {}
        # Coverage artifacts an adopted or partly reused job brings from earlier evidence.
        self.carried: dict[str, list[str]] = {}
        self.store = state / "coverage"
        self.blobs: dict[str, str] = {}  # this merge tree's files (set by run())
        self.tree = ""  # this run's merge tree, set by run()
        self.setup_seconds = 0.0
        # The signed record rewritten after every job, so an interrupted run resumes.
        self.checkpoint: dict[str, Any] | None = None
        self.lock = threading.Lock()
        self._work_lock: Any = None

    # -- setup -----------------------------------------------------------
    def prepare_mirror(self) -> None:
        locks = self.state / "locks"
        locks.mkdir(mode=0o700, exist_ok=True)
        with locked(locks / "mirror.lock", wait=True):
            if not self.mirror.is_dir():
                subprocess.run(["git", "init", "--bare", "-q", str(self.mirror)], check=True)
            alternates = self.mirror / "objects/info/alternates"
            objects = str((self.source / "objects").resolve())
            current = alternates.read_text().split() if alternates.exists() else []
            if objects not in current:
                alternates.write_text("\n".join([*current, objects]) + "\n")

    def seed_cache(self) -> None:
        # APFS clones make a warm, separately writable copy at no disk cost.
        locks = self.state / "locks"
        locks.mkdir(mode=0o700, exist_ok=True)
        with locked(locks / "cache.lock", wait=True):
            self.cache.mkdir(mode=0o700, exist_ok=True)
            for name in ("uv-cache", "go-cache", "go-mod-cache"):
                target, origin = self.cache / name, self.workspace / ".local" / name
                if not target.exists() and origin.is_dir():
                    subprocess.run(["cp", "-cR", str(origin), str(target)], check=False)

    def checkout(self, tree: str) -> tuple[str, Path]:
        locks = self.state / "locks"
        locks.mkdir(mode=0o700, exist_ok=True)
        work = self.state / "checkouts" / f"{tree[:12]}-{os.getpid()}"
        self._work_lock = locked(locks / f"work-{work.name}.lock", wait=True)
        self.remove_worktree(work, keep_lock=True)
        with locked(locks / "mirror.lock", wait=True):
            commit = git(
                self.mirror,
                "commit-tree",
                tree,
                "-p",
                self.base,
                "-p",
                self.head,
                "-m",
                f"Local CI merge preview of {self.head} into {self.base}",
                env=FIXED_COMMIT,
            )
            work.parent.mkdir(mode=0o700, exist_ok=True)
            git(self.mirror, "worktree", "add", "--detach", str(work), commit)
            (work / ".tools").symlink_to(self.workspace / ".tools")
            # A linked worktree gets its own Compose project and ports (compose-project.sh).
            if not (work / ".git").read_text().startswith("gitdir:"):
                raise ValueError("Verification checkout must be a linked worktree")
            exclude = Path(git(self.mirror, "rev-parse", "--git-common-dir")) / "info/exclude"
            exclude.parent.mkdir(exist_ok=True)
            exclude.write_text("/.tools\n/.local\n/.env\n")
        return commit, work

    def remove_worktree(self, work: Path, *, keep_lock: bool = False) -> None:
        if (work / ".env").exists():
            self.shell(work, "./scripts/compose.sh down --volumes --remove-orphans", sandbox=False)
        locks = self.state / "locks"
        locks.mkdir(mode=0o700, exist_ok=True)
        with locked(locks / "mirror.lock", wait=True):
            if work.exists():
                subprocess.run(
                    ["git", f"--git-dir={self.mirror}", "worktree", "remove", "--force", str(work)],
                    capture_output=True,
                )
                shutil.rmtree(work, ignore_errors=True)
            subprocess.run(["git", f"--git-dir={self.mirror}", "worktree", "prune"], check=False)
        if not keep_lock and self._work_lock is not None:
            self._work_lock.close()
            self._work_lock = None
            (locks / f"work-{work.name}.lock").unlink(missing_ok=True)

    # -- execution ---------------------------------------------------------
    def environment(self, tmp: Path | None = None) -> dict[str, str]:
        env = {
            "PATH": self.path,
            "HOME": str(Path.home()),
            "LANG": "en_US.UTF-8",
            # Concurrent jobs each need their own TMPDIR: pytest keeps only the three
            # newest pytest-of-<user>/pytest-<n> trees, so a shared one lets a shard
            # delete the temporary files of a job that is still running.
            "TMPDIR": str(tmp or self.run_tmp),
            "CI": "true",
            "MATCHFORGE_CACHE_ROOT": str(self.cache),
            "UV_COMPILE_BYTECODE": "false",
        }
        if self.full:
            env["MATCHFORGE_HEAVY_LOW_PRIORITY"] = "1"
        return env

    def profile(self, work: Path, *, internet: bool = False) -> str:
        home = Path.home()
        ws = self.workspace
        unreadable = [
            home / "Library/Keychains",
            home / ".config/matchforge",
            home / ".ssh",
            home / ".gnupg",
            ws / ".local/pr-delivery",
            ws / ".local/release-agent",
            ws / ".env",
            self.state,
        ]
        unwritable = [
            ws,
            home / ".config",
            home / "Library/LaunchAgents",
            home / ".local/share/matchforge",
        ]
        writable = [work, self.cache, self.run_tmp, self.mirror / "worktrees"]
        readable = [*writable, self.mirror]
        ports = " ".join(f'(remote ip "localhost:{port}")' for port in self.protected_ports)

        def paths(items: Iterable[Path]) -> str:
            return " ".join(f'(subpath "{item.resolve()}")' for item in items)

        return (
            "(version 1)(allow default)"
            # Sandboxed processes cannot exec setuid tools; ps only reads process state.
            '(allow process-exec (literal "/bin/ps") (with no-sandbox))'
            + ("" if internet else "(deny network-outbound)")
            + '(allow network-outbound (remote ip "localhost:*") (remote unix-socket))'
            f"(deny network-outbound {ports})"
            '(deny mach-lookup (global-name "com.apple.SecurityServer")'
            ' (global-name "com.apple.securityd.xpc"))'
            f"(deny file-read-data {paths(unreadable)})"
            f"(allow file-read-data {paths(readable)})"
            f"(deny file-write* {paths(unwritable)})"
            f"(allow file-write* {paths(writable)})"
        )

    def shell(
        self,
        work: Path,
        command: str,
        *,
        sandbox: bool = True,
        internet: bool = False,
        log: Any = None,
        tmp: Path | None = None,
    ) -> None:
        script = f"set -eu; FOOTBALL_PROJECT_ROOT='{work}'; . ./scripts/toolchain.sh; {command}"
        argv = ["/bin/sh", "-c", script]
        if sandbox:
            argv = ["sandbox-exec", "-p", self.profile(work, internet=internet), *argv]
        process = subprocess.run(
            argv,
            cwd=work,
            env=self.environment(tmp),
            stdout=log or subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            timeout=JOB_TIMEOUT,
            check=False,
        )
        if process.returncode:
            raise JobFailed(f"exit {process.returncode}")

    def job(self, work: Path, name: str, commands: list[str], log: Path) -> None:
        if self.stop.is_set():
            self.record(name, "not_run", 0.0)
            return
        if name in self.reused:
            carried = {"coverage": self.carried[name]} if name in self.carried else None
            self.record(name, "reused", 0.0, self.reused[name], extra=carried)
            return
        started = time.monotonic()
        tmp = self.run_tmp / f"{log.stem}.{name}"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(mode=0o700, parents=True)
        try:
            with (log.parent / f"{log.stem}.{name}.log").open("w") as handle:
                for command in commands:
                    handle.write(f"$ {command}\n")
                    handle.flush()
                    self.shell(work, command, internet=name in INTERNET_JOBS, log=handle, tmp=tmp)
        except (JobFailed, subprocess.TimeoutExpired) as error:
            # Other jobs still run, so every applicable check has a verdict and a
            # pre-existing failure cannot hide a new regression elsewhere.
            text = (log.parent / f"{log.stem}.{name}.log").read_text(errors="replace")
            seconds = time.monotonic() - started
            setup = setup_failures(name, text)
            # Tests that ran still measured coverage; a setup failure measured nothing.
            extra = None if setup else self.collect_coverage(work, name)
            failures = setup + failure_signatures(text)
            self.record(name, "failure", seconds, str(error), failures, extra=extra)
            return
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        extra = self.collect_coverage(work, name)
        self.record(name, "success", time.monotonic() - started, extra=extra)

    def collect_coverage(self, work: Path, name: str) -> dict[str, Any] | None:
        """This job's coverage artifact plus any it carries from reused evidence.

        A job with no artifact gets no ``coverage`` entry: it can never satisfy the
        coverage verdict or be reused as coverage evidence."""
        if name not in MEASURED:
            return None
        try:
            created = utcnow()
            digest = ci_coverage.collect(work, name, self.blobs, created, self.store)
        except (ci_coverage.Incompatible, OSError, ValueError, sqlite3.Error) as error:
            LOG.warning("%s coverage not collected: %s", name, error)
            return None
        # Empty when the job selected no test; the verdict refuses an empty list for a
        # job whose plan selected tests.
        return {"coverage": [*self.carried.get(name, []), *([digest] if digest else [])]}

    def run_lane(self, work: Path, lane: list[tuple[str, list[str]]], log: Path) -> None:
        first, shards = split_shards(lane)
        for name, commands in first:
            self.job(work, name, commands, log)
        if len(shards) < 2:
            for name, commands in shards:
                self.job(work, name, commands, log)
            return
        # Shards use their own PID-suffixed databases, temporary directories and API
        # ports; the heavy-job gate bounds how many run at once. Start the shared
        # Compose stack once so they do not race to create it.
        stack = log.parent / f"{log.stem}.integration-stack.log"
        with stack.open("w") as handle, contextlib.suppress(JobFailed, subprocess.TimeoutExpired):
            self.shell(work, "./scripts/compose.sh up -d --wait", log=handle)
        # The core shard's Go storage suites size and delete every database on the
        # server, so they run while no sibling shard creates or drops its own.
        alone = [job for job in shards if job[0] in SERVER_WIDE_SHARDS]
        together = [job for job in shards if job[0] not in SERVER_WIDE_SHARDS]
        for name, commands in alone:
            self.job(work, name, commands, log)
        with ThreadPoolExecutor(max_workers=max(1, len(together))) as pool:
            list(pool.map(lambda job: self.job(work, job[0], job[1], log), together))

    def record(
        self,
        name: str,
        status: str,
        seconds: float,
        detail: str = "",
        failures: list[str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        result = {"name": name, "status": status, "seconds": round(seconds, 1), "detail": detail}
        if failures is not None:
            result["failures"] = failures
        result.update(extra or {})
        with self.lock:
            self.results.append(result)
            if self.checkpoint is not None:
                # Never a pass: merge gates accept only a finished success or failure.
                checkpoint = {**self.checkpoint, "status": "running", "jobs": list(self.results)}
                write_evidence(self.state, checkpoint)
        LOG.info("%s %s in %.1fs %s", name, status, seconds, detail)

    # -- plan ---------------------------------------------------------------
    def plan(self, work: Path, commit: str, base: str = "") -> dict[str, Any]:
        process = subprocess.run(
            [
                sys.executable,
                "-I",
                str(ROOT / "scripts/ci_selection.py"),
                base or self.base,
                "pr",
                "--explain",
            ],
            cwd=work,
            env={"PATH": self.path, "GITHUB_SHA": commit, "HOME": str(Path.home())},
            capture_output=True,
            text=True,
            timeout=300,
            check=True,
        )
        return dict(json.loads(process.stdout))

    def delta_plan(self, work: Path, commit: str, earlier: str) -> dict[str, Any]:
        """The trusted classifier's plan for the change from an earlier merge tree."""
        return self.plan(work, commit, earlier)

    def descends_from(self, head: str) -> bool:
        """Whether ``head`` is an earlier commit of this head's history: an earlier push of
        this pull request, or a child pull request merged into this integration branch."""
        if not head or head == self.head:
            return False
        result = subprocess.run(
            [GIT, f"--git-dir={self.mirror}", "merge-base", "--is-ancestor", head, self.head],
            capture_output=True,
            timeout=30,
            check=False,
        )
        return result.returncode == 0

    def reuse_candidates(
        self, flags: set[str] | None = None
    ) -> list[tuple[str, str, dict[str, Any]]]:
        """Authentic runs from this host, runner and configuration, finished or interrupted,
        most relevant first: this exact merge (an interrupted run resumes), the same head,
        an ancestor head (earlier pushes; a mother PR's merged children), the same base,
        then the newest."""
        ranked = []
        for path in (self.state / "evidence").glob("*.json"):
            base, _, tree = path.stem.partition("-")
            try:
                record = read_evidence(self.state, base, tree)
            except (OSError, ValueError, KeyError):
                continue  # tampered, foreign or unreadable evidence never counts
            if (
                not record
                or record.get("status") not in RESUMABLE
                or record.get("runner") != runner_digest()
                or record.get("host") != os.uname().nodename
                or record.get("config") != config_digest(self.state)
                or (flags is not None and not flags <= set(record.get("flags", ())))
                or not record.get("commit")
                or record.get("only")  # a targeted baseline is not a pull request's run
            ):
                continue
            rank = (
                (base, tree) == (self.base, self.tree),
                record.get("head") == self.head,
                self.descends_from(str(record.get("head", ""))),
                base == self.base,
                path.stat().st_mtime,
            )
            ranked.append((rank, base, tree, record))
        ranked.sort(key=lambda item: item[0], reverse=True)
        return [(base, tree, record) for _rank, base, tree, record in ranked]

    def reuse(self, work: Path, commit: str, plan: dict[str, Any]) -> None:
        """Adopt successful jobs of earlier runs whose inputs this merge tree leaves unchanged.

        The trusted classifier decides, as it does for every pull request, which jobs a
        change can affect; a job it does not select for the difference between the
        earlier merge tree and this one would produce the same result. Only authenticated
        evidence from this host, runner and configuration, with each job's required flags
        and Python tests, from a run that finished or was interrupted, counts. Every
        record is screened; the same head, then the same base, then the newest are
        compared first, so a pull request rebased onto a moved main keeps the results
        main did not touch.
        """
        tests = plan.get("python_tests", "all")
        focus = integration_focus(plan)
        needed = {result_name(job) for job in plan["plan"]} - UNREUSABLE
        shard_jobs = {f"integration-{SHARDS[job]}": job for job in FOCUSED_SHARDS}
        current_flags = {key for key in FLAGS if plan.get(key) == "true"}
        candidates = self.reuse_candidates()
        for base, tree, record in candidates[:REUSE_COMPARISONS]:
            if needed <= set(self.reused) | set(self.partial):
                break
            if (base, tree) == (self.base, self.tree):
                self.resume(key_for(base, tree), record, needed)
                continue
            entries = {job["name"]: job for job in record.get("jobs", ())}
            record_flags = set(record.get("flags", ()))
            done = (
                self.reusable(entries, current_flags, record_flags)
                - set(self.reused)
                - set(self.partial)
            )
            if "python" in done and not python_tests_cover(
                record.get("python_tests", "all"), tests
            ):
                done.discard("python")
            # A focused shard result stands only for the integration tests it ran.
            earlier = integration_focus(record)
            done -= {
                name
                for name, job in shard_jobs.items()
                if not python_tests_cover(earlier[job], focus[job])
            }
            if not done & needed:
                continue
            try:
                delta = self.delta_plan(work, commit, record["commit"])
            except (OSError, ValueError, subprocess.SubprocessError):
                continue
            for name in done & needed:
                self.adopt(name, key_for(base, tree), plan, delta)
                self.carry(name, entries[name])
        plan["python_tests_run"] = self.partial.get("python", ("", tests))[1]
        plan["integration_focus_run"] = {
            job: self.partial.get(name, ("", focus[job]))[1] for name, job in shard_jobs.items()
        }
        # A job that runs needs the build outputs its producer leaves in this checkout.
        running = {result_name(job) for job in plan["plan"]} - set(self.reused)
        for producer, consumers in PRODUCERS.items():
            if running & consumers:
                self.reused.pop(producer, None)

    def resume(self, key: str, record: dict[str, Any], needed: set[str]) -> None:
        """Adopt what an interrupted run of this exact merge already settled.

        The same base and merge tree give the same plan, so each job that finished
        successfully, or that the interrupted run itself reused, stands unchanged.
        """
        for job in record.get("jobs", ()):
            name = job["name"]
            if name not in needed or name in self.reused or name in self.partial:
                continue
            if job["status"] not in ("success", "reused") or not self.coverage_intact(job):
                continue
            if job["status"] == "success":
                self.reused[name] = key
            elif job.get("detail"):
                self.reused[name] = str(job["detail"])  # the evidence it came from
            self.carry(name, job)

    def carry(self, name: str, job: dict[str, Any]) -> None:
        """An adopted measured job brings the coverage artifacts of its earlier run."""
        if name in MEASURED and (name in self.reused or name in self.partial):
            self.carried[name] = list(job["coverage"])

    def adopt(self, name: str, key: str, plan: dict[str, Any], delta: dict[str, Any]) -> None:
        """Reuse an earlier job result whole, or rerun only what the later change affects.

        `delta` is the plan for the change from the earlier merge tree to this one. A
        job it omits would produce the same result. A Python or shard job it selects
        reruns just the earlier-verified tests the change can affect.
        """
        if name not in {result_name(job) for job in delta["plan"]}:
            self.reused[name] = key
        elif name == "python":
            tests = plan.get("python_tests", "all")
            self.partial[name] = (key, narrowed(tests, delta.get("python_tests", "all")))
        elif job := {f"integration-{SHARDS[j]}": j for j in FOCUSED_SHARDS}.get(name):
            rerun = narrowed(integration_focus(plan)[job], integration_focus(delta)[job])
            go_suites = job == "storage" and delta.get("go_database") == "true"
            if rerun == "none" and not go_suites:
                self.reused[name] = key  # no affected test and no Go suite to rerun
            else:
                self.partial[name] = (key, rerun)

    def reusable(
        self, entries: dict[str, dict[str, Any]], current: set[str], earlier: set[str]
    ) -> set[str]:
        """Successful jobs of an earlier record that ran this run's flagged commands;
        measured ones only with intact coverage."""
        return {
            name
            for name, job in entries.items()
            if job["status"] == "success"
            and name not in UNREUSABLE
            and (JOB_FLAGS.get(name, frozenset()) & current) <= earlier
            and self.coverage_intact(job)
        }

    def coverage_intact(self, job: dict[str, Any]) -> bool:
        """A measured job counts only with every coverage artifact it names, unaltered."""
        if job["name"] not in MEASURED:
            return True
        found = job.get("coverage")
        return isinstance(found, list) and ci_coverage.verified(self.store, found)

    def reproduction_plan(self, jobs: list[str]) -> list[str]:
        """The full plan's jobs a targeted baseline reruns, with the builds they need.
        Reproducing the coverage verdict reruns every measured job it combines."""
        wanted = {job for job in jobs if result_name(job) in self.only}
        if "coverage" in self.only:
            wanted |= {job for job in jobs if result_name(job) in MEASURED}
        unknown = self.only - {result_name(job) for job in jobs}
        if unknown:
            raise ValueError(f"Not in the full plan: {', '.join(sorted(unknown))}")
        for producer, consumers in PRODUCERS.items():
            if {result_name(job) for job in wanted} & consumers:
                wanted.add(producer)
        return sorted(wanted)

    def prepare_coverage(self, work: Path, commit: str, plan: dict[str, Any]) -> None:
        """Plan the coverage verdict wherever a measured job runs, and install the plugin."""
        if {result_name(job) for job in plan["plan"]} & MEASURED:
            plan["plan"] = [*plan["plan"], "coverage"]
        self.blobs = ci_coverage.blobs(lambda *args: git(self.mirror, *args), commit)
        ci_coverage.prepare(work)

    def coverage_baseline(self) -> dict[str, Any] | None:
        """The signed coverage verdict of this base, or of its newest main ancestor.

        A merged pull request leaves main with the tree it verified, so its verdict is
        main's coverage and the chain needs a full run only to start. Artifacts are
        content-addressed and checked file by file, so the verdict may come from an
        earlier runner; an incomplete or unverifiable one never serves."""
        history = git(self.mirror, "log", "--first-parent", "--format=%T", "-n", "1000", self.base)
        age = {tree: index for index, tree in reversed(list(enumerate(history.split())))}
        found = []
        for path in (self.state / "evidence").glob("*.json"):
            base, _, tree = path.stem.partition("-")
            if tree not in age:
                continue
            try:
                record = read_evidence(self.state, base, tree) or {}
            except (OSError, ValueError, KeyError):
                continue
            if record.get("status") not in FINISHED:
                continue
            for job in record.get("jobs", ()):
                if job["name"] == "coverage" and not any(
                    failure.startswith(COVERAGE_UNUSABLE) for failure in job.get("failures", ())
                ):
                    found.append(((age[tree], not job["full"]), job))
        return min(found, key=lambda item: item[0])[1] if found else None

    def measured_evidence(self, plan: dict[str, Any]) -> tuple[list[str], list[str]]:
        """Every measured job's artifacts, and a failure for each job without them."""
        results = {result["name"]: result for result in self.results}
        focus = integration_focus(plan) | plan.get("integration_focus_run", {})
        selected = {
            "python": plan.get("python_tests", "all"),
            **{f"integration-{SHARDS[job]}": focus.get(job, "all") for job in SHARDS},
        }
        digests: list[str] = []
        failures = []
        for name in sorted({result_name(job) for job in plan["plan"]} & MEASURED):
            found = results.get(name, {}).get("coverage")
            if found is None or (not found and selected[name] != "none"):
                failures.append(f"coverage incomplete: {name} has no coverage evidence")
            else:
                digests += found
        return digests, failures

    def coverage_verdict(self, work: Path, commit: str, plan: dict[str, Any], log: Path) -> None:
        """Combined unit and integration coverage (scripts/ci_coverage.py).

        A full run needs coverage from every measured job and the floor. A pull request
        adds its own and reused evidence to main's newest verdict and needs the floor, no
        regression against the full baseline behind that verdict, and the floor on its
        changed statements. Missing or incompatible evidence is a failure, never a pass.
        """
        if "coverage" not in plan["plan"] or self.stop.is_set():
            return
        started = time.monotonic()
        lines: list[str] = []
        extra: dict[str, Any] = {"full": self.full}
        digests, failures = self.measured_evidence(plan)
        try:
            pool = list(digests)
            baseline = None if self.full else self.coverage_baseline()
            if baseline is not None:
                pool = [*baseline["coverage"], *pool]
            elif not self.full:
                failures.append("coverage incomplete: no coverage baseline of main")
            artifacts = [ci_coverage.load(self.store, digest) for digest in dict.fromkeys(pool)]
            arcs, used, notes = ci_coverage.combine(
                artifacts, self.blobs, ci_coverage.host_version()
            )
            lines += [f"set aside: {note}" for note in notes]
            report = ci_coverage.report(work, arcs, self.blobs)
            total = ci_coverage.total(report)
            floor = ci_coverage.floor(git(self.mirror, "show", f"{self.base}:pyproject.toml"))
            # The full baseline's total travels with the chain, so small drops inside the
            # tolerance cannot add up from one merge to the next.
            reference = baseline["reference"] if baseline else round(total, 2)
            extra.update(total=round(total, 2), reference=reference, coverage=used)
            lines.append(f"combined total {total:.2f}% (floor {floor:g}%)")
            if total < floor:
                failures.append("coverage total below floor")
            if baseline is not None:
                lines.append(f"full baseline {reference:.2f}%")
                if total < reference - COVERAGE_TOLERANCE:
                    failures.append("coverage regression against the main baseline")
            if not self.full:
                changed = ci_coverage.changed_lines(
                    lambda *args: git(self.mirror, *args), self.base, commit
                )
                problem = ci_coverage.changed_shortfall(report, changed, floor)
                if problem:
                    lines.append(f"changed lines: {problem}")
                    failures.append("coverage of changed lines below floor")
        except (
            ci_coverage.Incompatible,
            OSError,
            ValueError,
            KeyError,
            sqlite3.Error,
            subprocess.SubprocessError,
        ) as error:
            failures.append("coverage unverifiable")
            lines.append(f"unverifiable: {error}")
        lines += failures
        (log.parent / f"{log.stem}.coverage.log").write_text("\n".join(lines) + "\n")
        status = "failure" if failures else "success"
        detail = "; ".join(lines)[:500]
        self.record(
            "coverage",
            status,
            time.monotonic() - started,
            detail,
            sorted(failures) if failures else None,
            extra=extra,
        )

    def trusted_checks(self, work: Path, commit: str) -> None:
        """Release-safety gates evaluated with host code, never the candidate's copy."""
        started = time.monotonic()
        if self.full:  # a baseline of main itself has no change to gate
            self.record("release-safety", "not_run", 0.0, "baseline: no change")
            return
        try:
            subprocess.run(
                ["git", "-C", str(work), "diff", "--check", self.base, commit],
                capture_output=True,
                check=True,
                timeout=60,
            )
            problems = release_risk.check_migrations(work, self.base, commit)["problems"]
            if problems:
                raise JobFailed(f"migration release safety: {problems}")

            def run(*args: str) -> str:
                return release_risk.git(work, *args).decode().strip()

            release_operations.check_pr(run, self.base, commit)
        except (JobFailed, ValueError, subprocess.SubprocessError) as error:
            self.stop.set()
            self.record("release-safety", "failure", time.monotonic() - started, str(error)[:500])
            return
        self.record("release-safety", "success", time.monotonic() - started)

    @staticmethod
    def unit_commands(plan: dict[str, Any], selected: set[str], numerical: bool) -> list[str]:
        """Unit test commands, each measured for combined coverage (scripts/ci_coverage.py).
        The coverage job, not the unit run alone, enforces the floor."""
        uv = "uv run --locked --no-sync"
        measured = ci_coverage.environment("python")
        gate = "uv run --no-project --quiet python -I scripts/host_resources.py gate"
        tests = plan.get("python_tests_run", plan.get("python_tests", "all"))
        # The policy job runs the policy suites; they test scripts/, outside the
        # coverage source, so the unit job need not run them a second time.
        policy = POLICY_TESTS.split() if "policy" in selected else []
        if tests not in ("all", "none"):
            tests = " ".join(test for test in tests.split() if test not in policy) or "none"
        ignore = "".join(f" --ignore={test}" for test in policy)
        if tests == "none":
            return []
        marker = "" if numerical else "-m 'not numerical' "
        if tests != "all" and len(tests.split()) < PARALLEL_FROM:
            return [f"{measured}{uv} pytest -q {marker}{tests}"]
        # A large selection or the full suite: workers, paced by the slot gate.
        label = "test-python" if tests != "all" else "test-coverage"
        target = tests if tests != "all" else f"--ignore=tests/integration{ignore}"
        return [
            f"{measured}PYTEST_XDIST_AUTO_NUM_WORKERS={PYTEST_WORKERS} {gate} --label {label}"
            f" -- {uv} pytest -q -n auto {marker}{target}"
        ]

    @staticmethod
    def jobs(plan: dict[str, Any]) -> tuple[list[tuple[str, list[str]]], ...]:
        """Mirror .github/workflows/ci.yml: two parallel lanes, then a serial tail."""
        selected = set(plan["plan"])
        flag = {key: plan[key] == "true" for key in ("numerical", "integration", "go_checks")}
        uv = "uv run --locked --no-sync"
        baseline = ["python3 scripts/check_docs.py"]
        if selected:
            baseline.append("make lint-shell")
        if selected and "python" not in selected:
            baseline.append(
                "uv run --no-project --offline --python 3.13.14 --quiet "
                "python -m scripts.check_architecture_boundaries"
            )
        unit_commands = Runner.unit_commands(plan, selected, flag["numerical"])
        gate = "uv run --no-project --quiet python -I scripts/host_resources.py gate"
        commands = {
            "baseline": baseline,
            "policy": [
                # Hosted CI also runs shellcheck through actionlint; say so when it is absent.
                "command -v shellcheck >/dev/null || echo 'NOTE: shellcheck unavailable'",
                "actionlint -pyflakes=",
                # Older trees predate some suites; run every listed suite that exists.
                f"PYTEST_XDIST_AUTO_NUM_WORKERS=4 {gate} --label test-policy -- "
                f"{uv} pytest -q -n auto "
                f"$(for f in {POLICY_TESTS}; do [ ! -e $f ] || echo $f; done)",
            ],
            "python": [
                "make format-check-python lint-python project-status-check",
                "make build-python",
                *unit_commands,
            ],
            "go": ["make build-go"]
            + (["make lint-migrations"] if flag["integration"] else [])
            + (["make format-check-go lint-go test-go"] if flag["go_checks"] else []),
            "rust": ["make format-check-rust lint-rust test-rust build-rust"],
            "frontend": ["cd web && pnpm lint && pnpm typecheck && pnpm test && pnpm build"],
            "browser": ["cd web && pnpm test:e2e"],
        }
        selected.add("baseline")

        def lane(names: tuple[str, ...]) -> list[tuple[str, list[str]]]:
            return [(name, commands[name]) for name in names if name in selected]

        recovery = [
            f"{ci_coverage.environment('integration-recovery')}"
            f"MATCHFORGE_RELEASE_REAL_TESTS=1 {uv} pytest -q {RECOVERY_TESTS}"
        ]
        # Focused verification: each shard runs only its affected tests (ci_selection);
        # the core shard adds the Go database suites when the plan needs them.
        focus = integration_focus(plan) | plan.get("integration_focus_run", {})

        def env(job: str) -> str:
            tests = focus.get(job, "all")
            if not FOCUS_LIST.fullmatch(tests):
                raise ValueError("Invalid focused integration test list")
            found = "" if tests == "all" else f"INTEGRATION_TESTS='{tests}' "
            if job == "storage" and plan.get("go_database") == "true":
                found += "GO_DATABASE_TESTS=1 "
            return found

        # Shards share one Compose stack: each uses its own disposable databases, and
        # the checkout's stack is removed once with the checkout.
        integration = {
            job: (
                f"integration-{shard}",
                (recovery if shard == "recovery" else [])
                + [
                    f"{ci_coverage.environment(f'integration-{shard}')}{env(job)}"
                    f"INTEGRATION_SHARD={shard} make integration-check"
                ],
            )
            for job, shard in SHARDS.items()
            if job in selected
        }
        # Database shards overlap the Python unit lane after the Go build they need;
        # the host's heavy-job slots still bound how much runs at once. Vitest and
        # Playwright use every core and have wall-clock timeouts, so they and the live
        # shard, which needs the frontend build, run alone after both lanes.
        return (
            lane(("baseline", "policy", "python")),
            lane(("go", "rust")) + [v for k, v in integration.items() if k != "live"],
            lane(("frontend", "browser"))
            + ([integration["live"]] if "live" in integration else []),
        )

    def dependencies(self, work: Path, plan: dict[str, Any], log: Path) -> None:
        """Install locked dependencies with network access, outside the sandbox."""
        selected = {job for job in plan["plan"] if result_name(job) not in self.reused}
        commands: list[str] = []
        if selected & {"python", "policy", *SHARDS}:
            commands.append("uv sync --locked")
        if selected & {"go", *SHARDS}:
            commands.append("(cd go/api && go mod download)")
        if selected & {"rust"}:
            commands.append("cargo fetch --locked")
        if selected & {"frontend", "browser", "live"}:
            commands.append("cd web && pnpm install --frozen-lockfile --prefer-offline")
        if selected & set(SHARDS):
            password = secrets.token_hex(24)
            # The role is named like production's: its default search_path
            # ("$user", public) resolves the football schema, which applied
            # migrations rely on (20261123070013 names sha256_hex unqualified).
            env = (
                "POSTGRES_DB=football_ci\nPOSTGRES_USER=football\n"
                f"POSTGRES_PASSWORD={password}\nPOSTGRES_PORT=55433\nREDIS_PORT=56379\n"
                f"DATABASE_URL=postgresql://football:{password}@127.0.0.1:55433/football_ci"
                "?sslmode=disable\nPOSTGRES_ADDR=127.0.0.1:55433\nREDIS_ADDR=127.0.0.1:56379\n"
            )
            path = work / ".env"
            path.write_text(env)
            path.chmod(0o600)
        if not commands:
            self.setup_seconds = 0.0
            self.record("dependencies", "not_run", 0.0, "no environments required")
            return
        started = time.monotonic()
        try:
            with (log.parent / f"{log.stem}.dependencies.log").open("w") as handle:
                for command in commands:
                    handle.write(f"$ {command}\n")
                    handle.flush()
                    self.shell(work, command, sandbox=False, log=handle)
        except (JobFailed, subprocess.TimeoutExpired) as error:
            raise RuntimeError(f"dependency preparation failed: {error}") from error
        self.setup_seconds = round(time.monotonic() - started, 1)
        self.record("dependencies", "success", self.setup_seconds)

    def _prepare_reuse(
        self,
        work: Path,
        commit: str,
        tree: str,
        plan: dict[str, Any],
        record: dict[str, Any],
    ) -> None:
        if self.stop.is_set() or self.only:
            return
        if self.full:
            # Complete regression never substitutes unrelated runs; an interrupted
            # run of this exact (base, tree) resumes its finished jobs.
            try:
                existing = read_evidence(self.state, self.base, tree)
            except (OSError, ValueError, KeyError):
                existing = None
            if (
                existing
                and existing.get("status") == "running"
                and not existing.get("only")
                and existing.get("runner") == runner_digest()
                and existing.get("host") == os.uname().nodename
                and existing.get("config") == config_digest(self.state)
            ):
                needed = {result_name(job) for job in plan["plan"]} - UNREUSABLE
                self.resume(key_for(self.base, tree), existing, needed)
            return
        self.reuse(work, commit, plan)
        if self.partial:
            record["partial"] = {
                name: {"reused": key, "rerun": rerun} for name, (key, rerun) in self.partial.items()
            }
            LOG.info("Partly reused (rerun only affected tests): %s", record["partial"])

    # -- entry point ---------------------------------------------------------
    def run(self) -> dict[str, Any]:
        started_at, started = utcnow(), time.monotonic()
        self.prepare_mirror()
        with locked(self.state / "locks" / "mirror.lock", wait=True):
            tree = self.tree = merge_tree(self.mirror, self.base, self.head)
        record: dict[str, Any] = {
            "version": EVIDENCE_VERSION,
            "policy": "ZERO_SPEND_CI_WINDOW",
            "base": self.base,
            "head": self.head,
            "tree": tree,
            "runner": runner_digest(),
            "config": config_digest(self.state),
            "host": os.uname().nodename,
            "started_at": started_at,
        }
        if self.only:
            record["only"] = sorted(self.only)
        logs = self.state / "runs"
        logs.mkdir(mode=0o700, exist_ok=True)
        log = logs / key_for(self.base, tree)
        self.tmp.mkdir(mode=0o700, exist_ok=True)
        self.run_tmp = self.tmp / f"{log.stem}-{os.getpid()}"
        self.run_tmp.mkdir(mode=0o700, exist_ok=True)
        self.seed_cache()
        commit, work = self.checkout(tree)
        skipped_envs: list[str] = []
        try:
            plan = self.plan(work, commit, NO_COMPARISON if self.full else "")
            self.prepare_coverage(work, commit, plan)
            if self.only:
                plan["plan"] = self.reproduction_plan(plan["plan"])
            record.update(
                commit=commit,
                plan=plan["plan"],
                reason=plan["reason"],
                flags=sorted(key for key in FLAGS if plan[key] == "true"),
                python_tests=plan.get("python_tests", "all"),
                integration_tests=plan.get("integration_tests", "all"),
                integration_focus=integration_focus(plan),
                wide_reasons=plan.get("wide_reasons", []),
                omitted=sorted(set(ALL_REPORT_JOBS) - set(plan["plan"])),
            )
            self.trusted_checks(work, commit)
            self._prepare_reuse(work, commit, tree, plan, record)
            selected_after = {job for job in plan["plan"] if result_name(job) not in self.reused}
            _, skipped_envs = required_environments(selected_after)
            # Selected tests, scope, reuse and skipped environments, before setup runs.
            text = describe(
                plan,
                reused=self.reused,
                partial=self.partial,
                skipped_envs=skipped_envs,
                full=self.full,
            )
            LOG.info("%s", text)
            (log.parent / f"{log.stem}.plan.txt").write_text(text + "\n")
            # Checkpoint only after reuse has read any interrupted run of this merge; a
            # reproduction must not replace the base's signed baseline.
            if not self.only:
                self.checkpoint = record
            if not self.stop.is_set():
                self.dependencies(work, plan, log)
                python, native, serial = self.jobs(plan)
                lanes = [lane for lane in (python, native) if lane]

                def lane_runner(lane: list[tuple[str, list[str]]]) -> None:
                    self.run_lane(work, lane, log)

                with ThreadPoolExecutor(max_workers=2) as pool:
                    list(pool.map(lane_runner, lanes))
                lane_runner(serial)
                self.coverage_verdict(work, commit, plan, log)
            failed = [r for r in self.results if r["status"] == "failure"]
            record["status"] = "failure" if failed else "success"
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            record.update(status="error", detail=str(error)[:500])
        finally:
            self.remove_worktree(work)
            shutil.rmtree(self.run_tmp, ignore_errors=True)
        total_seconds = round(time.monotonic() - started, 1)
        record.update(
            jobs=self.results,
            reused=sorted(self.reused),
            skipped_envs=skipped_envs,
            setup_seconds=self.setup_seconds,
            finished_at=utcnow(),
            seconds=total_seconds,
            log=str(log),
        )
        executed = [r["name"] for r in self.results if r["status"] in ("success", "failure")]
        LOG.info(
            "CI summary (%s in %.1fs; setup %.1fs): executed=%s reused=%s omitted=%s",
            record["status"],
            total_seconds,
            self.setup_seconds,
            executed,
            record["reused"],
            record.get("omitted", []),
        )
        return record


# Shards whose suites read or delete every database on the shared server.
SERVER_WIDE_SHARDS = frozenset({"integration-core"})


def split_shards(
    lane: list[tuple[str, list[str]]],
) -> tuple[list[tuple[str, list[str]]], list[tuple[str, list[str]]]]:
    """A lane's leading jobs, then its integration shards, longest first (measured
    medians: identity, core, recovery), so the slot queue starts the longest."""
    order = ["integration-identity", "integration-core", "integration-recovery"]
    shards = [job for job in lane if job[0].startswith("integration-")]
    shards.sort(key=lambda job: order.index(job[0]) if job[0] in order else len(order))
    return [job for job in lane if not job[0].startswith("integration-")], shards


def locked(path: Path, *, wait: bool) -> Any:
    handle = path.open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
    except BlockingIOError:
        handle.close()
        return None
    return handle


def merged_baseline(existing: dict[str, Any] | None, record: dict[str, Any]) -> dict[str, Any]:
    """Add a targeted reproduction's verdicts to the base's earlier baseline evidence."""
    if (
        not existing
        or existing.get("status") not in FINISHED
        or any(existing.get(key) != record.get(key) for key in ("runner", "config", "host"))
    ):
        return record  # verdicts from another runner or configuration are not combined
    rerun = {job["name"] for job in record.get("jobs", ())}
    jobs = [job for job in existing.get("jobs", ()) if job["name"] not in rerun]
    jobs += record.get("jobs", [])
    merged = {**existing, "jobs": jobs, "finished_at": record.get("finished_at")}
    merged["only"] = sorted({*existing.get("only", ()), *record.get("only", ())})
    if not existing.get("only"):  # a full baseline stays full
        merged.pop("only")
    merged.pop("mac", None)
    if record["status"] == "error":
        merged["status"], merged["detail"] = "error", record.get("detail", "")
    else:
        failed = any(job["status"] == "failure" for job in jobs)
        merged["status"] = "failure" if failed else "success"
    return merged


def verify(
    state: Path,
    source: Path,
    base: str,
    head: str,
    *,
    rerun: bool = False,
    full: bool = False,
    only: frozenset[str] = frozenset(),
) -> dict[str, Any] | None:
    """Verify one exact merge tree, or reproduce named jobs on a base's own tree.

    A targeted reproduction (`only`, with base == head) reruns just those jobs of the
    full plan under the same runner, sandbox and configuration as a full baseline and
    adds their verdicts to the base's signed baseline evidence. Concurrent requests for
    the same reproduction wait for the first instead of running it twice.
    """
    if only and (base != head or not full):
        raise ValueError("A targeted reproduction is a full baseline of BASE=HEAD")
    (state / "locks").mkdir(mode=0o700, exist_ok=True)
    key = hashlib.sha256(f"{base}{head}".encode()).hexdigest()[:16]
    claim = locked(state / "locks" / f"{key}.lock", wait=bool(only))
    if claim is None:
        return None  # Another runner owns this exact request.
    clean(state)
    with claim:
        runner = Runner(state, source, base, head, full=full)
        runner.prepare_mirror()
        with locked(state / "locks" / "mirror.lock", wait=True):
            tree = merge_tree(runner.mirror, base, head)
        existing = read_evidence(state, base, tree)
        if only:
            existing_finished = bool(existing and existing.get("status") in FINISHED)
            done = (
                {job["name"] for job in (existing or {}).get("jobs", ())}
                if existing_finished
                else set()
            )
            missing = frozenset(only - done) if not rerun else only
            if existing_finished and not missing:
                assert existing is not None
                return existing
            runner.only = missing or only
            record = merged_baseline(existing, runner.run())
            write_evidence(state, record)
            return record
        # A recorded failure stands until an operator reruns it, like hosted CI. A
        # targeted reproduction never stands in for a full baseline.
        if (
            existing
            and not (full and existing.get("only"))
            and (existing["status"] == "success" or (existing["status"] == "failure" and not rerun))
        ):
            return existing
        record = runner.run()
        write_evidence(state, record)
        return record


NIGHTLY = "nightly-regression.json"


def nightly(state: Path, source: Path, main: str) -> dict[str, Any] | None:
    """Comprehensive regression of one main commit: every job, every integration test.

    Pull requests run focused verification; this full baseline of main catches what
    the focused selection could miss. It is recorded as main's signed baseline
    evidence (reused while main is unchanged), and its outcome is summarized in
    ``nightly-regression.json``, which ``make agent-status`` and every agent session
    report until a later run of main passes.
    """
    record = verify(state, source, main, main, full=True)
    if record is None:
        return None  # Another runner is already verifying main.
    summary = {
        "main": main,
        "tree": record.get("tree"),
        "status": record["status"],
        "finished_at": record.get("finished_at"),
        "detail": record.get("detail", ""),
        "log": record.get("log"),
        "failed": [
            {"job": job["name"], "failures": job.get("failures", [])[:50]}
            for job in record.get("jobs", ())
            if job["status"] == "failure"
        ],
    }
    path = state / NIGHTLY
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(summary, indent=2) + "\n")
    temporary.replace(path)
    return summary


def active_worktrees(state: Path) -> set[str]:
    """Names of verification worktrees currently held by a live runner process."""
    active: set[str] = set()
    locks = state / "locks"
    if not locks.is_dir():
        return active
    for path in locks.glob("work-*.lock"):
        handle = locked(path, wait=False)
        if handle is None:
            active.add(path.stem.removeprefix("work-"))
        else:
            handle.close()
            path.unlink(missing_ok=True)
    return active


def _reap_aged(aged: list[tuple[Path, int]], now: float) -> list[str]:
    removed: list[str] = []
    for path, limit in aged:
        if path.lstat().st_mtime >= now - limit:
            continue
        if path.is_dir():
            # Runs remove their own Compose stack; this only reclaims crashed checkouts.
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
        removed.append(path.name)
    return removed


def clean(state: Path) -> list[str]:
    """Reclaim crashed checkouts after five hours and run logs after seven days."""
    locks = state / "locks"
    locks.mkdir(mode=0o700, exist_ok=True)
    guard = locked(locks / "clean.lock", wait=False)
    if guard is None:
        return []
    removed: list[str] = []
    now = time.time()
    with guard:
        active = active_worktrees(state)
        aged = [
            (path, 5 * 3600) for path in (state / "checkouts").glob("*") if path.name not in active
        ]
        aged += [(path, 7 * 86400) for path in (state / "runs").glob("*.log")]
        aged += [
            (path, 3600)
            for path in (state / "run-tmp").glob("*")
            if not any(path.name.endswith(f"-{name.rsplit('-', 1)[-1]}") for name in active)
        ]
        removed += _reap_aged(aged, now)
        if (state / "mirror.git").is_dir():
            with locked(locks / "mirror.lock", wait=True):
                subprocess.run(
                    ["git", f"--git-dir={state / 'mirror.git'}", "worktree", "prune"], check=False
                )
        removed += reap_stacks(state / "checkouts", active=active)
        # Clean legacy work/ and tmp/ only when no older runner holds runner.lock.
        legacy = locked(locks / "runner.lock", wait=False)
        if legacy is not None:
            try:
                legacy_aged = [(path, 5 * 3600) for path in (state / "work").glob("*")]
                legacy_aged += [(path, 3600) for path in (state / "tmp").glob("*")]
                removed += _reap_aged(legacy_aged, now)
                removed += reap_stacks(state / "work")
            finally:
                legacy.close()
        # Coverage artifacts stay while any evidence record names them.
        referenced: set[str] = set()
        for path in (state / "evidence").glob("*.json"):
            try:
                record = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            for job in record.get("jobs", ()):
                referenced.update(job.get("coverage") or ())
        removed += ci_coverage.stale(state / "coverage", referenced)
    return removed


def reap_stacks(work_root: Path, docker: str = "docker", active: Iterable[str] = ()) -> list[str]:
    """Remove Compose stacks of crashed or killed verification checkouts.

    Every run removes its own stack and holds a per-worktree lock while active, so any
    stack under ``work_root`` whose checkout directory is not in ``active`` belongs to a
    killed or crashed run.
    """
    active_names = set(active)
    try:
        listing = subprocess.run(
            [
                docker,
                "ps",
                "--all",
                "--format",
                '{{.Label "com.docker.compose.project"}}\t'
                '{{.Label "com.docker.compose.project.working_dir"}}',
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []  # Docker is optional for runs that need no database.
    root = str(work_root.resolve())
    projects = set()
    for line in listing.splitlines():
        project, _, directory = line.partition("\t")
        resolved = Path(directory).resolve()
        if (
            project.startswith("mf-wt-")
            and str(resolved).startswith(root + "/")
            and resolved.name not in active_names
        ):
            projects.add(project)
    for project in sorted(projects):
        subprocess.run(
            [docker, "compose", "--project-name", project, "down", "--volumes", "--remove-orphans"],
            capture_output=True,
            timeout=300,
            check=False,
        )
    return [f"stack:{project}" for project in sorted(projects)]


def main(argv: list[str] | None = None, stdout: Callable[[str], None] = print) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("verify")
    run.add_argument("--source", type=Path, required=True, help="Git directory with both commits")
    run.add_argument("base")
    run.add_argument("head")
    run.add_argument("--rerun", action="store_true", help="run again after a recorded failure")
    run.add_argument(
        "--full", action="store_true", help="run every job (a baseline of BASE=HEAD=main)"
    )
    run.add_argument(
        "--only",
        default="",
        help="with --full: reproduce only these comma-separated jobs (evidence names)",
    )
    scheduled = commands.add_parser("nightly", help="full regression of a main commit")
    scheduled.add_argument("--source", type=Path, required=True)
    scheduled.add_argument("main")
    commands.add_parser("clean")
    args = parser.parse_args(argv)
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    state = args.state.absolute()
    if args.command == "clean":
        stdout(json.dumps(clean(state)))
        return 0
    if args.command == "nightly":
        summary = nightly(state, args.source.absolute(), args.main)
        stdout(json.dumps(summary) if summary else "Another runner is verifying main.")
        return 0 if summary is None or summary["status"] == "success" else 1
    only = frozenset(name for name in args.only.split(",") if name)
    record = verify(
        state,
        args.source.absolute(),
        args.base,
        args.head,
        rerun=args.rerun,
        full=args.full or bool(only),
        only=only,
    )
    if record is None:
        stdout("Another runner is verifying this request.")
        return 0
    fields = ("status", "tree", "plan", "reused", "omitted", "setup_seconds", "seconds", "log")
    stdout(json.dumps({k: record.get(k) for k in fields}))
    return 0 if record["status"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
