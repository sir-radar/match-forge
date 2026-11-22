"""Isolated MatchForge owner-authorization service (Issue #413).

Runs as a dedicated macOS service account, never as a coding-agent UID. It
holds the independent Owner Authorization App key, the passkey database, the
pinned owner SSH public key and the localhost TLS key. It serves the Admin
passkey ceremony and publishes the source-pinned `MatchForge Owner
Authorization` check for every open PR:

- ROUTINE (by the trusted risk policy): success, no owner decision needed.
- HIGH: success only for a verified passkey or SSH decision bound to the exact
  current review scope; otherwise a failure that names what is required.

It never runs PR code, holds no merge rights and has no delivery App key.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import sqlite3
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread
from typing import Any

from webauthn.helpers import base64url_to_bytes

from scripts.delivery_policy import MERGE_ON_GITHUB
from scripts.pr_approval_http import ApprovalHTTP, SessionCheck
from scripts.pr_approval_view import AppNotInstalled, ApprovalView
from scripts.pr_assessment import MAIN, Blocked
from scripts.pr_controller import INDEPENDENT_GATE, Checks
from scripts.pr_github import CHECKS, App, GitHub, GitHubError, private_file
from scripts.pr_owner_auth import OwnerAuthority
from scripts.pr_passkey import Approvals, RelyingParty
from scripts.pr_policy import GitTree, OwnerDecisions
from scripts.pr_review import read_review

LOG = logging.getLogger("matchforge-owner-auth")
LABEL = "com.matchforge.owner-auth"
READ = {
    "checks": "read",
    "contents": "read",
    "issues": "read",
    "metadata": "read",
    "pull_requests": "read",
}
ROUTINE = "ROUTINE: the trusted policy requires no owner decision for this change."


@dataclass(frozen=True)
class Settings:
    origin: str
    owner_handle: bytes
    agent_uids: list[int]
    api: str
    admin_origin: str
    delivery_app_id: int

    @classmethod
    def load(cls, path: Path) -> Settings:
        private_file(path)
        raw = json.loads(path.read_text())
        return cls(
            str(raw["origin"]),
            base64url_to_bytes(raw["owner_handle"]),
            list(raw["agent_uids"]),
            str(raw["api"]),
            str(raw["admin_origin"]),
            int(raw["delivery_app_id"]),
        )


def check_isolation(state: Path, agent_uids: list[int]) -> None:
    """Refuse to hold owner authority in a UID that coding agents share."""
    current = os.getuid()
    if state != state.resolve():
        raise ValueError("Use the physical absolute path for isolated approval state")
    if (
        current == 0
        or not isinstance(agent_uids, list)
        or not agent_uids
        or any(type(uid) is not int or uid < 1 for uid in agent_uids)
        or current in agent_uids
    ):
        raise ValueError(
            "Run approvals under a dedicated non-root UID, separate from coding agents"
        )
    # No ancestor may let another account replace the state, keys or database.
    for directory in (state, *state.parents):
        info = directory.stat()
        if info.st_uid not in {0, current} or info.st_mode & 0o022:
            raise ValueError("Approval state has a writable or foreign-owned ancestor")
    if stat.S_IMODE(state.stat().st_mode) & 0o077:
        raise ValueError("Approval state must be private to the service UID")


class Authority:
    def __init__(self, state: Path, release_state: Path) -> None:
        self.settings = Settings.load(state / "authority.json")
        check_isolation(state, self.settings.agent_uids)
        # Without the App the service still serves local enrollment
        # (Issue #430); publication waits until setup installs the App.
        self.app = App(state, authority=True) if (state / "app.json").exists() else None
        if self.app is not None and self.app.id == self.settings.delivery_app_id:
            raise ValueError("The Owner Authorization App must be independent of the delivery App")
        self.tree = GitTree(mirror(state))
        self.owner = OwnerDecisions(state / "owner-approval.pub")
        rp = RelyingParty(self.settings.origin, self.settings.owner_handle)
        self.store = Approvals(state / "passkeys.sqlite3", rp, self.owner.verify)
        self.authority = OwnerAuthority(self.owner, self.store)
        self.wake = Event()
        self.seen: dict[int, tuple[Any, ...]] = {}
        self.view = ApprovalView(
            self.read,
            self.settings.delivery_app_id,
            self.tree,
            self.store,
            release_state,
            self.owner,
        )
        self.http = ApprovalHTTP(
            self.store,
            self.view,
            SessionCheck(self.settings.api, self.settings.admin_origin),
            self.wake.set,
            state / "localhost.crt",
            state / "localhost.key",
            False,
        )

    def github(self) -> App:
        if self.app is None:
            raise AppNotInstalled(
                "Owner Authorization App is not installed yet; local enrollment is available"
            )
        return self.app

    def read(self) -> GitHub:
        return self.github().client(READ)

    def checks(self) -> Checks:
        app = self.github()
        return Checks(self.read(), app.client(CHECKS), app.id, INDEPENDENT_GATE)

    def cycle(self) -> str:
        read = self.read()
        base = str(read.get(f"/git/ref/heads/{MAIN}")["object"]["sha"])
        checks: Checks | None = None
        passing = 0
        for pull in read.pages("/pulls", state="open", base=MAIN):
            # A PR's updated_at moves with every push, label or comment, so an
            # unchanged key means unchanged evidence. Passkey decisions and
            # main changes clear the cache. This keeps API use near zero when idle.
            key = (pull["head"]["sha"], base, pull["updated_at"])
            if self.seen.get(pull["number"], (None,))[:3] != key:
                if checks is None:
                    read.git_fetch(self.tree.path, f"refs/heads/{MAIN}")
                    checks = self.checks()
                summary, success = self.evaluate(read, pull, base)
                checks.publish(pull["head"]["sha"], summary, success=success)
                self.seen[pull["number"]] = (*key, success)
            passing += bool(self.seen[pull["number"]][3])
        return f"Owner authorization current for open PRs; {passing} passing."

    def forget(self) -> None:
        self.seen.clear()

    def evaluate(self, read: GitHub, pull: dict[str, Any], base: str) -> tuple[str, bool]:
        number = pull["number"]
        try:
            comments = list(read.pages(f"/issues/{number}/comments"))
            review = read_review(read, self.tree, pull, base, comments)
            if review.risk != "HIGH":
                return ROUTINE, True
            if review.branch_base != base:
                return "BRANCH_BEHIND: approve after the controller integrates live main.", False
            scope = review.scope(base, review.details(self.tree))
            resolved = self.authority.resolve(scope, comments)
        except Blocked as error:
            return str(error), False
        if resolved is None:
            return (
                f"OWNER_APPROVAL_REQUIRED: retired controller gate. {MERGE_ON_GITHUB} "
                f"Binding {scope.fingerprint}",
                False,
            )
        if resolved.kind == "reject":
            return f"OWNER_REJECTED: {resolved.source} rejection of {scope.fingerprint}", False
        LOG.info("PR #%s authorized by %s for %s", number, resolved.source, scope.fingerprint)
        return f"OWNER_APPROVED: {resolved.source} approval of {scope.fingerprint}", True


def mirror(directory: Path) -> Path:
    path = directory / "mirror.git"
    if not path.is_dir():
        subprocess.run(["git", "init", "--bare", "--quiet", str(path)], check=True, timeout=30)
    return path


def run(state: Path, release_state: Path, once: bool) -> None:
    authority = Authority(state, release_state)
    if not once:
        Thread(target=authority.http.serve_forever, name="owner-approvals", daemon=True).start()
    last, backoff = "", 0
    while True:
        try:
            result = authority.cycle()
            if result != last:
                LOG.info("%s", result)
                last = result
            backoff = 0
        except (GitHubError, RuntimeError, ValueError, OSError, sqlite3.Error) as error:
            # Fail closed: an unpublished check keeps GitHub's required check pending.
            LOG.error("Owner authorization cycle failed; retrying. %s", error)
            if once:
                raise
            backoff = min(backoff * 2 or 30, 300)
        except subprocess.SubprocessError as error:
            LOG.error("Git mirror refresh failed; retrying. %s", error)
            backoff = min(backoff * 2 or 30, 300)
        if once:
            return
        if authority.wake.wait(backoff or 60):
            authority.forget()  # An owner decision was recorded: re-evaluate now.
        authority.wake.clear()
        authority.view.invalidate()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--release-state", type=Path, required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    os.umask(0o077)
    with (args.state / "service.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another owner-authorization service holds the lock.") from None
        run(args.state, args.release_state, args.once)


if __name__ == "__main__":
    main()
