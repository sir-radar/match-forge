"""Run the selected CI plan locally for one exact merge tree (Issue #393).

The runner is trusted host code. It builds the merge preview of a reviewed head
into an exact main commit, selects jobs with the trusted CI classifier, prepares
locked dependencies with network access, and then runs the candidate's checks
inside a macOS sandbox without internet, keychain, operating ports or secrets.
The signed evidence names the base, merge tree, plan, job results and runner.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts import release_operations, release_risk

EVIDENCE_VERSION = 1
LOG = logging.getLogger("matchforge-local-ci")
ROOT = Path(__file__).resolve().parents[1]
RUNNER_SOURCES = (
    "scripts/pr_local_ci.py",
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
# A release backup or restore rehearsal ran 1.5-2x slower beside CI jobs (Dec 2026
# release ledger). Jobs about to start wait for one to finish, for at most this long
# in total per run, so a steady stream of releases can never starve verification.
RELEASE_YIELD_SECONDS = 60 * 60
RELEASE_YIELD_POLL = 30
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
# Classifier runs (about 7 s each) spent finding the cheapest reusable result per job.
MAX_DELTAS = 8
BIG = 10**9
FAILURE_CAP = 500
# Plan jobs whose shard ci_selection can narrow to a focused integration test list.
FOCUSED_SHARDS = ("storage", "storage-identity", "storage-recovery", "live")
# Plan flags that add commands to a job: a reused result must have run them too.
FLAGS = ("numerical", "integration", "go_checks", "go_database")
FOCUS_LIST = re.compile(r"[A-Za-z0-9_./ -]+")
# Web sources Vitest can follow through its import graph (`vitest related`). Any
# other changed path that selects the frontend (configuration, lockfile, fixtures
# read from disk, deletions, non-web inputs) runs the whole Vitest suite.
VITEST_SOURCE = re.compile(
    r"web/(?:app|components|hooks|lib|test-utils)/[A-Za-z0-9_./()\[\]@-]+\.(?:tsx?|jsx?|css)"
)
PLAYWRIGHT_SPEC = re.compile(r"web/e2e/.+")
# Jobs whose build outputs later jobs in the same checkout use.
PRODUCERS = {
    "go": frozenset(f"integration-{shard}" for shard in SHARDS.values()),
    "frontend": frozenset({"browser", "integration-live"}),
}
# Cheap or merge-specific checks that always run.
UNREUSABLE = frozenset({"release-safety", "dependencies", "baseline"})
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
    return sorted(found)[:FAILURE_CAP]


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


def reusable_scope(earlier: str, current: str) -> bool:
    """An earlier focused run can stand in for part of this selection, with the
    tests it did not cover rerun; it cannot stand in for a whole-suite selection."""
    return earlier == "all" or current != "all"


# A pytest failure line ("FAILED path::test" or a collection "ERROR path").
TEST_FAILURE = re.compile(r"^((?:tests|python/football/tests)/[A-Za-z0-9_./-]+\.py)(?:::\S*)?$")
# Failures that are not one test's: setup, migrations, Go, Rust, browser specs.
WHOLE_JOB_FAILURES = ("setup ", "migration ", "go test ", "rust test ", "playwright ")


def failed_test_files(job: dict[str, Any]) -> set[str] | None:
    """The test files a failed job's pytest step reported, when nothing else failed.

    Only a failure of the job's last command counts (an earlier command's failure
    left later commands unrun), only pytest test failures name files, and a capped
    failure list may hide others. Anything else is not attributable: None.
    """
    failures = job.get("failures") or []
    commands = job.get("commands")
    if (
        not isinstance(commands, int)
        or job.get("failed_command") != commands - 1
        or not failures
        or len(failures) >= FAILURE_CAP
        or any(str(f).startswith(WHOLE_JOB_FAILURES) for f in failures)
    ):
        return None
    files = {m.group(1) for f in failures if (m := TEST_FAILURE.match(str(f)))}
    return files or None


def vitest_command(plan: dict[str, Any]) -> str:
    """Vitest for this plan: only tests that import a changed web source, or all.

    Narrows on a pull request when every changed path that selects the frontend is
    an added or modified web source; Playwright specs never run under Vitest.
    """
    paths = plan.get("paths")
    if plan.get("mode") != "pr" or not isinstance(paths, list):
        return "pnpm test"
    sources = []
    for entry in paths:
        path = str(entry.get("path", ""))
        if "frontend" not in entry.get("jobs", ()) or PLAYWRIGHT_SPEC.fullmatch(path):
            continue
        if entry.get("status") not in ("A", "M") or not VITEST_SOURCE.fullmatch(path):
            return "pnpm test"
        sources.append(path.removeprefix("web/"))
    if not sources:
        return "pnpm test"
    return "pnpm exec vitest related --run --passWithNoTests " + " ".join(
        f"'{source}'" for source in sorted(sources)
    )


def describe(plan: dict[str, Any]) -> str:
    """The plan as people read it, logged before any job starts."""

    def count(tests: str) -> str:
        return tests if tests in {"all", "none"} else f"{len(tests.split())} file(s)"

    lines = [
        f"CI plan ({plan.get('reason')}): {', '.join(plan['plan']) or 'baseline only'}",
        f"  Python unit tests: {count(plan.get('python_tests', 'all'))}",
    ]
    focus = integration_focus(plan)
    for job in FOCUSED_SHARDS:
        if job in plan["plan"]:
            extra = (
                " + Go database suites"
                if job == "storage" and plan.get("go_database") == "true"
                else ""
            )
            lines.append(f"  integration-{SHARDS[job]}: {count(focus[job])}{extra}")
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
    staging = path.with_suffix(".tmp")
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
        self.tmp = state / "tmp"
        self.stop = threading.Event()
        self.results: list[dict[str, Any]] = []
        self.reused: dict[str, str] = {}
        # Jobs that rerun only the tests a later change affects: name -> (evidence, tests).
        self.partial: dict[str, tuple[str, str]] = {}
        self.tree = ""  # this run's merge tree, set by run()
        # The signed record rewritten after every job, so an interrupted run resumes.
        self.checkpoint: dict[str, Any] | None = None
        self.lock = threading.Lock()
        self.yielded = 0.0  # seconds this run has waited for release backups

    # -- setup -----------------------------------------------------------
    def prepare_mirror(self) -> None:
        if not self.mirror.is_dir():
            subprocess.run(["git", "init", "--bare", "-q", str(self.mirror)], check=True)
        alternates = self.mirror / "objects/info/alternates"
        objects = str((self.source / "objects").resolve())
        current = alternates.read_text().split() if alternates.exists() else []
        if objects not in current:
            alternates.write_text("\n".join([*current, objects]) + "\n")

    def seed_cache(self) -> None:
        # APFS clones make a warm, separately writable copy at no disk cost.
        self.cache.mkdir(mode=0o700, exist_ok=True)
        for name in ("uv-cache", "go-cache", "go-mod-cache"):
            target, origin = self.cache / name, self.workspace / ".local" / name
            if not target.exists() and origin.is_dir():
                subprocess.run(["cp", "-cR", str(origin), str(target)], check=False)

    def checkout(self, tree: str) -> tuple[str, Path]:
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
        work = self.state / "work" / tree[:12]
        self.remove_worktree(work)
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

    def remove_worktree(self, work: Path) -> None:
        if (work / ".env").exists():
            self.shell(work, "./scripts/compose.sh down --volumes --remove-orphans", sandbox=False)
        if work.exists():
            subprocess.run(
                ["git", f"--git-dir={self.mirror}", "worktree", "remove", "--force", str(work)],
                capture_output=True,
            )
            shutil.rmtree(work, ignore_errors=True)
        subprocess.run(["git", f"--git-dir={self.mirror}", "worktree", "prune"], check=False)

    # -- execution ---------------------------------------------------------
    def environment(self) -> dict[str, str]:
        return {
            "PATH": self.path,
            "HOME": str(Path.home()),
            "LANG": "en_US.UTF-8",
            "TMPDIR": str(self.tmp),
            "CI": "true",
            "MATCHFORGE_CACHE_ROOT": str(self.cache),
            "UV_COMPILE_BYTECODE": "false",
        }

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
        writable = [work, self.cache, self.tmp, self.mirror / "worktrees"]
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
    ) -> None:
        script = f"set -eu; FOOTBALL_PROJECT_ROOT='{work}'; . ./scripts/toolchain.sh; {command}"
        argv = ["/bin/sh", "-c", script]
        if sandbox:
            argv = ["sandbox-exec", "-p", self.profile(work, internet=internet), *argv]
        process = subprocess.run(
            argv,
            cwd=work,
            env=self.environment(),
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
            self.record(name, "reused", 0.0, self.reused[name])
            return
        waited = self.yield_to_release()
        started, at = time.monotonic(), 0
        try:
            with (log.parent / f"{log.stem}.{name}.log").open("w") as handle:
                for index, command in enumerate(commands):
                    at = index
                    handle.write(f"$ {command}\n")
                    handle.flush()
                    self.shell(work, command, internet=name in INTERNET_JOBS, log=handle)
        except (JobFailed, subprocess.TimeoutExpired) as error:
            # Other jobs still run, so every applicable check has a verdict and a
            # pre-existing failure cannot hide a new regression elsewhere.
            text = (log.parent / f"{log.stem}.{name}.log").read_text(errors="replace")
            seconds = time.monotonic() - started
            failures = setup_failures(name, text) + failure_signatures(text)
            # Which command failed: the commands after it never ran.
            self.record(
                name,
                "failure",
                seconds,
                str(error),
                failures,
                commands=len(commands),
                failed_command=at,
                **waited,
            )
            return
        self.record(name, "success", time.monotonic() - started, **waited)

    def release_backing_up(self) -> bool:
        """Whether the operating release agent is capturing or rehearsing a release point."""
        try:
            state = json.loads((self.workspace / ".local/release-agent/state.json").read_text())
        except (OSError, ValueError):
            return False
        return any(
            (r.get("backup_progress") or {}).get("phase")
            for r in state.get("releases", [])[-5:]
            if isinstance(r, dict)
        )

    def yield_to_release(self) -> dict[str, Any]:
        """Let a running release backup finish before starting another heavy job.

        Bounded per run: after RELEASE_YIELD_SECONDS of waiting in total, jobs start
        regardless, so neither releases nor a stale state file can starve CI.
        """
        started = time.monotonic()
        while (
            not self.stop.is_set()
            and self.yielded + time.monotonic() - started < RELEASE_YIELD_SECONDS
            and self.release_backing_up()
        ):
            time.sleep(RELEASE_YIELD_POLL)
        waited = round(time.monotonic() - started, 1)
        with self.lock:
            self.yielded += waited
        if waited >= RELEASE_YIELD_POLL:
            LOG.info("Waited %.0fs for a release backup before starting a job.", waited)
            return {"release_wait_seconds": waited}
        return {}

    def record(
        self,
        name: str,
        status: str,
        seconds: float,
        detail: str = "",
        failures: list[str] | None = None,
        **extra: Any,
    ) -> None:
        result = {"name": name, "status": status, "seconds": round(seconds, 1), "detail": detail}
        if failures is not None:
            result["failures"] = failures
        result.update(extra)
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

    def reuse_candidates(self, flags: set[str]) -> list[tuple[str, str, dict[str, Any]]]:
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
                or not flags <= set(record.get("flags", ()))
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
        evidence from this host, runner and configuration, with at least this run's
        flags and Python tests, from a run that finished, counts. Every record is
        screened; the same head, then the same base, then the newest are compared first,
        so a pull request rebased onto a moved main keeps the results main did not touch.
        """
        tests = plan.get("python_tests", "all")
        focus = integration_focus(plan)
        needed = {result_name(job) for job in plan["plan"]} - UNREUSABLE
        shard_jobs = {f"integration-{SHARDS[job]}": job for job in FOCUSED_SHARDS}
        current = {"python": tests} | {name: focus[job] for name, job in shard_jobs.items()}
        # name -> (cost, evidence key, tests to rerun or None for a whole reuse). Each
        # job keeps the cheapest candidate, not the first one that had a result.
        best: dict[str, tuple[int, str, str | None]] = {}
        candidates = self.reuse_candidates({key for key in FLAGS if plan.get(key) == "true"})
        deltas = 0
        for base, tree, record in candidates[:REUSE_COMPARISONS]:
            settled = set(self.reused) | {n for n, (cost, _k, _r) in best.items() if cost == 0}
            if needed <= settled or deltas >= MAX_DELTAS:
                break
            if (base, tree) == (self.base, self.tree):
                self.resume(key_for(base, tree), record, needed)
                continue
            earlier_tests = {"python": record.get("python_tests", "all")} | {
                name: integration_focus(record)[job] for name, job in shard_jobs.items()
            }
            usable = self.usable_jobs(record, needed - settled, current, earlier_tests)
            if not usable:
                continue
            deltas += 1
            try:
                delta = self.delta_plan(work, commit, record["commit"])
            except (OSError, ValueError, subprocess.SubprocessError):
                continue
            key = key_for(base, tree)
            for name, failed in usable.items():
                proposal = self.proposal(name, plan, delta, earlier_tests.get(name), failed)
                if proposal is not None and proposal[0] < best.get(name, (BIG, "", None))[0]:
                    best[name] = (proposal[0], key, proposal[1])
        self.adopt(best, plan)

    def adopt(self, best: dict[str, tuple[int, str, str | None]], plan: dict[str, Any]) -> None:
        """Take each job's cheapest proposal and record what this run still executes."""
        for name, (_cost, key, rerun) in best.items():
            if name in self.reused:
                continue
            if rerun is None:
                self.reused[name] = key
            else:
                self.partial[name] = (key, rerun)
        focus = integration_focus(plan)
        plan["python_tests_run"] = self.partial.get(
            "python", ("", plan.get("python_tests", "all"))
        )[1]
        plan["integration_focus_run"] = {
            job: self.partial.get(f"integration-{SHARDS[job]}", ("", focus[job]))[1]
            for job in FOCUSED_SHARDS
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
            if job["status"] == "success":
                self.reused[name] = key
            elif job["status"] == "reused" and job.get("detail"):
                self.reused[name] = str(job["detail"])  # the evidence it came from

    @staticmethod
    def usable_jobs(
        record: dict[str, Any],
        open_jobs: set[str],
        current: dict[str, str],
        earlier_tests: dict[str, str],
    ) -> dict[str, set[str]]:
        """An earlier run's jobs that can stand in for part of this run: job -> the test
        files that failed in it (empty for a success). A failed Python or shard job
        counts when its failures are attributable to named test files."""
        usable: dict[str, set[str]] = {}
        for job in record.get("jobs", ()):
            name = job["name"]
            if name not in open_jobs or name in UNREUSABLE:
                continue
            failed: set[str] | None = None
            if job["status"] == "success":
                failed = set()
            elif job["status"] == "failure" and name in current:
                failed = failed_test_files(job)
            if failed is None:
                continue
            if name in current and not reusable_scope(earlier_tests[name], current[name]):
                continue
            usable[name] = failed
        return usable

    def proposal(
        self,
        name: str,
        plan: dict[str, Any],
        delta: dict[str, Any],
        earlier: str | None,
        failed: set[str],
    ) -> tuple[int, str | None] | None:
        """What reusing an earlier result costs: (files to rerun, tests or None if whole).

        `delta` is the plan for the change from the earlier merge tree to this one. A
        job it omits, with nothing new to run and nothing failed, keeps its result
        whole. A Python or shard job reruns only the earlier-verified tests the change
        can affect, the tests the earlier run did not cover, and the test files that
        failed in it; every other test's earlier pass stands.
        """
        changed = name in {result_name(job) for job in delta["plan"]}
        if name == "python":
            tests, affected = plan.get("python_tests", "all"), delta.get("python_tests", "all")
        elif job := {f"integration-{SHARDS[j]}": j for j in FOCUSED_SHARDS}.get(name):
            tests, affected = integration_focus(plan)[job], integration_focus(delta)[job]
            rerun = narrowed(tests, affected) if changed else "none"
            # A shard reruns for its affected tests, or for the Go database suites.
            changed = job == "storage" and delta.get("go_database") == "true"
            return self.cost(tests, rerun, earlier, failed, changed)
        else:
            return (0, None) if not changed else None
        return self.cost(
            tests, narrowed(tests, affected) if changed else "none", earlier, failed, changed
        )

    @staticmethod
    def cost(
        tests: str, rerun: str, earlier: str | None, failed: set[str], changed: bool
    ) -> tuple[int, str | None] | None:
        """Files to rerun: affected, not covered earlier, or failed earlier."""
        if tests == "none" and not changed:
            return (0, None)
        if rerun == "all":
            return None  # nothing narrower than the whole selection
        extra = set(failed)
        if earlier not in (None, "all") and tests != "all":
            extra |= set(tests.split()) - set(str(earlier).split())
        if tests != "all":
            extra &= set(tests.split())  # a failed test this run does not select is moot
        files = sorted(set(rerun.split()) - {"none"} | extra)
        if not files and not changed:
            return (0, None)
        return (max(1, len(files)), " ".join(files) or "none")

    def reproduction_plan(self, jobs: list[str]) -> list[str]:
        """The full plan's jobs a targeted baseline reruns, with the builds they need."""
        wanted = {job for job in jobs if result_name(job) in self.only}
        unknown = self.only - {result_name(job) for job in jobs}
        if unknown:
            raise ValueError(f"Not in the full plan: {', '.join(sorted(unknown))}")
        for producer, consumers in PRODUCERS.items():
            if {result_name(job) for job in wanted} & consumers:
                wanted.add(producer)
        return sorted(wanted)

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
    def jobs(plan: dict[str, Any]) -> tuple[list[tuple[str, list[str]]], ...]:
        """Mirror .github/workflows/ci.yml: two parallel lanes, then a serial tail."""
        selected = set(plan["plan"])
        flag = {key: plan[key] == "true" for key in ("numerical", "integration", "go_checks")}
        uv = "uv run --locked --no-sync"
        baseline = ["python3 scripts/check_docs.py"]
        if selected:
            baseline.append("make lint-shell")
        if selected and "python" not in selected:
            baseline.append(f"{uv} python -m scripts.check_architecture_boundaries")
        unit = "make test-coverage"
        tests = plan.get("python_tests_run", plan.get("python_tests", "all"))
        if tests == "none":
            unit_commands: list[str] = []
        elif tests != "all":
            marker = "" if flag["numerical"] else "-m 'not numerical' "
            unit_commands = [f"{uv} pytest -q {marker}{tests}"]
        elif flag["numerical"]:
            unit_commands = [unit]
        else:
            unit_commands = [f"PYTEST_ADDOPTS=\"-m 'not numerical'\" {unit}"]
        commands = {
            "baseline": baseline,
            "policy": [
                # Hosted CI also runs shellcheck through actionlint; say so when it is absent.
                "command -v shellcheck >/dev/null || echo 'NOTE: shellcheck unavailable'",
                "actionlint -pyflakes=",
                # Older trees predate some suites; run every listed suite that exists.
                f"{uv} pytest -q $(for f in {POLICY_TESTS}; do [ ! -e $f ] || echo $f; done)",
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
            "frontend": [
                f"cd web && pnpm lint && pnpm typecheck && {vitest_command(plan)} && pnpm build"
            ],
            "browser": ["cd web && pnpm test:e2e"],
        }
        selected.add("baseline")

        def lane(names: tuple[str, ...]) -> list[tuple[str, list[str]]]:
            return [(name, commands[name]) for name in names if name in selected]

        recovery = [f"MATCHFORGE_RELEASE_REAL_TESTS=1 {uv} pytest -q {RECOVERY_TESTS}"]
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
                + [f"{env(job)}INTEGRATION_SHARD={shard} make integration-check"],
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
        commands = ["uv sync --locked"]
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
        started = time.monotonic()
        try:
            with (log.parent / f"{log.stem}.dependencies.log").open("w") as handle:
                for command in commands:
                    handle.write(f"$ {command}\n")
                    handle.flush()
                    self.shell(work, command, sandbox=False, log=handle)
        except (JobFailed, subprocess.TimeoutExpired) as error:
            raise RuntimeError(f"dependency preparation failed: {error}") from error
        self.record("dependencies", "success", time.monotonic() - started)

    # -- entry point ---------------------------------------------------------
    def run(self) -> dict[str, Any]:
        started_at, started = utcnow(), time.monotonic()
        self.prepare_mirror()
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
        self.seed_cache()
        commit, work = self.checkout(tree)
        try:
            plan = self.plan(work, commit, NO_COMPARISON if self.full else "")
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
            )
            # Selected tests, scope and every full-scope reason, before anything runs.
            text = describe(plan)
            LOG.info("%s", text)
            (log.parent / f"{log.stem}.plan.txt").write_text(text + "\n")
            self.trusted_checks(work, commit)
            if not self.stop.is_set() and not self.only:  # a reproduction really reruns
                self.reuse(work, commit, plan)
                if self.partial:
                    record["partial"] = {
                        name: {"reused": key, "rerun": rerun}
                        for name, (key, rerun) in self.partial.items()
                    }
                    LOG.info("Partly reused (rerun only affected tests): %s", record["partial"])
            # Checkpoint only after reuse has read any interrupted run of this merge; a
            # reproduction must not replace the base's signed baseline.
            if not self.only:
                self.checkpoint = record
            if not self.stop.is_set():
                self.dependencies(work, plan, log)
                python, native, serial = self.jobs(plan)
                lanes = [lane for lane in (python, native) if lane]

                def lane_runner(lane: list[tuple[str, list[str]]]) -> None:
                    for name, commands in lane:
                        self.job(work, name, commands, log)

                with ThreadPoolExecutor(max_workers=2) as pool:
                    list(pool.map(lane_runner, lanes))
                lane_runner(serial)
            failed = [r for r in self.results if r["status"] == "failure"]
            record["status"] = "failure" if failed else "success"
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            record.update(status="error", detail=str(error)[:500])
        finally:
            self.remove_worktree(work)
        record.update(
            jobs=self.results,
            finished_at=utcnow(),
            seconds=round(time.monotonic() - started, 1),
            log=str(log),
        )
        return record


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
    with claim, locked(state / "locks" / "runner.lock", wait=True):
        runner = Runner(state, source, base, head, full=full)
        runner.prepare_mirror()
        tree = merge_tree(runner.mirror, base, head)
        existing = read_evidence(state, base, tree)
        if only:
            done = {job["name"] for job in (existing or {}).get("jobs", ())}
            missing = frozenset(only - done) if not rerun else only
            if existing and existing.get("status") in FINISHED and not missing:
                return existing
            runner.only = missing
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


def clean(state: Path) -> list[str]:
    """Reclaim crashed checkouts after five hours and run logs after seven days."""
    removed = []
    now = time.time()
    with locked(state / "locks" / "runner.lock", wait=True):
        aged = [(path, 5 * 3600) for path in (state / "work").glob("*")]
        aged += [(path, 7 * 86400) for path in (state / "runs").glob("*.log")]
        for path, limit in aged:
            if path.lstat().st_mtime >= now - limit:
                continue
            if path.is_dir():
                # Runs remove their own Compose stack; this only reclaims crashed checkouts.
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
            removed.append(path.name)
        subprocess.run(
            ["git", f"--git-dir={state / 'mirror.git'}", "worktree", "prune"], check=False
        )
        shutil.rmtree(state / "tmp", ignore_errors=True)
    return removed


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
    stdout(json.dumps({k: record.get(k) for k in ("status", "tree", "plan", "seconds", "log")}))
    return 0 if record["status"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
