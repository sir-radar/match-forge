"""Read assessed PR and release status without granting delivery privileges."""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts.pr_assessment import MAIN, REPOSITORY, Blocked, require_complete
from scripts.pr_controller import Checks
from scripts.pr_follow_ups import read_release_state
from scripts.pr_github import GitHub, GitHubError
from scripts.pr_owner_auth import OwnerAuthority
from scripts.pr_passkey import Approvals, ReviewScope
from scripts.pr_policy import GitTree, OwnerDecisions
from scripts.pr_review import read_review

LOG = logging.getLogger("matchforge-delivery")
REPO_URL = f"https://github.com/{REPOSITORY}"
REFRESH_SECONDS = 30
# A page waits this long for GitHub, then shows the last good queue (or none).
# The Admin status request times out at 10 s, so the reply always arrives first.
WAIT_SECONDS = 6.0
# Display-only fallback age. Decisions never use it: they always read GitHub.
STALE_SECONDS = 600
REFRESH_ATTEMPTS = 2
RETRY_DELAY = 2.0


class ReviewsUnavailable(Exception):
    """GitHub could not provide the review queue. The message is safe to show."""


class AppNotInstalled(RuntimeError):
    """The authority runs before setup installs the Owner Authorization App."""


@dataclass(frozen=True)
class Snapshot:
    reviews: list[dict[str, Any]]
    # Seconds since the shown queue was read, when GitHub is failing now.
    stale_seconds: int | None = None
    notice: str | None = None


def explain(error: BaseException) -> str:
    """Describe a GitHub failure without tokens, URLs or response bodies."""
    if isinstance(error, AppNotInstalled):
        return (
            "The Owner Authorization App is not installed yet, so the review queue is "
            "unavailable; finish `make owner-auth-setup`."
        )
    if isinstance(error, GitHubError):
        if error.status == 0:
            return "GitHub could not be reached (connection timed out or failed)."
        if error.status in {401, 403}:
            return f"GitHub refused the Owner Authorization App credentials (HTTP {error.status})."
        if error.status == 429:
            return "GitHub rate-limited the Owner Authorization App."
        return f"GitHub returned HTTP {error.status}."
    if isinstance(error, subprocess.TimeoutExpired):
        return "Fetching main from GitHub timed out."
    if isinstance(error, subprocess.SubprocessError):
        return "Fetching main from GitHub failed."
    if isinstance(error, OSError):
        return "GitHub could not be reached (network error)."
    return "GitHub returned an unexpected response."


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
        # The last queue GitHub returned, kept for display during an outage.
        self.good: tuple[float, list[dict[str, Any]]] = (0, [])
        self.failure: str | None = None
        self.worker: threading.Thread | None = None
        self.generation = 0
        self.wait, self.retry_delay = WAIT_SECONDS, RETRY_DELAY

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
        """The current queue, or ReviewsUnavailable. Never blocks longer than `wait`."""
        return self.snapshot().reviews

    def snapshot(self) -> Snapshot:
        with self.lock:
            fetched, records = self.cached
            if fetched and time.monotonic() - fetched < REFRESH_SECONDS:
                return Snapshot(records)
            worker = self.worker
            if worker is None or not worker.is_alive():
                # One refresh at a time; slow GitHub calls never pile up threads.
                worker = threading.Thread(
                    target=self.refresh, args=(self.generation,), name="approval-queue", daemon=True
                )
                self.worker = worker
                worker.start()
        worker.join(self.wait)
        with self.lock:
            fetched, records = self.cached
            if fetched and time.monotonic() - fetched < REFRESH_SECONDS:
                return Snapshot(records)
            failure = self.failure or "GitHub is responding slowly."
            read, previous = self.good
            if read and time.monotonic() - read < STALE_SECONDS:
                age = int(time.monotonic() - read)
                return Snapshot(previous, age, f"{failure} Showing the queue from {age} s ago.")
        raise ReviewsUnavailable(failure)

    def refresh(self, generation: int) -> None:
        for attempt in range(REFRESH_ATTEMPTS):
            try:
                records = self.load()
            except Exception as error:  # noqa: BLE001 - recorded, sanitized and retried
                with self.lock:
                    self.failure = explain(error)
                LOG.warning(
                    "Approval queue refresh %d/%d failed: %s",
                    attempt + 1,
                    REFRESH_ATTEMPTS,
                    explain(error),
                )
                if attempt + 1 < REFRESH_ATTEMPTS:
                    time.sleep(self.retry_delay * (attempt + 1))
                continue
            now = time.monotonic()
            with self.lock:
                self.good, self.failure = (now, records), None
                if generation == self.generation:
                    self.cached = (now, records)
            return

    def load(self) -> list[dict[str, Any]]:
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
            self.generation += 1
            self.cached = (0, [])
