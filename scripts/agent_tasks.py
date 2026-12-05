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
- A task becomes ``INTEGRATION`` only when GitHub confirms another active
  primary owner (or when started with ``--integration``). Every PR it opens into
  ``main`` starts as a draft. A standalone task is promoted to ``PRIMARY`` at
  delivery (``merge``) when no other primary is active and its election confirms
  it, then merges like any primary PR; otherwise the owner's
  ``integration-authorized`` label merges it. Its shape follows its scope:
  ``SINGLE`` and ``UNKNOWN`` deliver one standalone draft PR into ``main``;
  ``MULTI`` uses an ``integration/<issue>-<slug>`` branch with a draft mother PR
  (label ``mother-pr``) and child PRs. A second PR expands a standalone task into
  a mother PR (the first PR becomes its first child); an empty mother PR
  consolidates back to one standalone PR.
- Network failures, timeouts, rate limits and inconclusive answers are retried
  with bounded exponential backoff and jitter. If ownership is still unknown the
  task is ``PENDING``: local work may continue, nothing is delivered, and every
  later agent command (start, base, checkpoint, merge, PR delivery) rechecks.
- ``merge`` is the agents' merge path. A mother PR merges only after the owner
  adds the ``integration-authorized`` label after its latest commit. ``ready``
  marks a task's own verified standalone PR (exact head contains ``main``, no
  failing hosted check, signed local CI evidence for it) ready for review;
  mother PRs leave draft only through the owner.
- Fair turns: ``ready`` queues a verified standalone task (``VERIFIED``). Newer
  registrations yield to queued tasks, the queue never preempts a holder, and a
  queue entry idle for ``STALE`` loses its priority.
- Adoption: the current primary task may merge (``merge --programme``) a
  standalone INTEGRATION PR that this clone registered earlier for the same
  programme, once that registration is ``READY_FOR_INTEGRATION`` or stale, no
  other registration claims it, and its exact integrated head is verified. The
  owner's label is still required for mother PRs, and PRs declaring MANUAL or
  APPROVAL_REQUIRED release operations are never adopted.

Standard library and the GitHub CLI only; no service, database or worker.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol, TypeVar

REPOSITORY = "sir-radar/match-forge"
MAIN = "main"
INTEGRATION_PREFIX = "integration/"
TASK_LABEL, MOTHER_LABEL, AUTH_LABEL = "agent-task", "mother-pr", "integration-authorized"
MARKER = "<!-- matchforge-agent-task:v1 -->"
FIELDS = (
    "task",
    "mode",
    "scope",
    "status",
    "branch",
    "pr",
    "integration_branch",
    "mother_pr",
    "nonce",
)
PRIMARY, INTEGRATION = "PRIMARY", "INTEGRATION"
STARTING = "STARTING"  # registered, election not yet settled: not a holder
VERIFIED = "VERIFIED"  # a standalone task whose verified PR waits for the next primary turn
SINGLE, MULTI, UNKNOWN = "SINGLE", "MULTI", "UNKNOWN"
SCOPES = (SINGLE, MULTI, UNKNOWN)
STALE = timedelta(hours=6)
CACHE = Path(".local/agent-task.json")
OPERATIONS = "infrastructure/release/operations/"
PROTECTED_OPERATIONS = ("MANUAL", "APPROVAL_REQUIRED")  # owner-approved release steps
PASSED = ("success", "neutral", "skipped")
VERDICTS = ("success", "reused", "failure")  # local CI jobs that ran (or were reused)
DEPENDS = re.compile(r"\b(?:depends on|requires|after)\s+#(\d+)", re.IGNORECASE)
ATTEMPTS, BACKOFF, BACKOFF_CAP = 5, 1.0, 16.0  # at most about 15 s of waiting per call
TRANSIENT = re.compile(
    r"HTTP (?:5\d\d|429)|rate limit|abuse detection|timed? ?out|connection (?:refused|reset)"
    r"|could not resolve|couldn't connect|failed to connect|unable to access|unreachable"
    r"|tls handshake|\bEOF\b|no such host|temporary failure|bad gateway|service unavailable",
    re.IGNORECASE,
)
T = TypeVar("T")


class Blocked(Exception):
    """Delivery cannot proceed safely; the message says what to do."""


class Unavailable(Blocked):
    """GitHub did not answer (network, timeout, rate limit, server error). Says nothing
    about ownership."""


class Inconclusive(Unavailable):
    """GitHub answered, but not enough to decide (incomplete or not yet consistent)."""


class NotRegistered(Blocked):
    """No open registration belongs to this checkout."""


def delay(attempt: int) -> float:
    """Exponential backoff with jitter: half the step is fixed, half random."""
    step = min(BACKOFF_CAP, BACKOFF * float(2**attempt))
    return step / 2 + random.uniform(0, step / 2)


def retrying(  # noqa: UP047 - hooks run on system Python 3.10
    call: Callable[[], T],
    pause: Callable[[float], None],
    attempts: int = ATTEMPTS,
    kinds: tuple[type[Exception], ...] = (Unavailable,),
) -> T:
    for attempt in range(attempts):
        try:
            return call()
        except kinds:
            if attempt == attempts - 1:
                raise
            pause(delay(attempt))
    raise AssertionError("unreachable")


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
        detail = result.stderr.strip()[-300:]
        kind = Unavailable if TRANSIENT.search(detail) else Blocked
        raise kind(f"git {' '.join(args[:2])} failed: {detail}")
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
    def add_label(self, number: int, label: str) -> None: ...
    def pulls_into(self, base: str) -> list[dict[str, Any]]: ...
    def retarget(self, number: int, base: str) -> None: ...
    def close_pull(self, number: int) -> None: ...
    def to_draft(self, number: int) -> None: ...
    def labelled_at(self, number: int, label: str) -> datetime | None: ...
    def commit_date(self, sha: str) -> datetime: ...
    def checks(self, sha: str) -> list[tuple[str, str]]: ...
    def ready_for_review(self, number: int) -> None: ...
    def merge(self, number: int, head: str, ready: bool) -> None: ...


class GitHubCLI:
    """The few GitHub calls the policy needs, through the local ``gh`` login."""

    def __init__(
        self,
        repository: str = REPOSITORY,
        runner: Callable[..., Any] = subprocess.run,
        pause: Callable[[float], None] = time.sleep,
    ) -> None:
        self.repo, self.runner, self.pause = repository, runner, pause

    def gh(self, *args: str, body: Any = None, idempotent: bool = False) -> Any:
        """One API call. Transient failures of reads and idempotent writes are retried;
        a POST runs once (callers deduplicate), and client errors are never retried."""
        payload = None if body is None else json.dumps(body)
        extra = ["--input", "-"] if payload is not None else []
        method = args[args.index("--method") + 1] if "--method" in args else "GET"

        def call() -> Any:
            try:
                out = self.runner(
                    ["gh", "api", *args, *extra],
                    input=payload,
                    text=True,
                    capture_output=True,
                    timeout=60,
                    check=True,
                ).stdout
            except subprocess.CalledProcessError as error:
                detail = (error.stderr or "").strip()[-300:] or f"exit {error.returncode}"
                if TRANSIENT.search(detail):
                    raise Unavailable(f"GitHub is unavailable: {detail}") from error
                raise Blocked(f"GitHub refused {method} {args[-1]}: {detail}") from error
            except FileNotFoundError as error:
                raise Blocked("The GitHub CLI (gh) is not installed.") from error
            except (OSError, subprocess.SubprocessError) as error:
                raise Unavailable(f"GitHub is unavailable: {error}") from error
            try:
                return json.loads(out) if out.strip() else None
            except json.JSONDecodeError as error:
                raise Inconclusive("GitHub returned an incomplete response.") from error

        once = method == "POST" and not idempotent
        return retrying(call, self.pause, 1 if once else ATTEMPTS)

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
        return int(self.gh("--method", "POST", f"repos/{self.repo}/pulls", body=new)["number"])

    def add_label(self, number: int, label: str) -> None:
        path = f"repos/{self.repo}/issues/{number}/labels"
        self.gh("--method", "POST", path, body={"labels": [label]}, idempotent=True)

    def pulls_into(self, base: str) -> list[dict[str, Any]]:
        return list(self.gh(f"repos/{self.repo}/pulls?base={base}&state=open&per_page=100"))

    def retarget(self, number: int, base: str) -> None:
        self.gh("--method", "PATCH", f"repos/{self.repo}/pulls/{number}", body={"base": base})

    def close_pull(self, number: int) -> None:
        path = f"repos/{self.repo}/pulls/{number}"
        self.gh("--method", "PATCH", path, body={"state": "closed"})

    def to_draft(self, number: int) -> None:
        command = ["gh", "pr", "ready", str(number), "--repo", self.repo, "--undo"]
        try:
            subprocess.run(command, capture_output=True, text=True, timeout=120, check=True)
        except (OSError, subprocess.SubprocessError) as error:
            raise Unavailable(f"Could not return PR #{number} to draft: {error}") from error

    def ready_for_review(self, number: int) -> None:
        command = ["gh", "pr", "ready", str(number), "--repo", self.repo]
        try:
            subprocess.run(command, capture_output=True, text=True, timeout=120, check=True)
        except (OSError, subprocess.SubprocessError) as error:
            raise Unavailable(f"Could not mark PR #{number} ready: {error}") from error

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

    def checks(self, sha: str) -> list[tuple[str, str]]:
        """(name, conclusion or status) of every check run and status on ``sha``."""
        path = f"repos/{self.repo}/commits/{sha}"
        runs = [
            run
            for page in self.gh("--paginate", "--slurp", f"{path}/check-runs?per_page=100")
            for run in page["check_runs"]
        ]
        found = [(r["name"], r.get("conclusion") or r["status"]) for r in runs]
        statuses = self.gh(f"{path}/status").get("statuses", [])
        return found + [(s["context"], s["state"]) for s in statuses]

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
    number: int  # 0 while the registration Issue is not yet confirmed
    fields: dict[str, str]
    pending: str = ""  # why ownership is unconfirmed; empty once confirmed

    @property
    def mode(self) -> str:
        return self.fields["mode"]

    @property
    def standalone(self) -> bool:
        """An integration task delivering one draft PR straight into main."""
        return (
            self.mode == INTEGRATION
            and not self.fields["integration_branch"]
            and self.fields["scope"] != MULTI
        )

    @property
    def base(self) -> str:
        if self.pending:
            raise Unavailable(
                f"Delivery pending, ownership unconfirmed: {self.pending} Work locally; the next "
                "agent command (agent-start, agent-base, agent-checkpoint, PR delivery) rechecks."
            )
        if self.mode == PRIMARY or self.standalone:
            return MAIN
        if not self.fields["integration_branch"]:
            raise Blocked(f"Task #{self.number} has no integration branch; rerun agent-start.")
        return self.fields["integration_branch"]


def blank(task: str, mode: str, nonce: str = "", scope: str = UNKNOWN) -> dict[str, str]:
    fields = {key: "" for key in FIELDS}
    fields.update(task=task, mode=mode, scope=scope, status=STARTING, nonce=nonce)
    return fields


class Agent:
    def __init__(
        self,
        github: GitHub,
        cwd: Path,
        now: Any = utcnow,
        remote: str = "origin",
        settle: float = 3,
        pause: Callable[[float], None] = time.sleep,
    ) -> None:
        self.github, self.cwd, self.now, self.remote = github, cwd, now, remote
        self.settle = settle  # second read confirms a race-free primary election
        self.pause = pause  # backoff between inconclusive reads

    # Local state ---------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        number = os.environ.get("MATCHFORGE_AGENT_TASK")
        if number:
            return {"issue": int(number)}
        path = self.cwd / CACHE
        return dict(json.loads(path.read_text())) if path.is_file() else {}

    def remember(self, **change: Any) -> None:
        """Merge ``change`` into .local/agent-task.json; empty values are dropped."""
        path = self.cwd / CACHE
        saved = json.loads(path.read_text()) if path.is_file() else {}
        merged = {key: value for key, value in {**saved, **change}.items() if value}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(merged, sort_keys=True) + "\n")

    def forget(self) -> None:
        (self.cwd / CACHE).unlink(missing_ok=True)

    # Registration ------------------------------------------------------------

    def registrations(self) -> list[tuple[dict[str, Any], dict[str, str]]]:
        found = []
        for issue in self.github.issues():
            fields = parse(issue.get("body"))
            if fields is not None and "pull_request" not in issue:
                found.append((issue, fields))
        return found

    def active_primaries(self) -> list[int]:
        """Active PRIMARY registrations; abandons stale ones on the way."""
        candidates = []
        for issue, fields in self.registrations():
            if fields["mode"] != PRIMARY or fields["status"] in ("DONE", "ABANDONED"):
                continue
            if self.now() - stamp(issue["updated_at"]) > STALE:
                self.abandon(issue["number"], fields)
                continue
            candidates.append(issue["number"])
        return candidates

    def holders(self) -> list[int]:
        """Primary registrations whose election settled. A registration still starting
        does not hold the turn; the election that follows decides between them."""
        active = set(self.active_primaries())
        return [
            issue["number"]
            for issue, fields in self.registrations()
            if issue["number"] in active and fields["status"] != STARTING
        ]

    def primary(self) -> int | None:
        return min(self.active_primaries(), default=None)

    def waiting(self, before: int) -> list[int]:
        """Verified standalone tasks registered before ``before`` and queued for the next
        primary turn (``agent-ready`` sets ``VERIFIED``). They never preempt a holder, but
        a newer task yields to them; a queue entry idle for ``STALE`` loses its turn."""
        return [
            issue["number"]
            for issue, fields in self.registrations()
            if issue["number"] < before
            and fields["mode"] == INTEGRATION
            and fields["status"] == VERIFIED
            and fields["pr"]
            and not fields["integration_branch"]
            and fields["scope"] != MULTI
            and self.now() - stamp(issue["updated_at"]) <= STALE
        ]

    def owner_for(self, number: int) -> int:
        """The primary owner as seen with registration ``number`` in the list. A list
        without it is not yet consistent, so it decides nothing."""
        active = self.active_primaries()
        if number not in active:
            raise Inconclusive(f"GitHub's task list does not show #{number} yet.")
        return min(active)

    def elect(self, number: int) -> int:
        owner = retrying(lambda: self.owner_for(number), self.pause, kinds=(Inconclusive,))
        if owner == number and self.settle:
            time.sleep(self.settle)
            owner = retrying(lambda: self.owner_for(number), self.pause, kinds=(Inconclusive,))
        return owner

    def abandon(self, number: int, fields: dict[str, str]) -> None:
        fields = {**fields, "status": "ABANDONED"}
        self.github.comment(
            number,
            f"No activity for {STALE}; primary ownership released. Branches and PRs are kept; "
            "a later agent may resume this work from them.",
        )
        self.github.edit_issue(number, body=render(fields), state="closed")

    def save(self, registration: Registration) -> None:
        self.github.edit_issue(registration.number, body=render(registration.fields))
        self.remember(issue=registration.number)

    def fetch(self, number: int) -> Registration:
        issue = self.github.issue(number)
        fields = parse(issue.get("body"))
        if fields is None or issue["state"] != "open":
            raise NotRegistered(
                f"Task #{number} is not an open registration; run make agent-start."
            )
        return Registration(number, fields)

    def current(self) -> Registration:
        """This checkout's registration. A pending one is rechecked first, so any agent
        command completes an interrupted start once GitHub answers."""
        state = self.state()
        if state.get("pending") or not state.get("issue"):
            if not state.get("task"):
                raise NotRegistered("No task registration here; run make agent-start TASK=...")
            return self.start(
                state["task"], bool(state.get("integration")), state.get("scope", UNKNOWN)
            )
        return self.fetch(int(state["issue"]))

    def confirmed(self) -> Registration:
        registration = self.current()
        if registration.pending:
            raise Unavailable(f"Ownership unconfirmed: {registration.pending} Nothing recorded.")
        return registration

    def defer(self, registration: Registration, error: Exception) -> Registration:
        """Keep the task local and pending; GitHub's record is left as it was."""
        registration.pending = str(error)
        self.remember(
            issue=registration.number,
            task=registration.fields["task"],
            pending=registration.pending,
        )
        return registration

    def register(self, task: str, integration: bool, scope: str = UNKNOWN) -> Registration:
        """Create the registration Issue at most once. The nonce is stored before the
        POST, so a lost response is found again instead of duplicated."""
        state = self.state()
        retry, nonce = bool(state.get("nonce")), state.get("nonce") or uuid.uuid4().hex
        mode = INTEGRATION if integration else PRIMARY
        fields = blank(task, mode, nonce, scope)
        self.remember(
            task=task, integration=integration, scope=scope, nonce=nonce, pending="not registered"
        )

        def find() -> dict[str, Any] | None:
            return next((i for i, f in self.registrations() if f["nonce"] == nonce), None)

        issue: dict[str, Any] | None = None
        try:
            issue = (find() if retry else None) or self.github.create_issue(
                f"Agent task: {task}", render(fields)
            )
        except Unavailable as error:
            try:
                issue = find()
            except Unavailable:
                issue = None
            if issue is None:
                return self.defer(Registration(0, fields), error)
        registration = Registration(int(issue["number"]), parse(issue.get("body")) or fields)
        self.remember(issue=registration.number, nonce="")
        return registration

    def start(self, task: str, integration: bool = False, scope: str = UNKNOWN) -> Registration:
        """Register (or resume) this task and select its delivery mode. INTEGRATION
        needs a confirmed other primary owner; anything uncertain stays PENDING."""
        state = self.state()
        task = state.get("task") or task
        integration = integration or bool(state.get("integration"))
        scope = state.get("scope") or scope
        registration = None
        if state.get("issue"):
            try:
                registration = self.fetch(int(state["issue"]))
            except NotRegistered:
                self.forget()  # closed or abandoned: register anew
            except Unavailable as error:
                cached = Registration(int(state["issue"]), blank(task, PRIMARY))
                return self.defer(cached, error)
        if registration is None:
            registration = self.register(task, integration, scope)
            if registration.pending:
                return registration
        try:
            self.select_mode(registration)
        except Blocked as error:
            if registration.mode == PRIMARY or isinstance(error, Unavailable):
                return self.defer(registration, error)
            raise
        self.remember(
            issue=registration.number,
            task=registration.fields["task"],
            integration=registration.mode == INTEGRATION,
            pending="",
            base=registration.base,
        )
        return registration

    def select_mode(self, registration: Registration) -> None:
        """Any failure before a confirmed answer leaves GitHub's record unchanged."""
        if registration.mode == PRIMARY and (
            self.elect(registration.number) != registration.number
            or self.waiting(registration.number)  # older verified tasks take the next turn
        ):
            registration.fields["mode"] = INTEGRATION  # another owner is confirmed
            self.save(registration)  # record the demotion before any slow step
        if registration.mode == INTEGRATION and registration.fields["scope"] == MULTI:
            self.ensure_mother(registration)  # SINGLE and UNKNOWN defer the mother PR
            self.adopt(registration)
        if registration.fields["status"] != VERIFIED:  # a resumed queued task keeps its turn
            registration.fields["status"] = "ACTIVE"
        self.save(registration)

    # Scope -------------------------------------------------------------------

    def delivery_target(self, branch: str) -> tuple[str, bool]:
        """PR base and draft flag for delivering ``branch``. A standalone task that
        already has another open PR needs a second one, so it expands first."""
        registration = self.confirmed()
        fields = registration.fields
        unfinished = not (fields["integration_branch"] and fields["mother_pr"])
        if registration.mode == INTEGRATION and fields["scope"] == MULTI and unfinished:
            self.set_scope(MULTI, registration)  # complete an interrupted expansion
        second = registration.standalone and fields["pr"] and fields["branch"] not in ("", branch)
        if second and self.github.pull(int(fields["pr"]))["state"] == "open":
            self.set_scope(MULTI, registration)
        if registration.standalone and fields["branch"] != branch:
            fields["branch"], fields["pr"] = branch, ""
            self.save(registration)
        return registration.base, registration.standalone

    def set_scope(self, scope: str, registration: Registration | None = None) -> str:
        """Record a scope change; expansion and consolidation are idempotent, so an
        interrupted change completes when rerun."""
        registration = registration or self.confirmed()
        fields = registration.fields
        if registration.mode == PRIMARY:
            fields["scope"] = scope
            self.save(registration)
            return f"Task #{registration.number} is PRIMARY; scope {scope} changes nothing."
        if scope == MULTI:
            fields["scope"] = MULTI
            self.save(registration)  # first, so an interrupted expansion resumes
            self.ensure_mother(registration)
            self.adopt(registration)
            self.save(registration)
            return (
                f"Task #{registration.number}: mother PR #{fields['mother_pr']} on "
                f"{fields['integration_branch']}; open child PRs against it."
            )
        if fields["integration_branch"]:
            return self.consolidate(registration, scope)
        fields["scope"] = scope
        self.save(registration)
        return f"Task #{registration.number}: one standalone draft PR into main."

    def adopt(self, registration: Registration) -> None:
        """The standalone PR becomes the first child of the mother PR, keeping its
        commits, reviews and conversation."""
        fields = registration.fields
        if not fields["pr"]:
            return
        pull = self.github.pull(int(fields["pr"]))
        if pull["state"] == "open" and pull["base"]["ref"] == MAIN:
            self.github.retarget(int(fields["pr"]), fields["integration_branch"])
            self.github.comment(
                int(fields["pr"]),
                f"Task #{registration.number} needs more than one PR; this PR is now a child "
                f"of mother PR #{fields['mother_pr']} ({fields['integration_branch']}).",
            )

    def consolidate(self, registration: Registration, scope: str) -> str:
        """Fold an unused mother PR back into one standalone draft PR into main."""
        fields = registration.fields
        branch, mother = fields["integration_branch"], fields["mother_pr"]
        if git("ls-remote", self.remote, f"refs/heads/{branch}", cwd=self.cwd):
            git("fetch", "--quiet", self.remote, MAIN, cwd=self.cwd)
            main = git("rev-parse", "FETCH_HEAD", cwd=self.cwd)
            git("fetch", "--quiet", self.remote, branch, cwd=self.cwd)
            tip = git("rev-parse", "FETCH_HEAD", cwd=self.cwd)
            fork = git("merge-base", main, tip, cwd=self.cwd)
            if git("diff", "--name-only", fork, tip, cwd=self.cwd):
                return (
                    f"Mother PR #{mother} already carries merged work, so it is this task's "
                    "single delivery PR; open no further child PRs."
                )
            children = self.github.pulls_into(branch)
            if len(children) > 1:
                raise Blocked(f"{len(children)} child PRs are open against {branch}.")
            for child in children:  # retarget before the base branch disappears
                self.github.retarget(int(child["number"]), MAIN)
                if not child.get("draft"):
                    self.github.to_draft(int(child["number"]))
                fields["pr"], fields["branch"] = str(child["number"]), child["head"]["ref"]
                self.save(registration)  # a rerun no longer finds it against the branch
            if mother:
                self.github.close_pull(int(mother))
            git("push", "--quiet", self.remote, "--delete", branch, cwd=self.cwd)
        elif mother:
            self.github.close_pull(int(mother))
        fields.update(integration_branch="", mother_pr="", scope=scope)
        self.save(registration)
        return f"Task #{registration.number}: consolidated into one standalone draft PR into main."

    def ensure_mother(self, registration: Registration) -> None:
        """Idempotent: an existing branch, PR and label are reused after a retry."""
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
        if fields["mother_pr"]:
            return
        pulls = self.github.open_pulls(branch)
        if pulls:
            number = int(pulls[0]["number"])
            labelled = {label["name"] for label in pulls[0].get("labels", [])}
        else:
            number = self.github.create_pull(
                branch,
                MAIN,
                f"Mother PR: {fields['task']}",
                f"Integration branch for task #{registration.number}. Child PRs merge "
                "here. Merges into main only after the owner adds the "
                f"`{AUTH_LABEL}` label (docs/git-delivery.md, Concurrent agents).",
                True,
            )
            labelled = set()
        if MOTHER_LABEL not in labelled:
            self.github.add_label(number, MOTHER_LABEL)
        fields["mother_pr"] = str(number)

    def checkpoint(self, note: str, status: str = "", branch: str = "", pr: str = "") -> None:
        registration = self.confirmed()
        for key, value in (("status", status), ("branch", branch), ("pr", pr)):
            if value:
                registration.fields[key] = value
        self.save(registration)
        if note:
            self.github.comment(registration.number, note)

    def done(self) -> None:
        registration = self.confirmed()
        if registration.mode == INTEGRATION:
            if registration.fields["status"] != VERIFIED:  # keep a verified task's turn
                registration.fields["status"] = "READY_FOR_INTEGRATION"
                self.save(registration)
            return
        registration.fields["status"] = "DONE"
        self.github.edit_issue(registration.number, render(registration.fields), "closed")
        self.forget()

    # Merging -------------------------------------------------------------------

    def revalidate(self, registration: Registration) -> None:
        """Primary ownership, read fresh immediately before a merge into main."""
        try:
            fresh = self.fetch(registration.number)
            if fresh.mode != PRIMARY:
                raise Blocked(f"Task #{registration.number} is now {fresh.mode}.")
            owner = retrying(
                lambda: self.owner_for(registration.number), self.pause, kinds=(Inconclusive,)
            )
        except Unavailable as error:
            raise Unavailable(
                f"Merge paused; primary ownership could not be revalidated ({error}). "
                "Nothing was merged; rerun make agent-merge when GitHub answers."
            ) from error
        except NotRegistered as error:
            raise Blocked(f"This task no longer owns primary delivery: {error}") from error
        if owner != registration.number:
            raise Blocked("This task no longer owns primary delivery; retarget the PR.")

    def authorized(self, number: int, pull: dict[str, Any], head: str) -> None:
        """The owner's label, added after the exact head's commit."""
        labelled = self.github.labelled_at(number, AUTH_LABEL)
        names = {label["name"] for label in pull.get("labels", [])}
        if AUTH_LABEL not in names or labelled is None:
            raise Blocked(f"PR #{number} needs the owner's `{AUTH_LABEL}` label.")
        if labelled < self.github.commit_date(head):
            raise Blocked(f"`{AUTH_LABEL}` predates {head[:12]}; ask the owner to re-add it.")

    def merge(self, number: int, programme: str = "") -> list[str]:
        pull = self.github.pull(number)
        if pull["state"] != "open":
            raise Blocked(f"PR #{number} is {pull['state']}.")
        base, head_ref, head = pull["base"]["ref"], pull["head"]["ref"], pull["head"]["sha"]
        mother = base == MAIN and head_ref.startswith(INTEGRATION_PREFIX)
        registration, owner_gated, claimant = None, mother, None
        if not mother:
            registration = self.current()
            owner_gated, claimant = self.route(registration, number, base, programme)
        if owner_gated:
            self.authorized(number, pull, head)
        git("fetch", "--quiet", self.remote, base, cwd=self.cwd)
        base_sha = git("rev-parse", "FETCH_HEAD", cwd=self.cwd)
        git("fetch", "--quiet", self.remote, f"refs/pull/{number}/head", cwd=self.cwd)
        if git("merge-base", head, base_sha, cwd=self.cwd) != base_sha:
            raise Blocked(f"Integrate the current {base} into PR #{number} first.")
        verification = ""
        if registration is not None and claimant is not None:
            pulled = {**pull, "number": number}
            verification = self.adoptable(registration, claimant, pulled, base_sha, programme)
        if registration is not None and base == MAIN and not owner_gated:
            self.revalidate(registration)
            if claimant is not None:
                self.unchanged(registration, claimant, number, head)
        own = registration is not None and registration.fields["pr"] == str(number)
        ready = owner_gated or base != MAIN or claimant is not None or own
        self.github.merge(number, head, ready=bool(pull.get("draft")) and ready)
        report = [f"Merged PR #{number} ({head_ref} at {head[:12]}) into {base}."]
        if registration is not None and claimant is not None:
            report.append(self.record_adoption(registration, claimant, number, head))
            report.append(verification)
        return [*report, *self.clean(head_ref)]

    def route(
        self, registration: Registration, number: int, base: str, programme: str
    ) -> tuple[bool, Registration | None]:
        """(owner label required, INTEGRATION task being adopted) for a non-mother PR."""
        if registration.base != base:
            raise Blocked(
                f"Task #{registration.number} is in {registration.mode} mode and delivers "
                f"to {registration.base}, not {base}."
            )
        if base != MAIN:
            return False, None
        if registration.mode != PRIMARY:
            if registration.fields["pr"] != str(number):
                raise Blocked(f"PR #{number} is not task #{registration.number}'s standalone PR.")
            # A standalone task delivers normally once it safely holds primary ownership;
            # otherwise (and always for a mother PR) the owner's label decides.
            return not self.promote(registration), None
        try:
            claimant = self.claimant(number, registration.number)
        except Unavailable as error:
            raise Unavailable(
                f"Merge paused; task registrations could not be read ({error}). "
                "Nothing was merged; rerun make agent-merge when GitHub answers."
            ) from error
        if claimant is not None and not programme:
            raise Blocked(
                f"PR #{number} belongs to INTEGRATION task #{claimant.number}; adopt it with "
                f"make agent-merge PR={number} PROGRAMME=<programme>, or leave it to the "
                f"owner's `{AUTH_LABEL}` label."
            )
        return False, claimant

    def unchanged(
        self, registration: Registration, claimant: Registration, number: int, head: str
    ) -> None:
        """Reread immediately before the merge: nothing may have moved since the checks."""
        fresh = self.claimant(number, registration.number)
        if fresh is None or fresh.fields != claimant.fields:
            raise Blocked(f"Task #{claimant.number} changed during adoption; nothing merged.")
        if self.github.pull(number)["head"]["sha"] != head:
            raise Blocked(f"PR #{number} moved during adoption; nothing merged.")

    def promote(self, registration: Registration) -> bool:
        """Take primary ownership for a standalone INTEGRATION task when no other task
        holds it. Elected like any start; a lost race reverts to INTEGRATION. GitHub
        failures propagate, so nothing is delivered on an unconfirmed answer."""
        if registration.mode != INTEGRATION or not registration.standalone:
            return False
        try:
            if self.holders() or self.waiting(registration.number):
                return False  # a holder, or an older verified task, has the turn
            registration.fields["mode"] = PRIMARY
            self.save(registration)
            if self.elect(registration.number) == registration.number:
                self.github.comment(
                    registration.number, "No active primary task: primary ownership acquired."
                )
                return True
            registration.fields["mode"] = INTEGRATION  # a concurrent task won the election
            self.save(registration)
            return False
        except Unavailable as error:
            raise Unavailable(
                f"Delivery paused; primary ownership could not be confirmed ({error}). "
                "Nothing was merged or marked ready; rerun when GitHub answers."
            ) from error

    def ready(self, number: int) -> str:
        """Mark this task's own verified standalone PR ready for review: its exact head
        contains current main and is verified. Mother PRs stay draft."""
        pull = self.github.pull(number)
        base, head_ref, head = pull["base"]["ref"], pull["head"]["ref"], pull["head"]["sha"]
        names = {label["name"] for label in pull.get("labels", [])}
        if pull["state"] != "open" or base != MAIN:
            raise Blocked(f"PR #{number} is not an open PR into {MAIN}.")
        if head_ref.startswith(INTEGRATION_PREFIX) or MOTHER_LABEL in names:
            raise Blocked(f"PR #{number} is a mother PR; it leaves draft only through the owner.")
        registration = self.confirmed()
        if registration.fields["pr"] != str(number) or not (
            registration.mode == PRIMARY or registration.standalone
        ):
            raise Blocked(f"PR #{number} is not task #{registration.number}'s standalone PR.")
        git("fetch", "--quiet", self.remote, base, cwd=self.cwd)
        base_sha = git("rev-parse", "FETCH_HEAD", cwd=self.cwd)
        git("fetch", "--quiet", self.remote, f"refs/pull/{number}/head", cwd=self.cwd)
        if git("merge-base", head, base_sha, cwd=self.cwd) != base_sha:
            raise Blocked(f"Integrate the current {base} into PR #{number} first.")
        verification = self.verified(number, head, base_sha)
        if self.github.pull(number)["head"]["sha"] != head:
            raise Blocked(f"PR #{number} moved while being checked; rerun.")
        if pull.get("draft"):
            self.github.ready_for_review(number)
        if registration.mode == INTEGRATION:  # queue for the next primary turn
            registration.fields["status"] = VERIFIED
            self.save(registration)
        return f"PR #{number} at {head[:12]} is ready for review. {verification}"

    def local_ci(self, base_sha: str, head: str) -> dict[str, Any] | None:
        """Signed local CI evidence for the exact merge of ``head`` into ``base_sha``."""
        from scripts import pr_local_ci  # Python 3.11+; only the delivery commands need it

        common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=self.cwd))
        state = Path(os.environ.get("CI_WINDOW_STATE") or common.parent / ".local" / "ci-window")
        try:
            tree = pr_local_ci.merge_tree(common, base_sha, head)
            return pr_local_ci.read_evidence(state, base_sha, tree)
        except (OSError, ValueError) as error:
            raise Blocked(f"Local CI evidence for {head[:12]} is unusable: {error}") from error

    def verified(self, number: int, head: str, base_sha: str) -> str:
        """The exact integrated revision is verified: no hosted check on the head is
        failing or pending, and signed local CI evidence for head merged into the current
        base ran every applicable job. A failed job counts only when the base's own signed
        full baseline failed the same job with every failure the PR shows (pre-existing,
        AGENTS.md "Pull request delivery"); anything new or unattributable blocks."""
        checks = self.github.checks(head)
        unfinished = [f"{name}={state}" for name, state in checks if state not in PASSED]
        if unfinished:
            raise Blocked(f"PR #{number} at {head[:12]} is not verified: {', '.join(unfinished)}.")
        evidence = self.local_ci(base_sha, head)
        if evidence is None:
            raise Blocked(
                f"PR #{number} at {head[:12]} has no signed local CI evidence on "
                f"{base_sha[:12]}; run make local-ci BASE={base_sha} HEAD={head}."
            )
        jobs = evidence.get("jobs", [])
        unverified = [j["name"] for j in jobs if j["status"] not in VERDICTS]
        if evidence["status"] == "error" or unverified or not jobs:
            raise Blocked(
                f"Local CI for PR #{number} did not verify every applicable job "
                f"({', '.join(unverified) or evidence.get('detail') or 'no jobs'}); rerun it."
            )
        failed = [j for j in jobs if j["status"] == "failure"]
        if not failed:
            return f"Local CI passed on {head[:12]}."
        baseline = self.local_ci(base_sha, base_sha)
        if baseline is None:
            raise Blocked(
                f"Local CI failed ({', '.join(j['name'] for j in failed)}) and {base_sha[:12]} "
                f"has no signed baseline; run make local-ci BASE={base_sha} HEAD={base_sha} "
                "FULL=1 to show the failures are pre-existing."
            )
        known = {
            j["name"]: set(j.get("failures") or ())
            for j in baseline.get("jobs", [])
            if j["status"] == "failure"
        }
        new = [
            j["name"]
            for j in failed
            if not j.get("failures") or not set(j["failures"]) <= known.get(j["name"], set())
        ]
        if new:
            raise Blocked(
                f"PR #{number} at {head[:12]} has failures not on {base_sha[:12]}'s baseline: "
                f"{', '.join(new)}."
            )
        return (
            f"Local CI on {head[:12]}: only failures pre-existing on {base_sha[:12]} "
            f"({', '.join(j['name'] for j in failed)})."
        )

    # Adoption ------------------------------------------------------------------

    def claimant(self, number: int, own: int) -> Registration | None:
        """The other open INTEGRATION registration whose standalone PR is ``number``."""
        found = [
            Registration(issue["number"], fields)
            for issue, fields in self.registrations()
            if issue["number"] != own and fields["pr"] == str(number)
        ]
        if len(found) > 1:
            raise Blocked(f"PR #{number} is claimed by tasks {[r.number for r in found]}.")
        if found and found[0].mode != INTEGRATION:
            raise Blocked(f"PR #{number} belongs to {found[0].mode} task #{found[0].number}.")
        return found[0] if found else None

    def local_worktree(self, number: int) -> Path | None:
        """This clone's worktree registered to task ``number``: proof the task is ours."""
        common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=self.cwd))
        listed = git("worktree", "list", "--porcelain", cwd=common.parent)
        for line in listed.splitlines():
            if not line.startswith("worktree "):
                continue
            path = Path(line.split(" ", 1)[1])
            try:
                saved = json.loads((path / CACHE).read_text())
            except (OSError, ValueError):
                continue
            if str(saved.get("issue", "")) == str(number):
                return path
        return None

    def adoptable(
        self,
        registration: Registration,
        claimant: Registration,
        pull: dict[str, Any],
        base_sha: str,
        programme: str,
    ) -> str:
        """Every condition for the primary task to deliver its own earlier standalone
        INTEGRATION PR. Any failure leaves the owner's label as the only path."""
        self.adoption_scope(registration, claimant, pull, programme)
        self.adoption_owner(claimant, pull)
        self.adoption_dependencies(pull)
        self.adoption_operations(pull, base_sha)
        return self.verified(pull["number"], pull["head"]["sha"], base_sha)

    def adoption_scope(
        self,
        registration: Registration,
        claimant: Registration,
        pull: dict[str, Any],
        programme: str,
    ) -> None:
        number, fields = pull["number"], claimant.fields
        names = {label["name"] for label in pull.get("labels", [])}
        if MOTHER_LABEL in names or fields["integration_branch"] or fields["mother_pr"]:
            raise Blocked(f"PR #{number} is a mother PR; only the owner's label merges it.")
        if not claimant.standalone:
            raise Blocked(f"Task #{claimant.number} is not a standalone INTEGRATION task.")
        if fields["branch"] and fields["branch"] != pull["head"]["ref"]:
            raise Blocked(f"PR #{number} head is not task #{claimant.number}'s branch.")
        word = re.compile(rf"(?<!\w){re.escape(programme.strip())}(?!\w)", re.IGNORECASE)
        tasks = (registration.fields["task"], fields["task"])
        if not programme.strip() or not all(word.search(task) for task in tasks):
            raise Blocked(
                f"Tasks #{registration.number} and #{claimant.number} are not both in "
                f"programme {programme!r}."
            )
        for other, other_fields in self.registrations():
            if other["number"] in (registration.number, claimant.number):
                continue
            if pull["head"]["ref"] in (other_fields["branch"], other_fields["integration_branch"]):
                raise Blocked(f"Task #{other['number']} also works on {pull['head']['ref']}.")

    def adoption_owner(self, claimant: Registration, pull: dict[str, Any]) -> None:
        """The task is this clone's own, finished or idle, with nothing left unpushed."""
        issue = self.github.issue(claimant.number)
        idle = self.now() - stamp(issue["updated_at"]) > STALE
        if claimant.fields["status"] not in ("READY_FOR_INTEGRATION", VERIFIED) and not idle:
            raise Blocked(
                f"Task #{claimant.number} is {claimant.fields['status']} and active; finish it "
                "in its worktree with make agent-done first."
            )
        tree = self.local_worktree(claimant.number)
        if tree is None:
            raise Blocked(
                f"No worktree of this clone registered task #{claimant.number}; only its own "
                "registrant may adopt it."
            )
        if git("status", "--porcelain", cwd=tree):
            raise Blocked(f"{tree} has uncommitted work for task #{claimant.number}.")
        contained = ["git", "merge-base", "--is-ancestor", "HEAD", pull["head"]["sha"]]
        if subprocess.run(contained, cwd=tree, capture_output=True, check=False).returncode:
            raise Blocked(f"{tree} has commits that PR #{pull['number']} lacks; push them.")

    def adoption_dependencies(self, pull: dict[str, Any]) -> None:
        for dependency in sorted({int(n) for n in DEPENDS.findall(pull.get("body") or "")}):
            if dependency != pull["number"] and not self.github.pull(dependency).get("merged"):
                raise Blocked(
                    f"PR #{pull['number']} depends on #{dependency}, which is not merged."
                )

    def adoption_operations(self, pull: dict[str, Any], base_sha: str) -> None:
        """Release operations needing the owner's approval keep the owner's label."""
        head = pull["head"]["sha"]
        changed = git("diff", "--name-only", base_sha, head, "--", OPERATIONS, cwd=self.cwd)
        for path in changed.splitlines():
            text = git("show", f"{head}:{path}", cwd=self.cwd, check=False)
            try:
                declared = json.loads(text) if text else {}
            except ValueError as error:
                raise Blocked(f"{path} at {head[:12]} is not valid JSON.") from error
            kinds = {declared.get("classification")} | {
                op.get("classification") for op in declared.get("operations", [])
            }
            if kinds & set(PROTECTED_OPERATIONS):
                raise Blocked(
                    f"PR #{pull['number']} declares a protected release operation ({path}); "
                    f"it needs the owner's `{AUTH_LABEL}` label."
                )

    def record_adoption(
        self, registration: Registration, claimant: Registration, number: int, head: str
    ) -> str:
        note = (
            f"Adopted by primary task #{registration.number}: PR #{number} merged into "
            f"{MAIN} at {head[:12]}."
        )
        fields = {**claimant.fields, "status": "DONE"}
        try:
            self.github.comment(claimant.number, note)
            self.github.edit_issue(claimant.number, body=render(fields), state="closed")
            self.github.comment(registration.number, f"Adopted task #{claimant.number}: {note}")
        except Unavailable as error:
            return f"{note} Registration #{claimant.number} not yet closed ({error}); close it."
        return note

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
                f"#{issue['number']} {fields['mode']} {fields['scope'] or '-'} "
                f"{fields['status']} {fields['task']} "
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
        "Use `make agent-ready PR=<n>` for your own verified standalone PR; mother PRs "
        "leave draft only through owner-authorized agent-merge.",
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
            "Merge with `make agent-merge PR=<n>` (a standalone task is promoted there when "
            "no primary is active; the primary adopts its own earlier standalone PRs with "
            "PROGRAMME=<programme>) and mark verified standalone PRs ready with "
            "`make agent-ready PR=<n>`. Mother PRs still need the owner's label."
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
        registration = agent.start(args.task, args.integration, args.scope)
        if registration.pending:
            name = f"#{registration.number}" if registration.number else "(not yet registered)"
            return (
                f"Task {name}: PENDING; ownership unconfirmed: {registration.pending}\n"
                "Work locally from origin/main. No PR, merge or integration branch until "
                "ownership is confirmed; the next agent command rechecks automatically."
            )
        text = f"Task #{registration.number}: {registration.mode}; PR base {registration.base}."
        if registration.standalone:
            text += (
                f"\nScope {registration.fields['scope']}: one standalone draft PR into main; "
                f"it merges only after the owner's `{AUTH_LABEL}` label. A second PR "
                "expands the task into a mother PR automatically."
            )
        elif registration.mode == INTEGRATION:
            text += (
                f"\nMother PR #{registration.fields['mother_pr']} (draft, owner-authorized only)."
            )
        return text
    direct: dict[str, Callable[[], str]] = {
        "status": agent.status,
        "scope": lambda: agent.set_scope(args.scope),
        "ready": lambda: agent.ready(args.number),
    }
    if args.action in direct:
        return direct[args.action]()
    if args.action == "base":
        try:
            return agent.current().base
        except Unavailable as error:
            print(f"{error} Base for local work only.", file=sys.stderr)
            return str(agent.state().get("base") or MAIN)
    if args.action == "done":
        agent.done()
        return "Task registration updated."
    if args.action == "checkpoint":
        agent.checkpoint(args.note, args.status, args.branch, args.pr)
        return "Checkpoint recorded."
    return "\n".join(agent.merge(args.number, args.programme))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    started = commands.add_parser("start")
    started.add_argument("--task", required=True)
    started.add_argument("--integration", action="store_true")
    started.add_argument("--scope", type=str.upper, choices=SCOPES, default=UNKNOWN)
    scoped = commands.add_parser("scope")
    scoped.add_argument("scope", type=str.upper, choices=SCOPES)
    for name in ("status", "base", "done", "hook"):
        commands.add_parser(name)
    checked = commands.add_parser("checkpoint")
    checked.add_argument("note", nargs="?", default="")
    checked.add_argument("--status", default="")
    checked.add_argument("--branch", default="")
    checked.add_argument("--pr", default="")
    merged = commands.add_parser("merge")
    merged.add_argument("number", type=int)
    merged.add_argument("--programme", default="")
    commands.add_parser("ready").add_argument("number", type=int)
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
