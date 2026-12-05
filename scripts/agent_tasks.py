"""Concurrent agent delivery through GitHub task registrations and mother PRs.

Owner authorization AUTHORIZE_PERMANENT_CONCURRENT_AGENT_DELIVERY_V1; the policy
is docs/git-delivery.md, "Concurrent agents". GitHub is the only shared state:

- Each task is an open Issue labelled ``agent-task`` whose body holds a small
  key/value block (task, mode, status, branch, PR, integration branch, mother PR).
  Issue activity (edits and checkpoint comments) is the heartbeat.
- The active ``PRIMARY`` registration with the lowest Issue number owns delivery
  to ``main``. Issue numbers are assigned atomically, so simultaneous
  registrations resolve the same way for every agent. A primary registration
  without activity for ``STALE`` is marked abandoned (its branches and PRs stay).
- Every other task, or any task whose ownership is uncertain, runs in
  ``INTEGRATION`` mode: an ``integration/<issue>-<slug>`` branch with a draft
  mother PR (label ``mother-pr``). It is never promoted automatically.
- ``merge`` is the agents' merge path. A mother PR merges only after the owner
  adds the ``integration-authorized`` label after its latest commit.

Standard library and the GitHub CLI only; no service, database or worker.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

REPOSITORY = "sir-radar/match-forge"
MAIN = "main"
INTEGRATION_PREFIX = "integration/"
TASK_LABEL, MOTHER_LABEL, AUTH_LABEL = "agent-task", "mother-pr", "integration-authorized"
MARKER = "<!-- matchforge-agent-task:v1 -->"
FIELDS = ("task", "mode", "status", "branch", "pr", "integration_branch", "mother_pr")
PRIMARY, INTEGRATION = "PRIMARY", "INTEGRATION"
STALE = timedelta(hours=6)
CACHE = Path(".local/agent-task.json")


class Blocked(Exception):
    """Delivery cannot proceed safely; the message says what to do."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)  # noqa: UP017 - hooks run on system Python 3.10


def stamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:40] or "task"


def render(fields: dict[str, Any]) -> str:
    lines = [f"{key}: {fields.get(key) or '-'}" for key in FIELDS]
    return f"{MARKER}\n```\n" + "\n".join(lines) + "\n```\n"


def parse(body: str | None) -> dict[str, str] | None:
    if not body or MARKER not in body:
        return None
    found = dict(re.findall(r"^(\w+): (.*)$", body, re.MULTILINE))
    return {key: ("" if found.get(key, "-") == "-" else found[key]) for key in FIELDS}


def git(*args: str, cwd: Path | None = None, check: bool = True) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=False)
    if check and result.returncode:
        raise Blocked(f"git {' '.join(args[:2])} failed: {result.stderr.strip()[-300:]}")
    return result.stdout.strip()


class GitHub(Protocol):
    def issues(self) -> list[dict[str, Any]]: ...
    def issue(self, number: int) -> dict[str, Any]: ...
    def create_issue(self, title: str, body: str) -> dict[str, Any]: ...
    def edit_issue(
        self, number: int, body: str | None = None, state: str | None = None
    ) -> None: ...
    def comment(self, number: int, body: str) -> None: ...
    def pull(self, number: int) -> dict[str, Any]: ...
    def open_pulls(self, head: str) -> list[dict[str, Any]]: ...
    def create_pull(self, head: str, base: str, title: str, body: str, draft: bool) -> int: ...
    def labelled_at(self, number: int, label: str) -> datetime | None: ...
    def commit_date(self, sha: str) -> datetime: ...
    def merge(self, number: int, head: str, ready: bool) -> None: ...


class GitHubCLI:
    """The few GitHub calls the policy needs, through the local ``gh`` login."""

    def __init__(self, repository: str = REPOSITORY) -> None:
        self.repo = repository

    def gh(self, *args: str, body: Any = None) -> Any:
        payload = None if body is None else json.dumps(body)
        extra = ["--input", "-"] if payload is not None else []
        for attempt in range(3):
            try:
                out = subprocess.run(
                    ["gh", "api", *args, *extra],
                    input=payload,
                    text=True,
                    capture_output=True,
                    timeout=60,
                    check=True,
                ).stdout
                return json.loads(out) if out.strip() else None
            except (OSError, subprocess.SubprocessError) as error:
                if "--method" in args or attempt == 2:  # writes run once
                    raise Blocked(f"GitHub is unavailable: {error}") from error
                time.sleep(2 * (attempt + 1))
        raise AssertionError("unreachable")

    def issues(self) -> list[dict[str, Any]]:
        path = f"repos/{self.repo}/issues?labels={TASK_LABEL}&state=open&per_page=100"
        return [i for page in self.gh("--paginate", "--slurp", path) for i in page]

    def issue(self, number: int) -> dict[str, Any]:
        return dict(self.gh(f"repos/{self.repo}/issues/{number}"))

    def create_issue(self, title: str, body: str) -> dict[str, Any]:
        new = {"title": title, "body": body, "labels": [TASK_LABEL]}
        return dict(self.gh("--method", "POST", f"repos/{self.repo}/issues", body=new))

    def edit_issue(self, number: int, body: str | None = None, state: str | None = None) -> None:
        change = {k: v for k, v in {"body": body, "state": state}.items() if v is not None}
        self.gh("--method", "PATCH", f"repos/{self.repo}/issues/{number}", body=change)

    def comment(self, number: int, body: str) -> None:
        path = f"repos/{self.repo}/issues/{number}/comments"
        self.gh("--method", "POST", path, body={"body": body})

    def pull(self, number: int) -> dict[str, Any]:
        return dict(self.gh(f"repos/{self.repo}/pulls/{number}"))

    def open_pulls(self, head: str) -> list[dict[str, Any]]:
        owner = self.repo.split("/")[0]
        return list(self.gh(f"repos/{self.repo}/pulls?head={owner}:{head}&state=open"))

    def create_pull(self, head: str, base: str, title: str, body: str, draft: bool) -> int:
        new = {"head": head, "base": base, "title": title, "body": body, "draft": draft}
        number = int(self.gh("--method", "POST", f"repos/{self.repo}/pulls", body=new)["number"])
        if draft:
            path = f"repos/{self.repo}/issues/{number}/labels"
            self.gh("--method", "POST", path, body={"labels": [MOTHER_LABEL]})
        return number

    def labelled_at(self, number: int, label: str) -> datetime | None:
        path = f"repos/{self.repo}/issues/{number}/events?per_page=100"
        events = [e for page in self.gh("--paginate", "--slurp", path) for e in page]
        times = [
            stamp(e["created_at"])
            for e in events
            if e.get("event") == "labeled" and e.get("label", {}).get("name") == label
        ]
        return max(times, default=None)

    def commit_date(self, sha: str) -> datetime:
        commit = self.gh(f"repos/{self.repo}/commits/{sha}")
        return stamp(commit["commit"]["committer"]["date"])

    def merge(self, number: int, head: str, ready: bool) -> None:
        commands = [["gh", "pr", "ready", str(number), "--repo", self.repo]] if ready else []
        commands.append(
            ["gh", "pr", "merge", str(number), "--repo", self.repo, "--merge"]
            + ["--match-head-commit", head]
        )
        for command in commands:
            try:
                subprocess.run(command, capture_output=True, text=True, timeout=120, check=True)
            except (OSError, subprocess.SubprocessError) as error:
                raise Blocked(f"GitHub merge step failed: {error}") from error


@dataclass
class Registration:
    number: int
    fields: dict[str, str]

    @property
    def mode(self) -> str:
        return self.fields["mode"]

    @property
    def base(self) -> str:
        if self.mode == PRIMARY:
            return MAIN
        if not self.fields["integration_branch"]:
            raise Blocked(f"Task #{self.number} has no integration branch; rerun agent-start.")
        return self.fields["integration_branch"]


class Agent:
    def __init__(
        self,
        github: GitHub,
        cwd: Path,
        now: Any = utcnow,
        remote: str = "origin",
        settle: float = 3,
    ) -> None:
        self.github, self.cwd, self.now, self.remote = github, cwd, now, remote
        self.settle = settle  # second read confirms a race-free primary election

    # Registration ------------------------------------------------------------

    def registrations(self) -> list[tuple[dict[str, Any], dict[str, str]]]:
        found = []
        for issue in self.github.issues():
            fields = parse(issue.get("body"))
            if fields is not None and "pull_request" not in issue:
                found.append((issue, fields))
        return found

    def primary(self) -> int | None:
        """The lowest active PRIMARY registration; abandons stale ones on the way."""
        candidates = []
        for issue, fields in self.registrations():
            if fields["mode"] != PRIMARY or fields["status"] in ("DONE", "ABANDONED"):
                continue
            if self.now() - stamp(issue["updated_at"]) > STALE:
                self.abandon(issue["number"], fields)
                continue
            candidates.append(issue["number"])
        return min(candidates, default=None)

    def abandon(self, number: int, fields: dict[str, str]) -> None:
        fields = {**fields, "status": "ABANDONED"}
        self.github.comment(
            number,
            f"No activity for {STALE}; primary ownership released. Branches and PRs are kept; "
            "a later agent may resume this work from them.",
        )
        self.github.edit_issue(number, body=render(fields), state="closed")

    def remember(self, number: int) -> None:
        path = self.cwd / CACHE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"issue": number}) + "\n")

    def save(self, registration: Registration) -> None:
        self.github.edit_issue(registration.number, body=render(registration.fields))
        self.remember(registration.number)

    def current(self) -> Registration:
        number = os.environ.get("MATCHFORGE_AGENT_TASK")
        if not number and (self.cwd / CACHE).is_file():
            number = str(json.loads((self.cwd / CACHE).read_text())["issue"])
        if not number:
            raise Blocked("No task registration here; run make agent-start TASK=...")
        issue = self.github.issue(int(number))
        fields = parse(issue.get("body"))
        if fields is None or issue["state"] != "open":
            raise Blocked(f"Task #{number} is not an open registration; run make agent-start.")
        return Registration(int(number), fields)

    def start(self, task: str, integration: bool = False) -> Registration:
        """Register (or resume) this task and select its delivery mode."""
        try:
            registration = self.current()
        except Blocked:
            fields = {key: "" for key in FIELDS}
            fields.update(task=task, mode=INTEGRATION if integration else PRIMARY)
            fields["status"] = "ACTIVE"
            issue = self.github.create_issue(f"Agent task: {task}", render(fields))
            registration = Registration(int(issue["number"]), fields)
            self.remember(registration.number)  # a retry resumes instead of duplicating
        if registration.mode == PRIMARY:
            try:
                owner = self.primary()
                if owner == registration.number:
                    time.sleep(self.settle)
                    owner = self.primary()
            except Blocked:
                owner = None  # uncertain ownership falls back to integration
            if owner != registration.number:
                registration.fields["mode"] = INTEGRATION
                self.save(registration)  # record the demotion before any slow step
        if registration.mode == INTEGRATION:
            self.ensure_mother(registration)
        registration.fields["status"] = "ACTIVE"
        self.save(registration)
        return registration

    def ensure_mother(self, registration: Registration) -> None:
        fields = registration.fields
        branch = fields["integration_branch"] or (
            f"{INTEGRATION_PREFIX}{registration.number}-{slug(fields['task'])}"
        )
        if not git("ls-remote", self.remote, f"refs/heads/{branch}", cwd=self.cwd):
            git("fetch", "--quiet", self.remote, MAIN, cwd=self.cwd)
            base = git("rev-parse", "FETCH_HEAD", cwd=self.cwd)
            opening = git(
                "commit-tree", f"{base}^{{tree}}", "-p", base, "-m", f"Open {branch}", cwd=self.cwd
            )
            git("push", "--quiet", self.remote, f"{opening}:refs/heads/{branch}", cwd=self.cwd)
        fields["integration_branch"] = branch
        if not fields["mother_pr"]:
            pulls = self.github.open_pulls(branch)
            fields["mother_pr"] = str(
                pulls[0]["number"]
                if pulls
                else self.github.create_pull(
                    branch,
                    MAIN,
                    f"Mother PR: {fields['task']}",
                    f"Integration branch for task #{registration.number}. Child PRs merge "
                    "here. Merges into main only after the owner adds the "
                    f"`{AUTH_LABEL}` label (docs/git-delivery.md, Concurrent agents).",
                    True,
                )
            )

    def checkpoint(self, note: str, status: str = "", branch: str = "", pr: str = "") -> None:
        registration = self.current()
        for key, value in (("status", status), ("branch", branch), ("pr", pr)):
            if value:
                registration.fields[key] = value
        self.save(registration)
        if note:
            self.github.comment(registration.number, note)

    def done(self) -> None:
        registration = self.current()
        if registration.mode == INTEGRATION:
            registration.fields["status"] = "READY_FOR_INTEGRATION"
            self.save(registration)
            return
        registration.fields["status"] = "DONE"
        self.github.edit_issue(registration.number, render(registration.fields), "closed")
        (self.cwd / CACHE).unlink(missing_ok=True)

    # Merging -------------------------------------------------------------------

    def merge(self, number: int) -> list[str]:
        pull = self.github.pull(number)
        if pull["state"] != "open":
            raise Blocked(f"PR #{number} is {pull['state']}.")
        base, head_ref, head = pull["base"]["ref"], pull["head"]["ref"], pull["head"]["sha"]
        mother = base == MAIN and head_ref.startswith(INTEGRATION_PREFIX)
        if mother:
            labelled = self.github.labelled_at(number, AUTH_LABEL)
            names = {label["name"] for label in pull.get("labels", [])}
            if AUTH_LABEL not in names or labelled is None:
                raise Blocked(f"Mother PR #{number} needs the owner's `{AUTH_LABEL}` label.")
            if labelled < self.github.commit_date(head):
                raise Blocked(f"`{AUTH_LABEL}` predates {head[:12]}; ask the owner to re-add it.")
        else:
            registration = self.current()
            if registration.base != base:
                raise Blocked(
                    f"Task #{registration.number} is in {registration.mode} mode and delivers "
                    f"to {registration.base}, not {base}."
                )
            if base == MAIN and self.primary() != registration.number:
                raise Blocked("This task no longer owns primary delivery; retarget the PR.")
        git("fetch", "--quiet", self.remote, base, cwd=self.cwd)
        base_sha = git("rev-parse", "FETCH_HEAD", cwd=self.cwd)
        git("fetch", "--quiet", self.remote, f"refs/pull/{number}/head", cwd=self.cwd)
        if git("merge-base", head, base_sha, cwd=self.cwd) != base_sha:
            raise Blocked(f"Integrate the current {base} into PR #{number} first.")
        self.github.merge(number, head, ready=bool(mother and pull.get("draft")))
        return [
            f"Merged PR #{number} ({head_ref} at {head[:12]}) into {base}.",
            *self.clean(head_ref),
        ]

    def clean(self, branch: str) -> list[str]:
        """Post-merge cleanup of a merged child branch's clean worktree and branches."""
        if branch.startswith(INTEGRATION_PREFIX):
            return []
        report = []
        common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=self.cwd))
        primary = common.parent
        current = Path(git("rev-parse", "--show-toplevel", cwd=self.cwd)).resolve()
        for block in git("worktree", "list", "--porcelain", cwd=primary).split("\n\n"):
            fields = dict(line.split(" ", 1) for line in block.splitlines() if " " in line)
            path = Path(fields.get("worktree", "."))
            if fields.get("branch") != f"refs/heads/{branch}" or path.resolve() in (
                current,
                primary.resolve(),
            ):
                continue
            if git("status", "--porcelain", cwd=path):
                report.append(f"Kept {path}: uncommitted work.")
                continue
            git("worktree", "remove", str(path), cwd=primary)
            report.append(f"Removed worktree {path}.")
        listed = git("worktree", "list", "--porcelain", cwd=primary)
        if f"refs/heads/{branch}\n" not in listed + "\n" and git(
            "branch", "--list", branch, cwd=primary
        ):
            git("branch", "-D", branch, cwd=primary)
            report.append(f"Deleted local branch {branch}.")
        if git("ls-remote", self.remote, f"refs/heads/{branch}", cwd=primary):
            git("push", "--quiet", self.remote, "--delete", branch, cwd=primary, check=False)
            report.append(f"Deleted remote branch {branch}.")
        return report

    def status(self) -> str:
        primary = self.primary()
        lines = [f"Primary task: #{primary}" if primary else "Primary task: none"]
        for issue, fields in self.registrations():
            lines.append(
                f"#{issue['number']} {fields['mode']} {fields['status']} {fields['task']} "
                f"branch={fields['branch'] or '-'} pr={fields['pr'] or '-'} "
                f"mother={fields['mother_pr'] or '-'} active={issue['updated_at']}"
            )
        return "\n".join(lines)


# Claude Code guard (no network) ------------------------------------------------

CMD = r"(?:^|[;&|(]\s*|\$\(\s*)"  # a command position, not text inside another command
DENY = (
    (CMD + r"gh\s+pr\s+merge\b", "Merge with `make agent-merge PR=<n>`; it checks delivery mode."),
    (
        CMD + r"gh\s+pr\s+ready\b",
        "Mother PRs leave draft only through owner-authorized agent-merge.",
    ),
    (
        CMD + r"gh\s+api\b.*(/merge\b|enablePullRequestAutoMerge|mergePullRequest)",
        "Merge with `make agent-merge PR=<n>`.",
    ),
    (
        CMD + rf"gh\s+.*(--add-label\s+\S*{AUTH_LABEL}|/labels\b.*{AUTH_LABEL})",
        f"Only the owner adds the `{AUTH_LABEL}` label.",
    ),
)


def guard(command: str) -> str | None:
    for pattern, reason in DENY:
        if re.search(pattern, command, re.MULTILINE):
            return reason
    return None


def hook(payload: dict[str, Any]) -> dict[str, Any] | None:
    event = payload.get("hook_event_name")
    if event == "SessionStart":
        text = (
            "MatchForge concurrent delivery: before implementing, run "
            '`make agent-status` and `make agent-start TASK="<task>"`; follow the mode it '
            "prints (PRIMARY targets main, INTEGRATION targets your integration branch). "
            "Merge with `make agent-merge PR=<n>`."
        )
        return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}
    if event == "PreToolUse" and payload.get("tool_name") == "Bash":
        reason = guard(str((payload.get("tool_input") or {}).get("command", "")))
        if reason:
            decision = {"permissionDecision": "deny", "permissionDecisionReason": reason}
            return {"hookSpecificOutput": {"hookEventName": event, **decision}}
    return None


def run(agent: Agent, args: argparse.Namespace) -> str:
    if args.action == "start":
        registration = agent.start(args.task, args.integration)
        text = f"Task #{registration.number}: {registration.mode}; PR base {registration.base}."
        if registration.mode == INTEGRATION:
            text += (
                f"\nMother PR #{registration.fields['mother_pr']} (draft, owner-authorized only)."
            )
        return text
    if args.action == "status":
        return agent.status()
    if args.action == "base":
        return agent.current().base
    if args.action == "done":
        agent.done()
        return "Task registration updated."
    if args.action == "checkpoint":
        agent.checkpoint(args.note, args.status, args.branch, args.pr)
        return "Checkpoint recorded."
    return "\n".join(agent.merge(args.number))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    started = commands.add_parser("start")
    started.add_argument("--task", required=True)
    started.add_argument("--integration", action="store_true")
    for name in ("status", "base", "done", "hook"):
        commands.add_parser(name)
    checked = commands.add_parser("checkpoint")
    checked.add_argument("note", nargs="?", default="")
    checked.add_argument("--status", default="")
    checked.add_argument("--branch", default="")
    checked.add_argument("--pr", default="")
    merged = commands.add_parser("merge")
    merged.add_argument("number", type=int)
    args = parser.parse_args(argv)
    if args.action == "hook":
        output = hook(json.loads(sys.stdin.read() or "{}"))
        if output:
            print(json.dumps(output))
        return 0
    agent = Agent(GitHubCLI(), Path(git("rev-parse", "--show-toplevel")))
    try:
        print(run(agent, args))
    except Blocked as error:
        print(f"Delivery paused: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
