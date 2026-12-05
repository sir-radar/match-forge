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
# Earlier authenticated runs searched for reusable job results.
REUSE_CANDIDATES = 10
# Plan flags that add commands to a job: a reused result must have run them too.
FLAGS = ("numerical", "integration", "go_checks")
# Jobs whose build outputs later jobs in the same checkout use.
PRODUCERS = {
    "go": frozenset(f"integration-{shard}" for shard in SHARDS.values()),
    "frontend": frozenset({"browser", "integration-live"}),
}
# Cheap or merge-specific checks that always run.
UNREUSABLE = frozenset({"release-safety", "dependencies", "baseline"})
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
    return sorted(found)[:500]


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
    def __init__(self, state: Path, source: Path, base: str, head: str, full: bool = False) -> None:
        self.state, self.source, self.base, self.head = state, source, base, head
        self.full = full  # a baseline: every job, as when no comparison is available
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
        self.lock = threading.Lock()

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
        started = time.monotonic()
        try:
            with (log.parent / f"{log.stem}.{name}.log").open("w") as handle:
                for command in commands:
                    handle.write(f"$ {command}\n")
                    handle.flush()
                    self.shell(work, command, internet=name in INTERNET_JOBS, log=handle)
        except (JobFailed, subprocess.TimeoutExpired) as error:
            # Other jobs still run, so every applicable check has a verdict and a
            # pre-existing failure cannot hide a new regression elsewhere.
            text = (log.parent / f"{log.stem}.{name}.log").read_text(errors="replace")
            seconds = time.monotonic() - started
            self.record(name, "failure", seconds, str(error), failure_signatures(text))
            return
        self.record(name, "success", time.monotonic() - started)

    def record(
        self,
        name: str,
        status: str,
        seconds: float,
        detail: str = "",
        failures: list[str] | None = None,
    ) -> None:
        result = {"name": name, "status": status, "seconds": round(seconds, 1), "detail": detail}
        if failures is not None:
            result["failures"] = failures
        with self.lock:
            self.results.append(result)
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

    def delta_jobs(self, work: Path, commit: str, earlier: str) -> set[str]:
        """Jobs the trusted classifier selects for the change from an earlier merge tree."""
        plan = self.plan(work, commit, earlier)
        return {result_name(job) for job in plan["plan"]}

    def reuse(self, work: Path, commit: str, plan: dict[str, Any]) -> None:
        """Adopt successful jobs of recent runs whose inputs this merge tree leaves unchanged.

        The trusted classifier decides, as it does for every pull request, which jobs a
        change can affect; a job it does not select for the difference between the
        earlier merge tree and this one would produce the same result. Only authenticated
        evidence from this host and runner, with at least this run's flags, counts.
        """
        flags = {key for key in FLAGS if plan[key] == "true"}
        paths = sorted(
            (self.state / "evidence").glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True
        )
        for path in paths[:REUSE_CANDIDATES]:
            base, _, tree = path.stem.partition("-")
            try:
                record = read_evidence(self.state, base, tree)
            except (OSError, ValueError, KeyError):
                continue
            if (
                not record
                or record.get("runner") != runner_digest()
                or record.get("host") != os.uname().nodename
                or not flags <= set(record.get("flags", ()))
                or not record.get("commit")
            ):
                continue
            done = {
                job["name"]
                for job in record.get("jobs", ())
                if job["status"] == "success" and job["name"] not in UNREUSABLE
            } - set(self.reused)
            if not done:
                continue
            try:
                changed = self.delta_jobs(work, commit, record["commit"])
            except (OSError, ValueError, subprocess.SubprocessError):
                continue
            for name in done - changed:
                self.reused[name] = key_for(base, tree)
        # A job that runs needs the build outputs its producer leaves in this checkout.
        running = {result_name(job) for job in plan["plan"]} - set(self.reused)
        for producer, consumers in PRODUCERS.items():
            if running & consumers:
                self.reused.pop(producer, None)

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
                unit if flag["numerical"] else f"PYTEST_ADDOPTS=\"-m 'not numerical'\" {unit}",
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

        recovery = [f"MATCHFORGE_RELEASE_REAL_TESTS=1 {uv} pytest -q {RECOVERY_TESTS}"]
        # Shards share one Compose stack: each uses its own disposable databases, and
        # the checkout's stack is removed once with the checkout.
        integration = {
            job: (
                f"integration-{shard}",
                (recovery if shard == "recovery" else [])
                + [f"INTEGRATION_SHARD={shard} make integration-check"],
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
            env = (
                "POSTGRES_DB=football_ci\nPOSTGRES_USER=football_ci\n"
                f"POSTGRES_PASSWORD={password}\nPOSTGRES_PORT=55433\nREDIS_PORT=56379\n"
                f"DATABASE_URL=postgresql://football_ci:{password}@127.0.0.1:55433/football_ci"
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
        tree = merge_tree(self.mirror, self.base, self.head)
        record: dict[str, Any] = {
            "version": EVIDENCE_VERSION,
            "policy": "ZERO_SPEND_CI_WINDOW",
            "base": self.base,
            "head": self.head,
            "tree": tree,
            "runner": runner_digest(),
            "host": os.uname().nodename,
            "started_at": started_at,
        }
        logs = self.state / "runs"
        logs.mkdir(mode=0o700, exist_ok=True)
        log = logs / key_for(self.base, tree)
        self.tmp.mkdir(mode=0o700, exist_ok=True)
        self.seed_cache()
        commit, work = self.checkout(tree)
        try:
            plan = self.plan(work, commit, NO_COMPARISON if self.full else "")
            record.update(
                commit=commit,
                plan=plan["plan"],
                reason=plan["reason"],
                flags=sorted(key for key in FLAGS if plan[key] == "true"),
            )
            self.trusted_checks(work, commit)
            if not self.stop.is_set():
                self.reuse(work, commit, plan)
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


def verify(
    state: Path, source: Path, base: str, head: str, *, rerun: bool = False, full: bool = False
) -> dict[str, Any] | None:
    (state / "locks").mkdir(mode=0o700, exist_ok=True)
    key = hashlib.sha256(f"{base}{head}".encode()).hexdigest()[:16]
    claim = locked(state / "locks" / f"{key}.lock", wait=False)
    if claim is None:
        return None  # Another runner owns this exact request.
    clean(state)
    with claim, locked(state / "locks" / "runner.lock", wait=True):
        runner = Runner(state, source, base, head, full=full)
        runner.prepare_mirror()
        tree = merge_tree(runner.mirror, base, head)
        existing = read_evidence(state, base, tree)
        # A recorded failure stands until an operator reruns it, like hosted CI.
        if existing and (
            existing["status"] == "success" or (existing["status"] == "failure" and not rerun)
        ):
            return existing
        record = runner.run()
        write_evidence(state, record)
        return record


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
    commands.add_parser("clean")
    args = parser.parse_args(argv)
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    state = args.state.absolute()
    if args.command == "clean":
        stdout(json.dumps(clean(state)))
        return 0
    record = verify(
        state, args.source.absolute(), args.base, args.head, rerun=args.rerun, full=args.full
    )
    if record is None:
        stdout("Another runner is verifying this request.")
        return 0
    stdout(json.dumps({k: record.get(k) for k in ("status", "tree", "plan", "seconds", "log")}))
    return 0 if record["status"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
