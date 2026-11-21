"""The ZERO_SPEND_CI_WINDOW policy: when local CI evidence may replace hosted CI (Issue #393).

The window is valid only while the owner-only activation marker matches the
approved dates and both the local clock and a fresh GitHub time sample are inside
[START, END). Code enforces END even when restoration has not run.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from scripts import pr_local_ci
from scripts.pr_assessment import REPOSITORY, Blocked
from scripts.pr_policy import GitTree

ZERO_SPEND_CI_WINDOW = "ZERO_SPEND_CI_WINDOW"
START = datetime(2026, 11, 21, tzinfo=UTC)
END = datetime(2026, 12, 1, tzinfo=UTC)
SAFETY_MARGIN = timedelta(seconds=30)
ERROR_RETRY = timedelta(minutes=10)
MARKER = f"{REPOSITORY}\n{ZERO_SPEND_CI_WINDOW}\n{START.isoformat()}\n{END.isoformat()}\n"


def utcnow() -> datetime:
    return datetime.now(UTC)


def github_time() -> datetime:
    # A fresh TLS response provides an independent clock after local restarts
    # or clock rollback. Do not send a credential to this public endpoint.
    request = Request(
        f"https://api.github.com/?matchforge_time={time.time_ns()}",
        method="HEAD",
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


def marker_active(directory: Path) -> bool:
    private_directory(directory)
    path = directory / "active"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("CI window activation must be an owner-only regular file")
    if path.read_text() != MARKER:
        raise ValueError("CI window activation does not match the approved dates and repository")
    return True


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
        self.running: dict[tuple[str, str], subprocess.Popen[bytes]] = {}

    def authorized_time(self) -> datetime | None:
        now = self.clock()
        if not START <= now < END - SAFETY_MARGIN:
            return None
        try:
            if not marker_active(self.directory):
                return None
            elapsed = time.monotonic() - self.sample[1] if self.sample else float("inf")
            if self.sample is None or elapsed < 0 or elapsed >= SAFETY_MARGIN.total_seconds():
                self.sample = (self.remote_clock(), time.monotonic())
                elapsed = 0
            remote = self.sample[0] + timedelta(seconds=elapsed)
            if abs(remote - now) > SAFETY_MARGIN:
                return None
            if START <= remote < END - SAFETY_MARGIN:
                return now
        except (OSError, ValueError, TypeError):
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
        if evidence is not None and in_window(evidence.get("finished_at")):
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


def in_window(value: Any) -> bool:
    try:
        return START <= datetime.fromisoformat(str(value)) < END
    except ValueError:
        return False
