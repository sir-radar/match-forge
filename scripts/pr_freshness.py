"""Reconcile PR branch ancestry independently of merge authorization."""

from __future__ import annotations

import logging
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from scripts.pr_assessment import MAIN, Blocked
from scripts.pr_github import GitHub, GitHubError
from scripts.pr_main_sync import git
from scripts.pr_policy import GitTree
from scripts.pr_review import PAUSE, same_repository
from scripts.pr_service_state import exclusive, read_state, write_state

LOG = logging.getLogger("matchforge-delivery")
RETRY_SECONDS = 300
MAX_ATTEMPTS = 3


def eligible(pull: dict[str, Any]) -> bool:
    return (
        pull["state"] == "open"
        and pull["base"]["ref"] == MAIN
        and pull["head"]["ref"] != MAIN
        and same_repository(pull)
        and not any(label["name"] == PAUSE for label in pull["labels"])
    )


def worktree_hold(primary: Path, tree: GitTree, branch: str, head: str) -> str:
    records = git(primary, "worktree", "list", "--porcelain", "-z").stdout.split("\0\0")
    for record in records:
        fields = dict(field.partition(" ")[::2] for field in record.split("\0") if field)
        if fields.get("branch") != f"refs/heads/{branch}":
            continue
        path = Path(fields["worktree"])
        if path.resolve() != path or not path.is_dir() or "locked" in fields:
            return "Unlock or inspect the PR worktree."
        status = git(path, "status", "--porcelain", "--untracked-files=normal").stdout
        if status or tree.merge_base(fields["HEAD"], head) != fields["HEAD"]:
            return "Finish or publish the changes in the PR worktree."
        for name in (
            "index.lock",
            "MERGE_HEAD",
            "CHERRY_PICK_HEAD",
            "REVERT_HEAD",
            "rebase-merge",
            "rebase-apply",
            "sequencer",
        ):
            marker = git(path, "rev-parse", "--path-format=absolute", "--git-path", name).stdout
            if Path(marker.strip()).exists():
                return "Finish the Git operation in the PR worktree."
    return ""


class Freshness:
    def __init__(self, directory: Path, primary: Path, tree: GitTree) -> None:
        self.directory, self.primary, self.tree = directory, primary, tree
        self.path = directory / "branch-freshness.json"
        self.records = read_state(self.path)

    def prune(self, numbers: set[str]) -> None:
        retained = {key: value for key, value in self.records.items() if key in numbers}
        if retained != self.records:
            self.records = retained
            write_state(self.path, retained)

    def record(
        self, pull: dict[str, Any], base: str, state: str, reason: str, **extra: Any
    ) -> None:
        key = str(pull["number"])
        previous = self.records.get(key, {})
        head = pull["head"]["sha"]
        saved = {
            "head": head,
            "base": base,
            "state": state,
            "reason": reason,
            "owner": pull["user"]["login"],
            **extra,
        }
        if saved == {k: v for k, v in previous.items() if k not in {"at", "review"}}:
            return
        self.records[key] = saved | {"at": int(time.time())}
        write_state(self.path, self.records)
        LOG.info("PR #%s %s head=%s base=%s: %s", key, state, head, base, reason)

    def review_state(self, number: int, state: str) -> None:
        record = self.records.get(str(number))
        if record is not None and record.get("review") != state:
            record["review"] = state
            write_state(self.path, self.records)
            LOG.info("PR #%s %s", number, state)

    def observe(self, pull: dict[str, Any], base: str, read: GitHub, live: bool) -> str:
        number, head = pull["number"], pull["head"]["sha"]
        if not eligible(pull):
            return "HELD"
        previous = self.records.get(str(number), {})
        same_scope = (head, base) == (previous.get("head"), previous.get("base"))
        if same_scope and previous["state"] in {"CURRENT", "UPDATED", "CONFLICT_NEEDS_REPAIR"}:
            return str(previous["state"])
        if self.tree.git("cat-file", "-t", head) != "commit":
            raise Blocked("BRANCH_RETRY: PR head is not a Git commit")
        if self.tree.merge_base(head, base) == base:
            updated = self.confirmed_update(previous, head, base)
            state = "UPDATED" if updated else "CURRENT"
            attempt = (
                {
                    "attempted_head": previous["head"],
                    "attempted_base": previous["base"],
                    "attempted_at": previous["at"],
                }
                if updated
                else {}
            )
            self.record(
                pull, base, state, "Ancestry verified. Reconcile review and merge gates.", **attempt
            )
            return state
        paths = self.tree.conflict_paths(base, head)
        if paths:
            reason = (
                f"Conflicts: {', '.join(map(repr, paths))}. PR author: fetch main, resolve only "
                f"the conflicts, run focused tests, push normally, then run "
                f"make pr-review-refresh PR={number}."
            )
            self.record(pull, base, "CONFLICT_NEEDS_REPAIR", reason)
            return "CONFLICT_NEEDS_REPAIR"
        if same_scope and (held := self.retry_hold(previous, live, pull["mergeable"])):
            return held
        if pull["mergeable"] is not True or not live:
            reason = (
                "Waiting for GitHub to confirm a clean update."
                if live
                else "Delivery is paused or in shadow mode."
            )
            self.record(pull, base, "BEHIND", reason)
            return "BEHIND"
        return self.queue(pull, base, read)

    @staticmethod
    def retry_hold(previous: dict[str, Any], live: bool, mergeable: bool | None) -> str:
        attempts = int(previous.get("attempts", 0))
        if attempts:
            delay = RETRY_SECONDS * 2 ** (attempts - 1)
            if attempts >= MAX_ATTEMPTS or not live or mergeable is not True:
                return str(previous["state"])
            if time.time() - previous["at"] < delay:
                return str(previous["state"])
        return ""

    def queue(self, pull: dict[str, Any], base: str, read: GitHub) -> str:
        head = pull["head"]["sha"]
        branch = pull["head"]["ref"]
        remote = read.get(f"/git/ref/heads/{quote(branch, safe='/')}")
        if (remote["ref"], remote["object"]["sha"]) != (f"refs/heads/{branch}", head):
            self.record(pull, base, "RETRY", "GitHub branch head moved. Reconcile the latest refs.")
            return "RETRY"
        try:
            hold = worktree_hold(self.primary, self.tree, branch, head)
        except (OSError, ValueError, subprocess.SubprocessError):
            hold = "Could not verify linked worktree state. Inspect local Git status."
        if hold:
            self.record(pull, base, "BLOCKED_BY_AGENT", hold)
            return "BLOCKED_BY_AGENT"
        previous = self.records.get(str(pull["number"]), {})
        if (head, base) != (previous.get("head"), previous.get("base")) or not previous.get(
            "attempts"
        ):
            self.record(
                pull, base, "UPDATE_QUEUED", "Waiting for a serialized GitHub branch update."
            )
        return "UPDATE_QUEUED"

    def confirmed_update(self, previous: dict[str, Any], head: str, base: str) -> bool:
        if not previous.get("attempts") or not previous.get("head"):
            return False
        old_head = str(previous["head"])
        try:
            self.tree.verify_integration_chain(old_head, head, base)
        except (Blocked, subprocess.SubprocessError):
            return False
        return head != old_head

    def update(self, pull: dict[str, Any], base: str, read: GitHub, write: GitHub) -> str:
        number, head = pull["number"], pull["head"]["sha"]
        with exclusive(self.directory / f"branch-{number}.lock") as acquired:
            if not acquired:
                return f"PR #{number}: branch reconciliation already holds the lock."
            current = read.get(f"/pulls/{number}")
            main = read.get(f"/git/ref/heads/{MAIN}")["object"]["sha"]
            if (current["head"]["sha"], main) != (head, base):
                return f"PR #{number}: refs moved before branch update. Reconcile again."
            if (
                current.get("auto_merge")
                or self.observe(current, base, read, True) != "UPDATE_QUEUED"
            ):
                return f"PR #{number}: branch update is no longer eligible."
            previous = self.records.get(str(number), {})
            same_scope = (head, base) == (previous.get("head"), previous.get("base"))
            attempts = int(previous.get("attempts", 0)) + 1 if same_scope else 1
            reason = (
                "Waiting for GitHub to incorporate main."
                if attempts < MAX_ATTEMPTS
                else "Final automatic attempt. Inspect GitHub branch permissions and update status."
            )
            self.record(current, base, "UPDATING", reason, attempts=attempts)
            try:
                write.write("PUT", f"/pulls/{number}/update-branch", {"expected_head_sha": head})
            except GitHubError as error:
                self.record(
                    current,
                    base,
                    "RETRY",
                    f"GitHub HTTP {error.status}. Inspect branch access, head and service logs."
                    + (
                        " Automatic attempts exhausted for these refs."
                        if attempts == MAX_ATTEMPTS
                        else ""
                    ),
                    attempts=attempts,
                )
                raise
            return f"Requested the branch update for PR #{number} at {head} against {base}."
