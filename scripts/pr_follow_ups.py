"""Synchronize GitHub obligations and reconcile verified release operations."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any

from scripts.pr_assessment import OWNER_ID, REPOSITORY
from scripts.pr_github import GitHub
from scripts.pr_policy import OwnerDecisions, decision, obligation_fingerprint

FOLLOW_UP = re.compile(r"<!-- matchforge-follow-up:v1 ([0-9a-f]{64}) -->\n")
BLOCKING = {"BEFORE_MERGE", "BEFORE_DEPLOYMENT"}
OPERATION_SUCCESS = {"COMPLETED", "NOT_REQUIRED"}
OPERATION_FAILURE = {"FAILED", "BLOCKED", "RETRY"}


def details(task: dict[str, Any]) -> str:
    headings = {
        "problem": "Problem",
        "evidence": "Evidence",
        "components": "Affected components",
        "prerequisites": "Prerequisites",
        "dependencies": "Dependencies",
        "implementation": "Implementation",
        "acceptance": "Acceptance criteria",
        "verification": "Verification",
        "deployment": "Deployment",
        "recovery": "Recovery",
        "completion_evidence": "Completion evidence required",
    }
    rows = []
    for key, label in headings.items():
        value = task[key]
        text = "\n".join(value) or "None recorded" if isinstance(value, list) else value
        rows.append(f"### {label}\n\n<pre>{html.escape(text)}</pre>")
    if task["severity"] == "CRITICAL":
        rows.append(
            "### Coding-agent prompt\n\n"
            "Implement the work described above in a dedicated MatchForge task worktree. "
            "Review the linked source PR and exact commit, verify the evidence and prerequisites, "
            "implement the acceptance criteria and run the verification steps. Follow the "
            "deployment and recovery requirements. Record actual results and completion evidence "
            "on this Issue. Preserve any owner approval and operating database requirements."
        )
    return "\n\n".join(rows)


def created_by(record: dict[str, Any], bot: str) -> bool:
    return bool(record["user"]["type"] == "Bot" and record["user"]["login"] == bot)


class Registry:
    def __init__(self, read: GitHub, write: GitHub, bot: str, approvals: OwnerDecisions) -> None:
        self.read = read
        self.write = write
        self.bot = bot
        self.approvals = approvals
        self._issues: dict[str, dict[str, Any]] | None = None
        self._comments: dict[int, list[dict[str, Any]]] = {}

    def issues(self) -> dict[str, dict[str, Any]]:
        if self._issues is None:
            self._issues = {}
            for issue in self.read.pages("/issues", state="all", creator=self.bot):
                match = FOLLOW_UP.match(issue["body"] or "")
                if not match or "pull_request" in issue or not created_by(issue, self.bot):
                    continue
                if match[1] in self._issues:
                    raise ValueError(f"Duplicate App-owned obligation {match[1]}")
                self._issues[match[1]] = issue
        return self._issues

    def comments(self, number: int) -> list[dict[str, Any]]:
        if number not in self._comments:
            self._comments[number] = list(self.read.pages(f"/issues/{number}/comments"))
        return self._comments[number]

    def note(self, number: int, comments: list[dict[str, Any]], marker: str, body: str) -> None:
        prefix = f"<!-- {marker} -->\n"
        if any(created_by(note, self.bot) and note["body"].startswith(prefix) for note in comments):
            return
        posted = self.write.write("POST", f"/issues/{number}/comments", {"body": prefix + body})
        comments.append(posted)

    def sync(self, task: dict[str, Any], pull: int, sha: str) -> int | None:
        fingerprint = obligation_fingerprint(task["key"])
        issues = self.issues()
        issue = issues.get(fingerprint)
        source = f"[PR #{pull}](https://github.com/{REPOSITORY}/pull/{pull}) at `{sha}`."
        summary = f"Severity **{task['severity']}** · Timing **{task['timing']}**\n\n" + source
        body = f"{summary}\n\n{details(task)}"
        if issue is None:
            issue = self.write.write(
                "POST",
                "/issues",
                {
                    "title": task["title"],
                    "body": f"<!-- matchforge-follow-up:v1 {fingerprint} -->\n{body}",
                },
            )
            issues[fingerprint] = issue
        number = int(issue["number"])
        comments = self.comments(number)
        self.note(number, comments, f"matchforge-source:{pull}:{sha}", body)
        if task["severity"] == "CRITICAL":
            # The App comment is the durable record that GitHub accepted the mention.
            self.note(
                number,
                comments,
                "matchforge-alert:CRITICAL" + (":BLOCKING" if task["timing"] in BLOCKING else ""),
                f"@sir-radar Critical delivery follow-up. {summary}",
            )
        completed = self.refresh_completion(issue, fingerprint, comments)
        if task["timing"] in BLOCKING and not completed:
            return number
        return None

    def refresh_completion(
        self, issue: dict[str, Any], fingerprint: str, comments: list[dict[str, Any]]
    ) -> bool:
        number = int(issue["number"])
        verified = any(
            created_by(note, self.bot)
            and note["body"].startswith("<!-- matchforge-operation-complete:")
            for note in comments
        )
        verified = verified or self.signed_completion(number, fingerprint, comments)
        desired = "closed" if verified else "open"
        if issue["state"] != desired:
            refreshed = self.write.write("PATCH", f"/issues/{number}", {"state": desired})
            issue.update(refreshed)
        return verified

    def signed_completion(
        self, number: int, fingerprint: str, comments: list[dict[str, Any]]
    ) -> bool:
        for note in comments:
            if note["user"]["id"] != OWNER_ID:
                continue
            lines = note["body"].strip().splitlines()
            if len(lines) < 3 or lines[0] != "<!-- matchforge-completion:v1 -->":
                continue
            reference = lines[1]
            if not re.fullmatch(r"https://[^\s<>]{1,595}", reference):
                continue
            message = decision("complete", str(number), f"{fingerprint}\n{reference}")
            if self.approvals.verify(message, "\n".join(lines[2:])):
                return True
        return False

    def blockers_for_pr(self, pull: int) -> list[int]:
        blockers = []
        for fingerprint, issue in self.issues().items():
            comments = self.comments(issue["number"])
            prefix = f"<!-- matchforge-source:{pull}:"
            recorded = any(
                created_by(note, self.bot)
                and note["body"].startswith(prefix)
                and any(
                    f"Timing **{timing}**" in note["body"].split("\n", 2)[1] for timing in BLOCKING
                )
                for note in comments
            )
            if recorded and not self.refresh_completion(issue, fingerprint, comments):
                blockers.append(issue["number"])
        return blockers

    def reconcile(self, state: dict[str, Any]) -> None:
        releases = {release["sha"]: release for release in state["releases"]}
        for key, operation in state.get("operations", {}).items():
            release = releases.get(operation["merge_sha"], {})
            progress = state.get("operation_progress", {}).get(key, {})
            if release.get("service_deployed_at") and progress.get("status") in (
                OPERATION_SUCCESS | OPERATION_FAILURE
            ):
                self.reconcile_operation(key, operation, progress)

    def reconcile_operation(
        self, key: str, operation: dict[str, Any], progress: dict[str, Any]
    ) -> None:
        fingerprint = obligation_fingerprint(key)
        status = progress["status"]
        pull = self.read.get(f"/pulls/{int(operation['source_pr'])}")
        if not pull["merged"] or pull["merge_commit_sha"] != operation["merge_sha"]:
            raise ValueError("Release operation origin does not match GitHub merge provenance")
        if status not in OPERATION_SUCCESS:
            self.report_release_gap(key, operation, progress, pull)
        issue = self.issues().get(fingerprint)
        if issue is None:
            return
        number = int(issue["number"])
        comments = self.comments(number)
        if status in OPERATION_SUCCESS and progress.get("completed_at"):
            if not self.matches_operation(comments, pull["number"], key, pull["head"]["sha"]):
                return
            self.note(
                number,
                comments,
                f"matchforge-operation-complete:{operation['merge_sha']}",
                f"Verified `{key}` on merge `{operation['merge_sha']}`. "
                f"Release checkpoint recorded completion at {progress['completed_at']}.",
            )
        self.refresh_completion(issue, fingerprint, comments)

    def matches_operation(
        self, comments: list[dict[str, Any]], pull: int, key: str, head: str
    ) -> bool:
        expected = f"<!-- matchforge-operation-source:{pull}:{head}:{key} -->\n"
        return any(
            created_by(note, self.bot) and note["body"].startswith(expected) for note in comments
        )

    def report_release_gap(
        self, key: str, operation: dict[str, Any], progress: dict[str, Any], pull: dict[str, Any]
    ) -> None:
        task = {
            "key": key,
            "title": f"Verify release operation {key}",
            "problem": f"Release agent reported {progress['status']} for operation {key}.",
            "evidence": [
                "Inspect the status and reason on the local release host.",
                f"Origin merge {operation['merge_sha']}",
            ],
            "components": ["MatchForge release agent"],
            "severity": "CRITICAL",
            "timing": "AFTER_DEPLOYMENT",
            "prerequisites": [
                "Inspect the existing operation checkpoint and governing owner decisions."
            ],
            "dependencies": [],
            "implementation": "Diagnose and recover the operation through the release agent.",
            "acceptance": "The registered operation reaches its verified completion milestone.",
            "verification": "Confirm the exact operation ID and origin merge in release state.",
            "deployment": "Use the existing release operation dispatcher and approved handler.",
            "recovery": "Follow the release rollback policy and preserve the operation checkpoint.",
            "completion_evidence": "Verified completion recorded by the release agent.",
            "operation_id": key,
        }
        self.sync_all([task], pull["number"], pull["head"]["sha"])
        issue = self.issues()[obligation_fingerprint(key)]
        number = int(issue["number"])
        self.note(
            number,
            self.comments(number),
            f"matchforge-operation-alert:{progress['status']}",
            f"@sir-radar Release operation `{key}` reported `{progress['status']}`.",
        )

    def sync_all(self, tasks: list[dict[str, Any]], pull: int, sha: str) -> list[int]:
        blockers = []
        for task in tasks:
            number = self.sync(task, pull, sha)
            if number is not None:
                blockers.append(number)
            if operation_id := task.get("operation_id"):
                if operation_id != task["key"]:
                    raise ValueError("An operational follow-up key must match its operation ID")
                issue = self.issues()[obligation_fingerprint(task["key"])]
                comments = self.comments(issue["number"])
                self.note(
                    issue["number"],
                    comments,
                    f"matchforge-operation-source:{pull}:{sha}:{operation_id}",
                    f"Tracked release operation `{operation_id}` for PR #{pull}.",
                )
        return blockers


def read_release_state(path: Path) -> dict[str, Any]:
    state = json.loads(path.read_text())
    if not isinstance(state, dict) or not isinstance(state.get("releases"), list):
        raise ValueError("Invalid release-agent state")
    return state
