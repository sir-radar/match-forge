"""Read and bind the exact review presented for a high-risk decision."""

from __future__ import annotations

import hashlib
import subprocess
from dataclasses import dataclass
from typing import Any

from scripts import release_risk
from scripts.pr_assessment import MAIN, REPOSITORY, Blocked, submitted_assessment
from scripts.pr_github import GitHub
from scripts.pr_passkey import ReviewScope, digest
from scripts.pr_policy import GitTree

PAUSE = "matchforge:pause"


@dataclass(frozen=True)
class Review:
    pull: dict[str, Any]
    assessment: dict[str, Any]
    comment_id: int
    branch_base: str
    risk: str

    def details(self, tree: GitTree) -> dict[str, Any]:
        files = (
            release_risk.git(
                tree.path,
                "diff",
                "--name-only",
                "-z",
                "--no-renames",
                self.branch_base,
                self.pull["head"]["sha"],
                "--",
            )
            .decode("utf-8", "backslashreplace")
            .rstrip("\0")
        )
        return {
            "title": self.pull["title"],
            "author": self.pull["user"]["login"],
            "risk": self.risk,
            "summary": self.assessment["summary"],
            "files": files.split("\0") if files else [],
            "changes_digest": hashlib.sha256(
                tree.changes(self.branch_base, self.pull["head"]["sha"])
            ).hexdigest(),
            "follow_ups": self.assessment["follow_ups"],
            "blocking_issues": self.assessment["blocking_issues"],
        }

    def scope(self, base: str, details: dict[str, Any]) -> ReviewScope:
        if self.risk != "HIGH" or self.branch_base != base:
            raise Blocked("STALE_DECISION: an exact, current high-risk review is required")
        return ReviewScope(
            self.pull["number"],
            self.pull["head"]["sha"],
            base,
            digest({"comment": self.comment_id, "assessment": self.assessment}),
            digest(details),
        )

    def links(self) -> dict[str, str]:
        repo = f"https://github.com/{REPOSITORY}"
        number, head = self.pull["number"], self.pull["head"]["sha"]
        return {
            "diff": f"{repo}/compare/{self.branch_base}...{head}",
            "assessment": f"{repo}/pull/{number}#issuecomment-{self.comment_id}",
        }


def same_repository(pull: dict[str, Any]) -> bool:
    repository = pull["head"]["repo"]
    return repository is not None and repository["id"] == pull["base"]["repo"]["id"]


def read_review(
    read: GitHub,
    tree: GitTree,
    pull: dict[str, Any],
    base: str,
    comments: list[dict[str, Any]],
) -> Review:
    if pull["draft"] or pull["state"] != "open" or pull["base"]["ref"] != MAIN:
        raise Blocked("PR_NOT_READY: mark the pull request ready against main")
    if any(label["name"] == PAUSE for label in pull["labels"]):
        raise Blocked("PR_PAUSED: remove the matchforge:pause label to resume")
    if not same_repository(pull):
        raise Blocked("FORK_NOT_SUPPORTED: use an authorized branch in this repository")
    assessment, record = submitted_assessment(pull, comments)
    fetch_head(read, tree, pull)
    branch_base = tree.reviewed(assessment, pull["head"]["sha"], base)
    risk = tree.risk(branch_base, pull["head"]["sha"])
    if assessment["risk"] != risk:
        raise Blocked(f"RISK_MISMATCH: publish a {risk} assessment")
    return Review(pull, assessment, record["id"], branch_base, risk)


def fetch_head(read: GitHub, tree: GitTree, pull: dict[str, Any]) -> None:
    try:
        if tree.git("cat-file", "-t", pull["head"]["sha"]) == "commit":
            return
    except subprocess.CalledProcessError:
        pass
    read.git_fetch(tree.path, f"refs/pull/{pull['number']}/head")
