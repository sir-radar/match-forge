"""Scope-based concurrent agent delivery through GitHub task registrations.

Owner authorization AUTHORIZE_PERMANENT_CONCURRENT_AGENT_DELIVERY_V1; the policy
is docs/git-delivery.md, "Concurrent agents". GitHub is the only shared state:

- Each task is an open Issue labelled ``agent-task`` whose body holds a small
  key/value block (task, mode, scope, status, branch, PR, integration branch,
  mother PR). Issue activity (edits and checkpoint comments) is the heartbeat.
- Single-PR tasks (``SINGLE`` or ``UNKNOWN`` scope) are independent: every one is
  ``PRIMARY``, delivers one PR into ``main`` and merges it once verified, whatever
  else is running. A single-PR task merges only its own PR; a second PR expands it.
- Exclusive ownership applies to multi-PR programmes (``MULTI``) only. A programme
  claims it by an election: a settled holder is never preempted, and among
  programmes still ``STARTING`` the lowest Issue number wins, so simultaneous
  claims resolve the same way for every agent. A losing programme is
  ``INTEGRATION``: an ``integration/<issue>-<slug>`` branch with a draft mother PR
  (label ``mother-pr``) and child PRs. Expansion reassesses ownership first and
  keeps the first PR (as a child, when a mother PR is needed); an empty mother PR
  consolidates back to a single-PR task.
- A primary registration without activity for ``STALE`` is marked abandoned (its
  branches and PRs stay).
- Network failures, timeouts, rate limits and inconclusive answers are retried
  with bounded exponential backoff and jitter. If ownership is still unknown the
  task is ``PENDING``: local work may continue, nothing is delivered, and every
  later agent command (start, base, checkpoint, merge, PR delivery) rechecks.
- ``merge`` is the agents' merge path. Every merge into ``main`` needs its exact
  head to contain current ``main`` and to be verified: no failing hosted check and
  signed local CI evidence for that merge, every applicable job run, failures
  accepted only when ``main``'s own signed baseline shows them. A mother PR also
  needs the owner's ``integration-authorized`` label after its latest commit. An
  ambiguous merge answer is checked against GitHub before anything is retried.
  ``ready`` marks a task's own verified PR ready for review.
- ``merge --targeted`` (``make agent-merge-targeted``, Issue #1252) is the second
  pathway. Every gate above stays except the evidence: it needs signed targeted
  evidence (``make local-ci-targeted``) for the exact merge, which the trusted
  classifier allowed (a selection it cannot narrow is ineligible) and in which every
  planned check passed; nothing pre-existing is excused. It never runs CI itself and
  records that full CI was not run. Mother PRs merge only through full CI. Both
  pathways land the same way, record the merge in the registration's ``merged`` field
  and run the same post-merge cleanup; a rerun after an interruption repeats both.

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
    "merged",  # the PR, head and pathway (FULL_CI or TARGETED_CI) of the latest merge
)
FULL_CI, TARGETED_CI = "FULL_CI", "TARGETED_CI"
PRIMARY, INTEGRATION = "PRIMARY", "INTEGRATION"
STARTING = "STARTING"  # registered or expanding; a programme election has not settled
SINGLE, MULTI, UNKNOWN = "SINGLE", "MULTI", "UNKNOWN"
SCOPES = (SINGLE, MULTI, UNKNOWN)
STALE = timedelta(hours=6)
CACHE = Path(".local/agent-task.json")
PASSED = ("success", "neutral", "skipped")
# Local CI jobs that ran, were reused, or that the plan did not need ("not_applicable":
# environment setup for a documentation-only change). "not_run" is never a verdict.
VERDICTS = ("success", "reused", "failure", "not_applicable")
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


# Some connections to github.com hang until curl's 75 s connect timeout while an
# immediate retry succeeds. Reads are bounded and retried; a push is retried only when
# it never connected, so a retry can never repeat a push that reached the remote.
READ_ONLY_GIT, READ_TIMEOUT = frozenset({"fetch", "ls-remote"}), 60.0
NEVER_CONNECTED = re.compile(
    r"failed to connect|couldn't connect|could not resolve|connection refused", re.IGNORECASE
)


class _Retry(Unavailable):
    """A git network call that is safe to repeat."""


def git(*args: str, cwd: Path | None = None, check: bool = True) -> str:
    if args and (args[0] in READ_ONLY_GIT or args[0] == "push"):
        return retrying(lambda: _git(args, cwd, check), time.sleep, kinds=(_Retry,))
    return _git(args, cwd, check)


def _git(args: tuple[str, ...], cwd: Path | None, check: bool) -> str:
    read_only = bool(args) and args[0] in READ_ONLY_GIT
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            text=True,
            capture_output=True,
            check=False,
            timeout=READ_TIMEOUT if read_only else None,
        )
    except subprocess.TimeoutExpired as error:
        raise _Retry(f"git {' '.join(args[:2])} timed out after {READ_TIMEOUT:.0f} s") from error
    if check and result.returncode:
        detail = result.stderr.strip()[-300:]
        kind: type[Blocked] = Blocked
        if TRANSIENT.search(detail):
            kind = _Retry if read_only or NEVER_CONNECTED.search(detail) else Unavailable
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
        """A single-PR task: one PR straight into main, no integration branch."""
        return not self.fields["integration_branch"] and self.fields["scope"] != MULTI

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


def unverified_jobs(evidence: dict[str, Any]) -> list[str]:
    """Missing, interrupted or partial evidence never passes: the run finished and
    every planned job has a verdict (scripts.pr_local_ci writes "running"
    checkpoints while a run is live or after it was interrupted)."""
    jobs = evidence.get("jobs", [])
    unverified = [j["name"] for j in jobs if j["status"] not in VERDICTS]
    plan = evidence.get("plan")
    if evidence.get("status") not in ("success", "failure") or not isinstance(plan, list):
        unverified.append(f"run {evidence.get('status', 'unknown')}")
    elif evidence.get("only"):
        unverified.append("targeted baseline")
    else:
        from scripts.pr_local_ci import result_name

        ran = {j["name"] for j in jobs if j["status"] in VERDICTS}
        unverified += sorted({result_name(job) for job in plan} - ran)
    return unverified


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

    def programmes(self) -> list[tuple[int, str]]:
        """Active multi-PR programmes holding or claiming primary ownership."""
        active = set(self.active_primaries())
        return [
            (issue["number"], fields["status"])
            for issue, fields in self.registrations()
            if issue["number"] in active and fields["scope"] == MULTI
        ]

    def primary(self) -> int | None:
        """The primary multi-PR programme, if any."""
        settled = [number for number, status in self.programmes() if status != STARTING]
        return min(settled, default=None)

    def owner_for(self, number: int) -> int:
        """The programme owner as seen with programme ``number`` in the list: a settled
        holder is never preempted; otherwise the lowest claim wins. A list without
        ``number`` is not yet consistent, so it decides nothing."""
        programmes = self.programmes()
        if number not in [n for n, _ in programmes]:
            raise Inconclusive(f"GitHub's task list does not show #{number} yet.")
        settled = [n for n, status in programmes if status != STARTING]
        return min(settled or [n for n, _ in programmes])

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
        held = state.get("task")
        if held and task and " ".join(held.split()) != " ".join(task.split()):
            # The cache belongs to the checkout, not the session: adopting it would make
            # two sessions deliver as one task (#949).
            raise Blocked(
                f"This checkout already holds task #{state.get('issue')} ({held}). Start a new "
                "task from its own worktree, or resume that one with its exact TASK."
            )
        task = held or task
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
            self.select_mode(registration, integration)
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

    def select_mode(self, registration: Registration, integration: bool = False) -> None:
        """Single-PR tasks are PRIMARY; a multi-PR task is the primary programme only
        when elected. Any failure before a confirmed answer leaves GitHub's record as
        it was, and an interrupted claim reruns."""
        fields = registration.fields
        if fields["integration_branch"]:
            fields["mode"] = INTEGRATION  # an existing mother workflow resumes
        elif fields["scope"] != MULTI:
            fields["mode"] = PRIMARY  # independent; also reclassifies older registrations
        elif integration:
            fields["mode"] = INTEGRATION  # explicitly asked for the mother workflow
        elif fields["mode"] != PRIMARY or fields["status"] == STARTING:
            self.claim_programme(registration)
        if registration.mode == INTEGRATION:
            self.ensure_mother(registration)
            self.adopt(registration)
        fields["status"] = "ACTIVE"
        self.save(registration)

    def claim_programme(self, registration: Registration) -> None:
        """Record the claim before electing, so every agent sees it; a lost election
        leaves the task in INTEGRATION for the mother workflow."""
        registration.fields.update(mode=PRIMARY, status=STARTING)
        self.save(registration)
        if self.elect(registration.number) != registration.number:
            registration.fields["mode"] = INTEGRATION
            self.save(registration)  # record the outcome before any slow step

    # Scope -------------------------------------------------------------------

    def delivery_target(self, branch: str) -> tuple[str, bool]:
        """PR base and draft flag for delivering ``branch``. A single-PR task that
        already has another open PR needs a second one, so it expands first."""
        registration = self.confirmed()
        fields = registration.fields
        unfinished = not (fields["integration_branch"] and fields["mother_pr"])
        if fields["scope"] == MULTI and registration.mode == INTEGRATION and unfinished:
            self.set_scope(MULTI, registration)  # complete an interrupted expansion
        second = registration.standalone and fields["pr"] and fields["branch"] not in ("", branch)
        if second and self.github.pull(int(fields["pr"]))["state"] == "open":
            self.set_scope(MULTI, registration)
        if registration.standalone and fields["branch"] != branch:
            fields["branch"], fields["pr"] = branch, ""
            self.save(registration)
        return registration.base, False

    def set_scope(self, scope: str, registration: Registration | None = None) -> str:
        """Record a scope change. Expansion reassesses programme ownership first; both
        expansion and consolidation are idempotent, so an interrupted change completes
        when rerun."""
        registration = registration or self.confirmed()
        fields = registration.fields
        if scope == MULTI:
            claiming = fields["scope"] != MULTI or fields["status"] == STARTING
            fields["scope"] = MULTI
            if not fields["integration_branch"] and (claiming or registration.mode != PRIMARY):
                self.claim_programme(registration)
            if registration.mode == INTEGRATION:
                self.ensure_mother(registration)
                self.adopt(registration)
            fields["status"] = "ACTIVE"
            self.save(registration)
            if registration.mode == PRIMARY:
                return f"Task #{registration.number} is the primary programme; PRs go to main."
            return (
                f"Task #{registration.number}: another programme is primary; mother PR "
                f"#{fields['mother_pr']} on {fields['integration_branch']}; open child PRs "
                "against it."
            )
        if fields["integration_branch"]:
            text = self.consolidate(registration, scope)
            if not fields["integration_branch"]:
                fields["mode"] = PRIMARY
                self.save(registration)
            return text
        fields.update(scope=scope, mode=PRIMARY)
        self.save(registration)
        return f"Task #{registration.number}: single-PR PRIMARY task; one PR into main."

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
        return f"Task #{registration.number}: consolidated into one PR into main."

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
            registration.fields["status"] = "READY_FOR_INTEGRATION"
            self.save(registration)
            return
        registration.fields["status"] = "DONE"
        self.github.edit_issue(registration.number, render(registration.fields), "closed")
        self.forget()

    # Merging -------------------------------------------------------------------

    def revalidate(self, registration: Registration) -> None:
        """Ownership, read fresh immediately before a merge into main: the task is still
        PRIMARY, and a programme still holds primary programme ownership."""
        try:
            fresh = self.fetch(registration.number)
            if fresh.mode != PRIMARY:
                raise Blocked(f"Task #{registration.number} is now {fresh.mode}.")
            owner = registration.number
            if fresh.fields["scope"] == MULTI:
                owner = retrying(
                    lambda: self.owner_for(registration.number), self.pause, kinds=(Inconclusive,)
                )
        except Unavailable as error:
            raise Unavailable(
                f"Merge paused; ownership could not be revalidated ({error}). "
                "Nothing was merged; rerun make agent-merge when GitHub answers."
            ) from error
        except NotRegistered as error:
            raise Blocked(f"This task no longer delivers to main: {error}") from error
        if owner != registration.number:
            raise Blocked("Another programme owns primary delivery; use the mother PR workflow.")

    def authorized(self, number: int, pull: dict[str, Any], head: str) -> None:
        """The owner's label, added after the exact head's commit."""
        labelled = self.github.labelled_at(number, AUTH_LABEL)
        names = {label["name"] for label in pull.get("labels", [])}
        if AUTH_LABEL not in names or labelled is None:
            raise Blocked(f"PR #{number} needs the owner's `{AUTH_LABEL}` label.")
        if labelled < self.github.commit_date(head):
            raise Blocked(f"`{AUTH_LABEL}` predates {head[:12]}; ask the owner to re-add it.")

    def integrated(self, number: int, base: str, head: str) -> str:
        """The current base SHA, once the exact head is known to contain it."""
        git("fetch", "--quiet", self.remote, base, cwd=self.cwd)
        base_sha = git("rev-parse", "FETCH_HEAD", cwd=self.cwd)
        git("fetch", "--quiet", self.remote, f"refs/pull/{number}/head", cwd=self.cwd)
        if git("merge-base", head, base_sha, cwd=self.cwd) != base_sha:
            raise Blocked(f"Integrate the current {base} into PR #{number} first.")
        return base_sha

    def merge(self, number: int, targeted: bool = False) -> list[str]:
        """Merge through full CI evidence or, with ``targeted``, targeted CI evidence.

        Both pathways share every other gate, the landing, the registration record
        and the post-merge cleanup, so the release agent and worktree cleanup see the
        same merge either way.
        """
        pathway = TARGETED_CI if targeted else FULL_CI
        pull = self.github.pull(number)
        base, head_ref, head = pull["base"]["ref"], pull["head"]["ref"], pull["head"]["sha"]
        if pull.get("merged"):
            # A rerun after an interruption: finish what the merge left (both idempotent).
            recorded = self.record_merge(number, head, pathway)
            return [f"PR #{number} is already merged.", *recorded, *self.clean(head_ref, number)]
        if pull["state"] != "open":
            raise Blocked(f"PR #{number} is {pull['state']}.")
        names = {label["name"] for label in pull.get("labels", [])}
        mother = base == MAIN and (head_ref.startswith(INTEGRATION_PREFIX) or MOTHER_LABEL in names)
        registration = None
        if mother:
            if targeted:
                raise Blocked(f"PR #{number} is a mother PR; it merges only through full CI.")
            self.authorized(number, pull, head)
        else:
            registration = self.current()
            self.route(registration, number, base)
        base_sha = self.integrated(number, base, head)
        verification = ""
        if base == MAIN:
            check = self.verified_targeted if targeted else self.verified
            verification = check(number, head, base_sha)
        if registration is not None and base == MAIN:
            self.revalidate(registration)
        self.land(number, head, ready=bool(pull.get("draft")))
        report = [f"Merged PR #{number} ({head_ref} at {head[:12]}) into {base} ({pathway})."]
        if verification:
            report.append(verification)
        return [*report, *self.record_merge(number, head, pathway), *self.clean(head_ref, number)]

    def record_merge(self, number: int, head: str, pathway: str) -> list[str]:
        """Record the merge on this task's registration; setting a field is idempotent.

        The merge has landed whatever happens here: a failure is reported, never raised,
        and the next rerun of the merge command records it.
        """
        value = f"#{number} {head[:12]} {pathway}" + (
            " full_ci=NOT_RUN" if pathway == TARGETED_CI else ""
        )
        try:
            registration = self.confirmed()
            if registration.fields.get("merged") == value:
                return []
            registration.fields["merged"] = value
            self.save(registration)
        except NotRegistered:
            return []  # a mother PR merged from a checkout without a task
        except (Blocked, Unavailable) as error:
            return [f"The merge is not recorded on the task yet ({error}); rerun the merge."]
        return [f"Recorded on task #{registration.number}: merged {value}."]

    def route(self, registration: Registration, number: int, base: str) -> None:
        """A task merges into its own base. Into main, a PR another task registered is
        not this task's to merge, and a single-PR task merges only its own PR."""
        fields = registration.fields
        if registration.mode == INTEGRATION and registration.standalone:
            fields["mode"] = PRIMARY  # reclassified: single-PR tasks are independent
            self.save(registration)
        if registration.base != base:
            raise Blocked(
                f"Task #{registration.number} is in {registration.mode} mode and delivers "
                f"to {registration.base}, not {base}."
            )
        if base != MAIN:
            return
        try:
            owners = [
                issue["number"]
                for issue, other in self.registrations()
                if issue["number"] != registration.number and other["pr"] == str(number)
            ]
        except Unavailable as error:
            raise Unavailable(
                f"Merge paused; task registrations could not be read ({error}). "
                "Nothing was merged; rerun make agent-merge when GitHub answers."
            ) from error
        if owners:
            raise Blocked(f"PR #{number} belongs to task #{owners[0]}; that task merges it.")
        if registration.standalone and fields["pr"] not in ("", str(number)):
            raise Blocked(
                f"Single-PR task #{registration.number} delivers PR #{fields['pr']}; a second "
                "PR expands the task (make agent-scope SCOPE=multi) and reassesses ownership."
            )

    def land(self, number: int, head: str, ready: bool) -> None:
        """Merge the exact head. An ambiguous answer (timeout, dropped response) is
        checked against GitHub before anything is retried."""
        try:
            self.github.merge(number, head, ready=ready)
        except Blocked as error:
            try:
                pull = self.github.pull(number)
            except Unavailable:
                raise Unavailable(
                    f"Merge of PR #{number} unconfirmed ({error}); rerun make agent-merge, "
                    "which checks GitHub first."
                ) from error
            if pull.get("merged") and pull["head"]["sha"] == head:
                return
            raise

    def ready(self, number: int) -> str:
        """Mark this task's own verified PR into main ready for review: its exact head
        contains current main and is verified. Mother PRs stay draft for the owner."""
        pull = self.github.pull(number)
        base, head_ref, head = pull["base"]["ref"], pull["head"]["ref"], pull["head"]["sha"]
        names = {label["name"] for label in pull.get("labels", [])}
        if pull["state"] != "open" or base != MAIN:
            raise Blocked(f"PR #{number} is not an open PR into {MAIN}.")
        if head_ref.startswith(INTEGRATION_PREFIX) or MOTHER_LABEL in names:
            raise Blocked(f"PR #{number} is a mother PR; it leaves draft only through the owner.")
        registration = self.confirmed()
        if registration.fields["pr"] != str(number) or registration.base != MAIN:
            raise Blocked(f"PR #{number} is not task #{registration.number}'s PR into main.")
        verification = self.verified(number, head, self.integrated(number, base, head))
        if self.github.pull(number)["head"]["sha"] != head:
            raise Blocked(f"PR #{number} moved while being checked; rerun.")
        if pull.get("draft"):
            self.github.ready_for_review(number)
        return f"PR #{number} at {head[:12]} is ready for review. {verification}"

    def local_ci_paths(self) -> tuple[Path, Path]:
        common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=self.cwd))
        state = Path(os.environ.get("CI_WINDOW_STATE") or common.parent / ".local" / "ci-window")
        return common, state

    def local_ci(self, base_sha: str, head: str, targeted: bool = False) -> dict[str, Any] | None:
        """Signed local CI evidence for the exact merge of ``head`` into ``base_sha``."""
        from scripts import pr_local_ci  # Python 3.11+; only the delivery commands need it

        common, state = self.local_ci_paths()
        try:
            tree = pr_local_ci.merge_tree(common, base_sha, head)
            return pr_local_ci.read_evidence(state, base_sha, tree, targeted)
        except (OSError, ValueError) as error:
            raise Blocked(f"Local CI evidence for {head[:12]} is unusable: {error}") from error

    def reproduce(self, base_sha: str, jobs: set[str]) -> dict[str, Any] | None:
        """Rerun only these jobs on the base's own tree, as a signed targeted baseline.

        The same trusted runner, sandbox and configuration as the pull request's run;
        a concurrent request for the same base waits and shares the result.
        """
        from scripts import pr_local_ci

        common, state = self.local_ci_paths()
        try:
            return pr_local_ci.verify(
                state, common, base_sha, base_sha, full=True, only=frozenset(jobs)
            )
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            raise Blocked(f"Targeted baseline of {base_sha[:12]} failed: {error}") from error

    def verified_targeted(self, number: int, head: str, base_sha: str) -> str:
        """The targeted pathway: no hosted check failing or pending, and signed targeted
        evidence for this exact merge in which every planned check ran and passed.

        Only reads evidence; it never starts a run, targeted or full. Evidence from an
        earlier head or base names another merge tree and is never found.
        """
        checks = self.github.checks(head)
        unfinished = [f"{name}={state}" for name, state in checks if state not in PASSED]
        if unfinished:
            raise Blocked(f"PR #{number} at {head[:12]} is not verified: {', '.join(unfinished)}.")
        evidence = self.local_ci(base_sha, head, targeted=True)
        if evidence is None:
            raise Blocked(
                f"PR #{number} at {head[:12]} has no signed targeted CI evidence on "
                f"{base_sha[:12]}; run make local-ci-targeted BASE={base_sha} HEAD={head}."
            )
        if evidence.get("mode") != "targeted" or evidence.get("full_ci") != "NOT_RUN":
            raise Blocked(f"Evidence for PR #{number} is not a targeted run.")
        if evidence.get("status") == "ineligible":
            raise Blocked(
                f"PR #{number} needs full CI: "
                f"{'; '.join(evidence.get('targeted_blockers') or ['selection not narrow'])}. "
                f"Run make local-ci and make agent-merge PR={number}."
            )
        jobs = evidence.get("jobs", [])
        unverified = unverified_jobs(evidence)
        if evidence.get("status") == "error" or unverified or not jobs:
            raise Blocked(
                f"Targeted CI for PR #{number} did not verify every planned check "
                f"({', '.join(unverified) or evidence.get('detail') or 'no jobs'}); rerun it."
            )
        failed = [j["name"] for j in jobs if j["status"] == "failure"]
        if failed:
            raise Blocked(f"Targeted CI failed for PR #{number}: {', '.join(failed)}.")
        ran = [j["name"] for j in jobs if j["status"] == "success"]
        return f"Targeted CI passed on {head[:12]} ({', '.join(ran)}); full CI was not run."

    def verified(self, number: int, head: str, base_sha: str) -> str:
        """The exact integrated revision is verified: no hosted check on the head is
        failing or pending, and signed local CI evidence for head merged into the current
        base ran every applicable job. A failed job counts only when the base's own signed
        baseline failed the same job with every failure the PR shows (pre-existing,
        AGENTS.md "Pull request delivery"); anything new or unattributable blocks. A base
        without a verdict for a failed job gets one automatically: only that job reruns
        on the base, never the whole suite."""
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
        unverified = unverified_jobs(evidence)
        if evidence.get("status") == "error" or unverified or not jobs:
            raise Blocked(
                f"Local CI for PR #{number} did not verify every applicable job "
                f"({', '.join(unverified) or evidence.get('detail') or 'no jobs'}); rerun it."
            )
        failed = [j for j in jobs if j["status"] == "failure"]
        if not failed:
            return f"Local CI passed on {head[:12]}."
        # Only a failure with named signatures can be pre-existing; the rest block now.
        unnamed = [j["name"] for j in failed if not j.get("failures")]
        if unnamed:
            raise Blocked(
                f"PR #{number} at {head[:12]} has failures that name no test or finding: "
                f"{', '.join(unnamed)}."
            )
        # A failed migration or a test job that never reached its test summary
        # (initialization, empty or skipped suite) verified nothing: the change is
        # unverified even when the base fails the same way, so it is never pre-existing.
        setup = [
            j["name"]
            for j in failed
            if any(f.startswith(("migration ", "setup ")) for f in j["failures"])
        ]
        if setup:
            raise Blocked(
                f"PR #{number} at {head[:12]} did not run its tests in {', '.join(setup)}; "
                "fix the test setup on the base first."
            )
        baseline = self.local_ci(base_sha, base_sha)
        ran = {j["name"] for j in (baseline or {}).get("jobs", ())}
        missing = {j["name"] for j in failed} - ran
        if missing or not baseline or baseline.get("status") == "error":
            baseline = self.reproduce(base_sha, missing or {j["name"] for j in failed})
        if baseline is None or baseline.get("status") == "error":
            reproduce_jobs = missing or {j["name"] for j in failed}
            raise Blocked(
                f"Local CI failed ({', '.join(j['name'] for j in failed)}) and "
                f"{base_sha[:12]} has no usable baseline; run make local-ci "
                f"BASE={base_sha} HEAD={base_sha} JOBS={','.join(sorted(reproduce_jobs))}."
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

    def clean(self, branch: str, number: int) -> list[str]:
        """Post-merge cleanup: retire the merged branch's worktrees with their databases
        (scripts/worktree_cleanup.py), then delete the branch where nothing uses it. What
        cannot finish now, such as the worktree this runs in, stays recorded and the
        release agent supervisor completes it."""
        if branch.startswith(INTEGRATION_PREFIX):
            return []
        common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=self.cwd))
        primary = common.parent
        report = retire_worktrees(primary, self.github.pull(number))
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
        common, state = self.local_ci_paths()
        lines = nightly_regression(state) + cleanup_problems(common.parent)
        lines.append(f"Primary programme: #{primary}" if primary else "Primary programme: none")
        for issue, fields in self.registrations():
            lines.append(
                f"#{issue['number']} {fields['mode']} {fields['scope'] or '-'} "
                f"{fields['status']} {fields['task']} "
                f"branch={fields['branch'] or '-'} pr={fields['pr'] or '-'} "
                f"mother={fields['mother_pr'] or '-'} active={issue['updated_at']}"
            )
        return "\n".join(lines)


def retire_worktrees(primary: Path, pull: dict[str, Any]) -> list[str]:
    """Retire the merged pull request's worktrees now. Never fails the merge."""
    from scripts import worktree_cleanup as cleanup

    head = pull["head"]
    merged = cleanup.Pull(
        pull["number"], head["ref"], head["sha"],
        pull.get("merge_commit_sha") or "", pull.get("merged_at") or "",
    )  # fmt: skip
    if not merged.merged_at:
        return ["Worktree cleanup is queued until GitHub reports the merge."]
    try:
        cleaner = cleanup.Cleaner(primary, pulls=lambda cursor: ([merged], cursor))
        found = cleaner.reconcile(only=merged.number, wait=60)
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
        return [f"Worktree cleanup did not run and will be retried automatically: {error}"]
    if not found:
        # Retirement waits for the release agent to verify the deployment (#1247).
        return [f"Worktree cleanup of PR #{merged.number} waits for its verified deployment."]
    return [f"Worktree {c.path}: {c.state}" + (f", {c.detail}" if c.detail else "") for c in found]


def cleanup_problems(primary: Path) -> list[str]:
    """Merged worktrees whose cleanup is held or keeps failing."""
    from scripts.worktree_cleanup import Cleaner

    try:
        return Cleaner(primary).problems()
    except (RuntimeError, OSError, ValueError, TypeError) as error:
        return [f"WORKTREE CLEANUP state is unreadable: {error}"]


def nightly_regression(state: Path) -> list[str]:
    """The latest comprehensive regression of main, when it did not pass.

    Pull requests merge on focused verification; the nightly full run is the safety
    net. Its failures are P0: the next agent investigates and fixes them first.
    """
    try:
        report = json.loads((state / "nightly-regression.json").read_text())
    except (OSError, ValueError):
        return []
    if not isinstance(report, dict) or report.get("status") == "success":
        return []
    main = str(report.get("main", ""))[:12]
    failed = report.get("failed") or []
    lines = [
        f"NIGHTLY REGRESSION {str(report.get('status', 'unknown')).upper()} on main {main} "
        f"({report.get('finished_at')}): remediate before other work "
        "(AGENTS.md, Pull request delivery)."
    ]
    for item in failed[:10]:
        failures = item.get("failures") or []
        lines.append(f"  {item.get('job')}: {'; '.join(failures[:5]) or 'see log'}")
    if report.get("detail"):
        lines.append(f"  detail: {str(report['detail'])[:200]}")
    lines.append(f"  log: {report.get('log')}.*.log")
    return lines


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
            "prints: single-PR tasks are PRIMARY and deliver one PR to main; only a "
            "competing multi-PR programme gets INTEGRATION and a mother PR. Merge verified "
            "PRs with `make agent-merge PR=<n>` (or `make agent-merge-targeted PR=<n>` "
            "on `make local-ci-targeted` evidence) and mark them ready with "
            "`make agent-ready PR=<n>`. Mother PRs still need the owner's label."
        )
        try:
            cwd = Path(str(payload.get("cwd") or "."))
            common = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=cwd)
            state = os.environ.get("CI_WINDOW_STATE") or Path(common).parent / ".local/ci-window"
            problems = nightly_regression(Path(state)) + cleanup_problems(Path(common).parent)
            text = "\n".join([*problems, text])
        except (Blocked, OSError, subprocess.SubprocessError):
            pass  # The reminder never depends on local CI state.
        return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}
    if event == "PreToolUse" and payload.get("tool_name") == "Bash":
        reason = guard(str((payload.get("tool_input") or {}).get("command", "")))
        if reason:
            decision = {"permissionDecision": "deny", "permissionDecisionReason": reason}
            return {"hookSpecificOutput": {"hookEventName": event, **decision}}
    return None


def provision(worktree: Path) -> str:
    """Give a task worktree its development database (scripts/dev_services.py). A failure
    never blocks registration: every target that needs the database runs make up again."""
    if not (worktree / ".git").is_file() or not (worktree / "scripts/dev_services.py").exists():
        return ""
    try:
        done = subprocess.run(
            ["make", "--no-print-directory", "up"],
            cwd=worktree, capture_output=True, text=True, timeout=600, check=False,
        )  # fmt: skip
        detail = (done.stdout if done.returncode == 0 else done.stderr).strip().splitlines()
        if done.returncode == 0:
            return "\n" + detail[-1] if detail else ""
    except (OSError, subprocess.SubprocessError) as error:
        detail = [str(error)]
    return f"\nNo development database yet ({detail[0] if detail else 'failed'}); run make up."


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
        text = (
            f"Task #{registration.number}: {registration.mode}; PR base {registration.base}."
            f"\nTask worktree: {agent.cwd}"
        )
        if registration.standalone:
            text += (
                "\nSingle-PR task: one PR into main, merged with make agent-merge once "
                "verified. A second PR expands the task and reassesses programme ownership."
            )
        elif registration.mode == INTEGRATION:
            text += (
                f"\nAnother programme is primary. Mother PR #{registration.fields['mother_pr']} "
                "(draft, owner-authorized only); child PRs merge into the integration branch."
            )
        else:
            text += "\nPrimary multi-PR programme: its PRs go to main."
        text += (
            "\nRead AGENTS.md and docs/agents/README.md before editing. "
            "Prefer make local-ci for change-aware PR verification."
            "\nThis worktree uses shared mf-dev PostgreSQL and Redis with its own database "
            "and Redis namespace. Check make dev-services-status; TEST_DATABASE_URL is "
            "set by the integration harness, not the interactive shell."
            "\nEvery ordinary PR needs a unique declaration at "
            "infrastructure/release/operations/<id>.json; mother and sync PRs need one "
            "per merged change. Use NONE when no follow-up is needed."
        )
        return text + provision(agent.cwd)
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
    return "\n".join(agent.merge(args.number, targeted=args.targeted))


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
    merged.add_argument(
        "--targeted", action="store_true", help="merge on targeted CI evidence (full CI not run)"
    )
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
