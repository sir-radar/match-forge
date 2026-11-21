"""Run the repository's trusted delivery controller independently of coding agents."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sqlite3
import subprocess
import time
from pathlib import Path
from threading import Event
from typing import Any

from scripts.pr_ci_window import LocalVerification
from scripts.pr_controller import Checks, Controller, OwnerAuthorizationMode, event_cursor
from scripts.pr_follow_ups import Registry, read_release_state
from scripts.pr_freshness import Freshness
from scripts.pr_github import CHECKS, ISSUES, MERGE, READ, App, GitHub, GitHubError, private_file
from scripts.pr_main_sync import MainSync
from scripts.pr_policy import GitTree, OwnerDecisions
from scripts.pr_service_state import exclusive, read_state, write_state

LOG = logging.getLogger("matchforge-delivery")


def mirror(directory: Path) -> Path:
    path = directory / "mirror.git"
    if not path.is_dir():
        subprocess.run(["git", "init", "--bare", "--quiet", str(path)], check=True, timeout=30)
    return path


def owner_authorization(directory: Path) -> OwnerAuthorizationMode | None:
    """Read the public pin of the isolated Owner Authorization App, if configured."""
    path = directory / "owner-authorization.json"
    if not path.exists():
        return None
    private_file(path)
    raw = json.loads(path.read_text())
    if raw.get("mode") not in {"shadow", "active"} or type(raw.get("app_id")) is not int:
        raise ValueError("owner-authorization.json needs an integer app_id and shadow/active mode")
    return OwnerAuthorizationMode(raw["app_id"], raw["mode"] == "active")


class Service:
    def __init__(
        self, directory: Path, release_state: Path, primary: Path, ci_window: Path | None = None
    ) -> None:
        self.directory, self.release_state = directory, release_state
        self.app = App(directory)
        self.tree = GitTree(mirror(directory))
        self.owner = OwnerDecisions(directory / "owner-approval.pub")
        self.wake = Event()
        self.authority = owner_authorization(directory)
        self.local_ci = (
            LocalVerification(ci_window, on_complete=self.wake.set) if ci_window else None
        )
        self.freshness = Freshness(directory, primary, self.tree)
        self.sync = MainSync(primary, self.tree.path, directory, release_state)
        self.last_result = ""
        previous = read_state(directory / "controller-status.json")
        self.health: dict[str, Any] = {
            "pid": os.getpid(),
            "pin": Path.cwd().name,
            "last_success_at": previous.get("last_success_at"),
            "last_error": previous.get("last_error"),
        }

    def heartbeat(self, **values: Any) -> None:
        self.health.update(heartbeat_at=time.time(), **values)
        try:
            write_state(self.directory / "controller-status.json", self.health)
        except OSError:
            LOG.warning("Delivery reconciliation failed: StatusWriteError.")

    def observe(self, sha: str, fetched: bool) -> None:
        try:
            outcome = self.sync.observe(sha, fetched=fetched)
            if outcome:
                LOG.info("Local main sync %s for GitHub main %s.", outcome, sha)
        except (OSError, ValueError):
            # A missing checkout or unwritable sync state cannot stop the PR gate.
            LOG.warning("Local main sync state could not be saved.")

    def active(self) -> bool:
        return (self.directory / "active").is_file() and not (self.directory / "pause").exists()

    def reconcile(self, read: GitHub) -> None:
        registry = Registry(read, self.app.client(ISSUES), self.app.bot, self.owner)
        controller = Controller(
            read,
            self.app.client(MERGE),
            Checks(read, self.app.client(CHECKS), self.app.id),
            registry,
            self.tree,
            self.owner,
            self.active,
            self.authority,
            local_ci=self.local_ci,
            observe_main=self.observe,
            freshness=self.freshness,
        )
        result = controller.cycle()
        if result != self.last_result:
            LOG.info("%s", result)
            self.last_result = result
        if self.release_state.is_file():
            registry.reconcile(read_release_state(self.release_state))
        self.heartbeat(last_success_at=time.time(), last_error=None)
        LOG.info("Controller reconciled (pid %d, pin %s).", self.health["pid"], self.health["pin"])

    def run(self, once: bool) -> None:
        last_event: int | str = -1
        last_cycle = float("-inf")
        backoff = 0
        self.heartbeat()
        LOG.info("Controller started (pid %d, pin %s).", self.health["pid"], self.health["pin"])
        while True:
            prompted = self.wake.is_set()
            if prompted:
                self.wake.clear()
            with exclusive(self.directory / "reconcile.lock") as acquired:
                if not acquired:
                    if once:
                        raise RuntimeError("Controller lifecycle operation is in progress")
                else:
                    last_event, last_cycle, backoff = self.tick(
                        last_event, last_cycle, backoff, prompted, once
                    )
            if once:
                return
            self.wake.wait(backoff or 45)

    def tick(
        self, last_event: int | str, last_cycle: float, backoff: int, prompted: bool, once: bool
    ) -> tuple[int | str, float, int]:
        self.heartbeat()
        try:
            read = self.app.client(READ)
            window = self.local_ci is not None and self.local_ci.authorized_time() is not None
            cursor = event_cursor(read, window=window)
            if once or prompted or cursor != last_event or time.monotonic() - last_cycle >= 300:
                self.reconcile(read)
                last_event, last_cycle = cursor, time.monotonic()
            return last_event, last_cycle, 0
        except (
            RuntimeError,
            ValueError,
            OSError,
            sqlite3.Error,
            subprocess.SubprocessError,
        ) as error:
            reason = (
                f"GitHub HTTP {error.status}"
                if isinstance(error, GitHubError)
                else type(error).__name__
            )
            self.heartbeat(last_error=reason)
            LOG.error("Delivery reconciliation failed: %s.", reason)
            if once:
                raise
            return last_event, last_cycle, min(backoff * 2 or 30, 300)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--release-state", type=Path, required=True)
    parser.add_argument("--primary", type=Path, required=True)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--ci-window", type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    os.umask(0o077)
    with exclusive(args.state / "service.lock") as acquired:
        if not acquired:
            raise SystemExit("Another MatchForge delivery controller holds the service lock.")
        Service(args.state, args.release_state, args.primary, args.ci_window).run(args.once)


if __name__ == "__main__":
    main()
