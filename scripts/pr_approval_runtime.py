"""Load the opt-in owner approval service from protected local configuration."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread

from webauthn.helpers import base64url_to_bytes

from scripts.pr_approval_http import ApprovalHTTP, SessionCheck
from scripts.pr_approval_view import ApprovalView
from scripts.pr_controller import INDEPENDENT_GATE, Checks
from scripts.pr_github import CHECKS, READ, App, GitHub, private_file
from scripts.pr_passkey import Approvals, RelyingParty
from scripts.pr_policy import GitTree, OwnerDecisions


@dataclass(frozen=True)
class ApprovalRuntime:
    store: Approvals | None = None
    app: App | None = None
    http: ApprovalHTTP | None = None

    def checks(self, read: GitHub) -> Checks | None:
        if self.app is None:
            return None
        return Checks(read, self.app.client(CHECKS), self.app.id, INDEPENDENT_GATE)


def initialize(
    state: Path,
    release_state: Path,
    delivery_app: App,
    tree: GitTree,
    owner: OwnerDecisions,
    wake: Event,
) -> ApprovalRuntime:
    cfg = state / "passkey.json"
    if not cfg.exists():
        return ApprovalRuntime()
    private_file(cfg)
    settings = json.loads(cfg.read_text())
    check_isolation(state, settings["agent_uids"])
    mode = settings["mode"]
    if mode not in {"shadow", "active", "ssh-only"}:
        raise ValueError("Invalid passkey rollout mode")
    app_state = state / "authorization-app"
    check_isolation(app_state, settings["agent_uids"])
    app = App(app_state, checks_only=True)
    if delivery_app.id == app.id:
        raise ValueError("Authorization GitHub App must be independent of the delivery App")
    if mode == "ssh-only":
        return ApprovalRuntime(app=app)
    rp = RelyingParty(settings["origin"], base64url_to_bytes(settings["owner_handle"]))
    store = Approvals(state / "passkeys.sqlite3", rp, owner.verify)
    read_only = App(state)
    view = ApprovalView(lambda: read_only.client(READ), delivery_app.id, tree, store, release_state)
    http = ApprovalHTTP(
        store,
        view,
        SessionCheck(settings["api"], settings["admin_origin"]),
        wake.set,
        state / "localhost.crt",
        state / "localhost.key",
        mode == "shadow",
    )
    Thread(target=http.serve_forever, name="owner-approvals", daemon=True).start()
    return ApprovalRuntime(
        store=store if mode == "active" else None,
        app=app if mode == "active" else None,
        http=http,
    )


def check_isolation(state: Path, agent_uids: list[int]) -> None:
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
    # State roots and ancestors may never let some other account replace the
    # directory, App key, pinned owner key, or executable deployment.
    for directory in (state.resolve(), *state.resolve().parents):
        info = directory.stat()
        if info.st_uid not in {0, current} or info.st_mode & 0o022:
            raise ValueError("Approval state has a writable or foreign-owned ancestor")
    if stat.S_IMODE(state.stat().st_mode) & 0o077:
        raise ValueError("Approval state must be private to the delivery UID")
