"""Bounded maintenance that gives way to deployment (#1244, #1247).

Release-directory pruning in the release agent and the worktree cleanup pass that runs
after each release cycle both work through a backlog one item at a time. Between items
they ask a `Budget` whether to stop: when their time is spent, or as soon as a merge newer
than the release mirror's fetched head is waiting, so the next cycle deploys it first.
What is left resumes at the next idle pass.
"""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

BUDGET, DEPLOYMENT_WAITING = "BUDGET", "DEPLOYMENT_WAITING"


def merge_waiting(mirror: Path, remote: str, branch: str) -> bool:
    """Whether the remote branch head differs from the one fetched into ``mirror``.

    An unreachable remote or a missing mirror reports no waiting merge, so a network
    fault never stops maintenance; the next fetch decides.
    """

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "--git-dir", str(mirror), *args],
            text=True,
            timeout=15,
            stderr=subprocess.PIPE,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        ).strip()

    try:
        local = git("rev-parse", f"refs/heads/{branch}")
        listing = git("ls-remote", remote, f"refs/heads/{branch}")
    except (OSError, subprocess.SubprocessError):
        return False
    remote_head = listing.split()[0] if listing else ""
    return bool(remote_head) and remote_head != local


class Budget:
    """Asked between items: why the work must stop now, or None to go on."""

    def __init__(
        self,
        seconds: float,
        waiting: Callable[[], bool] | None = None,
        check_every: float = 20.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.seconds, self.waiting, self.check_every, self.clock = (
            seconds,
            waiting,
            check_every,
            clock,
        )
        self.started = self.last_check = clock()

    def stop_reason(self) -> str | None:
        now = self.clock()
        if now - self.started >= self.seconds:
            return BUDGET
        if self.waiting is not None and now - self.last_check >= self.check_every:
            self.last_check = now
            if self.waiting():
                return DEPLOYMENT_WAITING
        return None
