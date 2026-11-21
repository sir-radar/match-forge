"""Run the repository's trusted delivery controller independently of coding agents."""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import sqlite3
import subprocess
import time
from pathlib import Path
from threading import Event

from scripts.pr_ci_window import LocalVerification
from scripts.pr_controller import Checks, Controller, OwnerAuthorizationMode, event_cursor
from scripts.pr_follow_ups import Registry, read_release_state
from scripts.pr_github import CHECKS, ISSUES, MERGE, READ, App, private_file
from scripts.pr_policy import GitTree, OwnerDecisions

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


def run(directory: Path, release_state: Path, once: bool, ci_window: Path | None = None) -> None:
    app = App(directory)
    tree = GitTree(mirror(directory))
    owner = OwnerDecisions(directory / "owner-approval.pub")
    wake = Event()
    authority = owner_authorization(directory)
    local_ci = LocalVerification(ci_window, on_complete=wake.set) if ci_window else None
    last_event: int | str = -1
    last_cycle = float("-inf")
    backoff = 0
    last_result = ""
    while True:
        prompted = wake.is_set()
        if prompted:
            wake.clear()
        try:
            read = app.client(READ)
            window = local_ci is not None and local_ci.authorized_time() is not None
            cursor = event_cursor(read, window=window)
            if once or prompted or cursor != last_event or time.monotonic() - last_cycle >= 300:
                registry = Registry(read, app.client(ISSUES), app.bot, owner)
                controller = Controller(
                    read,
                    app.client(MERGE),
                    Checks(read, app.client(CHECKS), app.id),
                    registry,
                    tree,
                    owner,
                    lambda: (directory / "active").is_file() and not (directory / "pause").exists(),
                    authority,
                    local_ci,
                )
                result = controller.cycle()
                if result != last_result:
                    LOG.info("%s", result)
                    last_result = result
                if release_state.is_file():
                    registry.reconcile(read_release_state(release_state))
                last_event, last_cycle = cursor, time.monotonic()
            backoff = 0
        except (
            RuntimeError,
            ValueError,
            OSError,
            sqlite3.Error,
            subprocess.SubprocessError,
        ) as error:
            LOG.error("Delivery reconciliation paused for this cycle. %s", error)
            if once:
                raise
            backoff = min(backoff * 2 or 30, 300)
        if once:
            return
        wake.wait(backoff or 45)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--release-state", type=Path, required=True)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--ci-window", type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    os.umask(0o077)
    with (args.state / "service.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(
                "Another MatchForge delivery controller holds the service lock."
            ) from None
        run(args.state, args.release_state, args.once, args.ci_window)


if __name__ == "__main__":
    main()
