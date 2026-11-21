"""Read assessed PR and release status without granting delivery privileges."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from scripts.pr_assessment import MAIN, REPOSITORY, Blocked, require_complete
from scripts.pr_controller import Checks
from scripts.pr_follow_ups import read_release_state
from scripts.pr_github import GitHub
from scripts.pr_owner_auth import OwnerAuthority
from scripts.pr_passkey import Approvals, ReviewScope
from scripts.pr_policy import GitTree, OwnerDecisions
from scripts.pr_review import read_review

REPO_URL = f"https://github.com/{REPOSITORY}"
REFRESH_SECONDS = 30


class ApprovalView:
    def __init__(
        self,
        client: Callable[[], GitHub],
        app_id: int,
        tree: GitTree,
        approvals: Approvals,
        release_state: Path,
        owner: OwnerDecisions,
    ) -> None:
        self.client, self.app_id, self.tree = client, app_id, tree
        self.approvals, self.release_state = approvals, release_state
        self.authority = OwnerAuthority(owner, approvals)
        self.lock = threading.Lock()
        self.cached: tuple[float, list[dict[str, Any]]] = (0, [])

    def base(self, read: GitHub) -> str:
        return str(read.get(f"/git/ref/heads/{MAIN}")["object"]["sha"])

    def open_review(
        self, read: GitHub, pull: dict[str, Any], base: str
    ) -> tuple[dict[str, Any], ReviewScope | None]:
        number, head = pull["number"], pull["head"]["sha"]
        comments = list(read.pages(f"/issues/{number}/comments"))
        review = read_review(read, self.tree, pull, base, comments)
        if review.risk != "HIGH":
            raise Blocked("This pull request follows routine delivery.")
        details = review.details(self.tree)
        current = review.branch_base == base
        scope = review.scope(base, details) if current else None
        details.update(self.reference(pull))
        details.update(review.links())
        latest = Checks(read, read, self.app_id).latest(head)
        try:
            require_complete(review.assessment)
        except Blocked:
            scope = None
        decision = self.authority.resolve(scope, comments) if scope is not None else None
        resolved = decision.kind if decision else None
        reason = latest["output"]["summary"] if latest else "Waiting for gate evaluation."
        if not current:
            reason = "The controller must integrate the live main before a decision can be made."
        details.update(
            base=base,
            state=self.status(number, resolved, current, reason),
            gate=reason,
            binding=scope.fingerprint if scope else None,
            source=decision.source if decision else None,
        )
        return details, scope

    def status(self, number: int, resolved: str | None, current: bool, reason: str) -> str:
        if resolved:
            return "approved" if resolved == "approve" else "denied"
        if not current or self.approvals.has_decision(number):
            return "stale"
        if not reason.startswith(
            ("OWNER_APPROVAL_REQUIRED:", "CI_WAITING:", "GITHUB_PENDING:", "Waiting for gate")
        ):
            return "gate-failed"
        return "pending"

    def reference(self, pull: dict[str, Any]) -> dict[str, Any]:
        number = pull["number"]
        return {
            "repository": REPOSITORY,
            "number": number,
            "title": pull["title"],
            "author": pull["user"]["login"],
            "head": pull["head"]["sha"],
            "github": f"{REPO_URL}/pull/{number}",
        }

    def closed(self, pull: dict[str, Any], releases: dict[str, Any]) -> dict[str, Any]:
        record = self.reference(pull)
        merge = pull.get("merge_commit_sha")
        release = releases.get(merge, {}) if isinstance(merge, str) else {}
        if not pull.get("merged"):
            status = "closed"
        elif release.get("service_deployed_at"):
            status = "deployed"
        elif release:
            status = "deploying"
        else:
            status = "merged"
        return {
            **record,
            "risk": "HIGH",
            "state": status,
            "merge": merge if pull.get("merged") else None,
            "deployed_at": release.get("service_deployed_at"),
        }

    def stale(self, pull: dict[str, Any], base: str) -> dict[str, Any]:
        return {
            **self.reference(pull),
            "risk": "HIGH",
            "base": base,
            "state": "stale",
            "gate": "An earlier decision exists. A fresh current review is required.",
        }

    def recent(self) -> list[dict[str, Any]]:
        with self.lock:
            if time.monotonic() - self.cached[0] < REFRESH_SECONDS and self.cached[0]:
                return self.cached[1]
            read = self.client()
            base = self.base(read)
            read.git_fetch(self.tree.path, f"refs/heads/{MAIN}")
            records = self.pending(read, base)
            releases = (
                {row["sha"]: row for row in read_release_state(self.release_state)["releases"]}
                if self.release_state.is_file()
                else {}
            )
            known = {row["number"] for row in records}
            for number in self.approvals.recent_decisions():
                if number not in known:
                    pull = read.get(f"/pulls/{number}")
                    records.append(
                        self.closed(pull, releases)
                        if pull["state"] == "closed"
                        else self.stale(pull, base)
                    )
            self.cached = (time.monotonic(), records)
            return records

    def pending(self, read: GitHub, base: str) -> list[dict[str, Any]]:
        rows = []
        for listed in read.pages("/pulls", state="open", base=MAIN):
            try:
                details, _ = self.open_review(read, listed, base)
            except Blocked:
                continue
            rows.append(details)
        return rows

    def current(self, number: int) -> tuple[dict[str, Any], ReviewScope]:
        read = self.client()
        base = self.base(read)
        read.git_fetch(self.tree.path, f"refs/heads/{MAIN}")
        pull = read.get(f"/pulls/{number}")
        details, scope = self.open_review(read, pull, base)
        if scope is None or self.base(read) != base:
            raise Blocked("The live review changed. Open Review changes again.")
        return details, scope

    def invalidate(self) -> None:
        # The short-lived queue is only for display. Signing always reads GitHub.
        with self.lock:
            self.cached = (0, [])
