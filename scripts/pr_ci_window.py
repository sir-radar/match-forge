"""ZERO_SPEND_CI_WINDOW: when signed local CI evidence may replace hosted CI.

A window is an owner-only `active` record in the state directory: start, an
absolute UTC expiry at most 14 days later, a reason and an approval. The
approval is either the Issue #393 grant (expiry 2026-12-01T00:00Z) or the
owner's SSH signature over the expiry and reason, verified with the delivery
controller's owner key. The window is valid only while the host clock and a
fresh GitHub time sample are both inside it. Code enforces the expiry even when
restoration has not run.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from scripts import pr_local_ci
from scripts.pr_assessment import REPOSITORY, Blocked
from scripts.pr_policy import GitTree, OwnerDecisions, decision

ZERO_SPEND_CI_WINDOW = "ZERO_SPEND_CI_WINDOW"
MAX_WINDOW = timedelta(days=14)
SAFETY_MARGIN = timedelta(seconds=30)
ERROR_RETRY = timedelta(minutes=10)
# Issue #393: the owner authorized hosted CI off until 1 December 2026 00:00 UTC.
ISSUE_393 = "ISSUE_393"
ISSUE_393_START = datetime(2026, 11, 21, tzinfo=UTC)
ISSUE_393_UNTIL = datetime(2026, 12, 1, tzinfo=UTC)


def utcnow() -> datetime:
    return datetime.now(UTC)


def github_time() -> datetime:
    # A fresh TLS response provides an independent clock after restarts or
    # clock rollback. The public rate-limit endpoint does not consume primary
    # REST quota, so this probe needs no credential even when that quota is gone.
    request = Request(
        f"https://api.github.com/rate_limit?matchforge_time={time.time_ns()}",
        headers={"Cache-Control": "no-cache"},
    )
    with urlopen(request, timeout=8) as response:
        if response.geturl() != request.full_url or not response.headers.get("Date"):
            raise ValueError("GitHub did not return a fresh time sample")
        return parsedate_to_datetime(response.headers["Date"])


def private_directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("CI window state must be an owner-only directory")


@dataclass(frozen=True)
class Window:
    start: datetime
    until: datetime
    reason: str
    approval: str  # ISSUE_393 or an armored SSH signature over message()

    def message(self) -> str:
        """What the owner signs: the expiry and reason, not the activation time."""
        return decision(
            "github-ci-off", ZERO_SPEND_CI_WINDOW, f"{self.until.isoformat()}\n{self.reason}"
        )

    def record(self) -> dict[str, Any]:
        return {
            "policy": ZERO_SPEND_CI_WINDOW,
            "repository": REPOSITORY,
            **asdict(self),
            "start": self.start.isoformat(),
            "until": self.until.isoformat(),
        }

    def validate(self, owner_key: Path | None) -> None:
        if self.start.tzinfo is None or self.until.tzinfo is None:
            raise ValueError("Window times must be UTC")
        if not timedelta(0) < self.until - self.start <= MAX_WINDOW:
            raise ValueError("A window must end after it starts and last at most 14 days")
        if not self.reason.strip() or "\n" in self.reason:
            raise ValueError("A window needs a one-line reason")
        if self.approval == ISSUE_393:
            if not (self.start >= ISSUE_393_START and self.until == ISSUE_393_UNTIL):
                raise ValueError("The Issue #393 grant covers only the November window")
            return
        if owner_key is None or not OwnerDecisions(owner_key).verify(self.message(), self.approval):
            raise ValueError("The window needs the owner's signature over its expiry and reason")


def owner_key(directory: Path) -> Path | None:
    config = directory / "config.json"
    if not config.exists():
        return None
    value = json.loads(config.read_text()).get("owner_key")
    return Path(value) if value else None


def read_window(directory: Path) -> Window | None:
    """The validated active window, None when there is none; ValueError when unsafe."""
    private_directory(directory)
    path = directory / "active"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("CI window activation must be an owner-only regular file")
    record = json.loads(path.read_text())
    if (record.get("policy"), record.get("repository")) != (ZERO_SPEND_CI_WINDOW, REPOSITORY):
        raise ValueError("CI window activation names another policy or repository")
    window = Window(
        datetime.fromisoformat(record["start"]),
        datetime.fromisoformat(record["until"]),
        str(record["reason"]),
        str(record["approval"]),
    )
    window.validate(owner_key(directory))
    return window


@dataclass(frozen=True)
class Verification:
    base: str
    sha: str
    tree: str
    verifier: str
    checked_at: str
    plan: tuple[str, ...] = ()

    @property
    def summary(self) -> str:
        plan = ", ".join(self.plan) or "baseline"
        return (
            f"{ZERO_SPEND_CI_WINDOW}: local CI ({plan}) passed at {self.checked_at} for merge "
            f"tree {self.tree} of {self.sha} into {self.base} (runner {self.verifier[:12]})."
        )


class LocalVerification:
    """Consume signed local CI evidence; start the sandboxed runner when it is missing."""

    def __init__(
        self,
        directory: Path,
        *,
        clock: Callable[[], datetime] = utcnow,
        remote_clock: Callable[[], datetime] = github_time,
        on_complete: Callable[[], None] | None = None,
        launch: Callable[[list[str]], subprocess.Popen[bytes]] | None = None,
    ) -> None:
        self.directory, self.clock, self.remote_clock = directory, clock, remote_clock
        self.on_complete = on_complete
        self.launch = launch or self.spawn
        self.sample: tuple[datetime, float] | None = None
        self.window: Window | None = None
        self.running: dict[tuple[str, str], subprocess.Popen[bytes]] = {}

    def authorized_time(self) -> datetime | None:
        now = self.clock()
        try:
            window = read_window(self.directory)
            if window is None or not window.start <= now < window.until - SAFETY_MARGIN:
                return None
            elapsed = time.monotonic() - self.sample[1] if self.sample else float("inf")
            if self.sample is None or elapsed < 0 or elapsed >= SAFETY_MARGIN.total_seconds():
                self.sample = (self.remote_clock(), time.monotonic())
                elapsed = 0
            remote = self.sample[0] + timedelta(seconds=elapsed)
            if abs(remote - now) > SAFETY_MARGIN:
                return None
            if window.start <= remote < window.until - SAFETY_MARGIN:
                self.window = window
                return now
        except (OSError, ValueError, TypeError, KeyError):
            return None
        return None

    def verify(self, tree: GitTree, base: str, head: str) -> Verification:
        """Return passing evidence for merging head into base, or raise Blocked."""
        if self.authorized_time() is None:
            raise Blocked("LOCAL_CI_UNAVAILABLE: verify window activation and trusted time")
        if not all(SHA.fullmatch(sha) for sha in (base, head)):
            raise Blocked("LOCAL_CI_BLOCKED: local verification needs exact Git commit IDs")
        try:
            merged = pr_local_ci.merge_tree(tree.path, base, head)
            evidence = pr_local_ci.read_evidence(self.directory, base, merged)
        except ValueError as error:
            if str(error) == "MERGE_CONFLICT":
                raise Blocked(f"MERGE_CONFLICT: {tree.conflicts(base, head)}") from error
            raise Blocked(f"LOCAL_CI_BLOCKED: {error}") from error
        except (OSError, subprocess.SubprocessError) as error:
            raise Blocked(f"LOCAL_CI_BLOCKED: {error}") from error
        if evidence is not None and self.covers(evidence.get("finished_at")):
            if evidence["status"] == "success":
                return Verification(
                    base,
                    head,
                    merged,
                    evidence["runner"],
                    evidence["finished_at"],
                    tuple(evidence["plan"]),
                )
            if evidence["status"] == "failure":
                failed = [job["name"] for job in evidence["jobs"] if job["status"] == "failure"]
                raise Blocked(
                    f"CI_FAILED: local {', '.join(failed)} failed for merge tree {merged}; "
                    f"see {evidence['log']}.*.log"
                )
            if self.clock() - datetime.fromisoformat(evidence["finished_at"]) < ERROR_RETRY:
                raise Blocked(f"LOCAL_CI_ERROR: {evidence.get('detail', 'runner error')}; retrying")
        self.start(tree.path, base, head)
        raise Blocked(f"CI_WAITING: local verification is running for merge tree {merged}")

    def covers(self, value: Any) -> bool:
        """Evidence counts only when it was produced inside the active window."""
        try:
            at = datetime.fromisoformat(str(value))
        except ValueError:
            return False
        return self.window is not None and self.window.start <= at < self.window.until

    def start(self, source: Path, base: str, head: str) -> None:
        key = (base, head)
        process = self.running.get(key)
        if process is not None and process.poll() is None:
            return
        argv = [
            sys.executable,
            "-m",
            "scripts.pr_local_ci",
            "--state",
            str(self.directory),
            "verify",
            "--source",
            str(source),
            base,
            head,
        ]
        process = self.launch(argv)
        self.running[key] = process
        if self.on_complete is not None:
            callback = self.on_complete

            def notify() -> None:
                process.wait()
                callback()

            threading.Thread(target=notify, daemon=True).start()

    def spawn(self, argv: list[str]) -> subprocess.Popen[bytes]:
        log = (self.directory / "runner.log").open("ab")
        # A separate session survives a controller restart; the runner's lock
        # prevents a second copy for the same request.
        return subprocess.Popen(
            argv,
            cwd=Path(__file__).resolve().parents[1],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )


SHA = re.compile(r"[0-9a-f]{40}")
