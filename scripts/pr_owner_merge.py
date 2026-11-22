"""Retired owner-operated PR merge fallback (Issue #434, retired by #446 and #463).

The owner now merges with GitHub's Merge pull request button, and the Make
target `owner-merge` only prints that policy. `make owner-merge-status` still
reads the journal of earlier merges. When run directly, the merge command reads
live GitHub state, evaluates it with the same
`Controller.evaluate`/`ready`/`submit` policy the scheduled controller uses,
shows an exact-head preview, takes a typed confirmation and an owner-present SSH
signature over the exact PR, head and main, and then performs at most one
conditional merge write with the delivery App. It ignores the global delivery
pause (an autonomous-mode control), never the repository rules, required checks,
owner approval, CI mode or follow-up gates.

Every attempt is journaled before the write. A timeout or server error after
the write is `OUTCOME_UNKNOWN`: nothing is resent until GitHub shows whether
the exact head merged. `make owner-merge-status PR=<n>` is read-only.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.delivery_policy import MERGE_ON_GITHUB
from scripts.pr_assessment import GATE, MAIN, REPOSITORY, Blocked
from scripts.pr_ci_window import LocalVerification, Verification
from scripts.pr_controller import INDEPENDENT_GATE, Candidate, Checks, Controller
from scripts.pr_follow_ups import Registry, read_release_state
from scripts.pr_github import CHECKS, ISSUES, MERGE, READ, App, GitHub, GitHubError
from scripts.pr_policy import GitTree, OwnerDecisions
from scripts.pr_review import fetch_head, read_review
from scripts.pr_service import owner_authorization
from scripts.pr_service_state import read_state, write_state

VERSION = "matchforge-owner-merge/v1"
INTENT_LIFETIME = 300
LOCK_WAIT = 30
DEPLOY_WAIT = 900

# Outcomes. Only MERGED / ALREADY_MERGED mean GitHub main contains the head.
GITHUB_UNREACHABLE = "GITHUB_UNREACHABLE"
OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"
ALREADY_MERGED = "ALREADY_MERGED"
STALE_HEAD = "STALE_HEAD"
POLICY_BLOCKED = "POLICY_BLOCKED"
CONFLICT = "CONFLICT"
IN_PROGRESS = "IN_PROGRESS"
ELIGIBLE = "ELIGIBLE"
MERGE_REQUESTED = "MERGE_REQUESTED"
MERGED = "MERGED"
DEPLOYMENT_PENDING = "DEPLOYMENT_PENDING"
DEPLOYED = "DEPLOYED"
DEPLOYMENT_FAILED = "DEPLOYMENT_FAILED"
UNRESOLVED = {MERGE_REQUESTED, OUTCOME_UNKNOWN}
EXIT = {MERGED: 0, ALREADY_MERGED: 0, DEPLOYED: 0, DEPLOYMENT_PENDING: 0, ELIGIBLE: 0}


class Outcome(Exception):
    """A terminal, reportable result of one owner-merge attempt."""

    def __init__(self, status: str, detail: str, **facts: Any) -> None:
        super().__init__(f"{status}: {detail}")
        self.status, self.detail, self.facts = status, detail, facts


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def unreachable(error: GitHubError) -> bool:
    return error.status in {0, 429, 500, 502, 503, 504}


def classify(error: Blocked) -> str:
    code = str(error).partition(":")[0]
    if code == "MERGE_CONFLICT":
        return CONFLICT
    if code == "STALE_DECISION":
        return STALE_HEAD
    return POLICY_BLOCKED


def intent_message(number: int, head: str, base: str, issued: int, method: str = "ssh") -> str:
    """The exact text the owner signs (namespace `matchforge-delivery`)."""
    return (
        f"{VERSION}\n{REPOSITORY}\nmerge\n{number}\n{head}\n{base}\n"
        f"{issued}\n{issued + INTENT_LIFETIME}\n{method}\n"
    )


@dataclass(frozen=True)
class Authorization:
    """Proof that the owner, present now, asked to merge this exact head into this main."""

    method: str  # "SSH" or "WebAuthn"
    number: int
    head: str
    base: str
    issued: int
    identity: str
    evidence: str = ""

    def valid(self, number: int, head: str, base: str, at: float) -> bool:
        return (self.number, self.head, self.base) == (number, head, base) and (
            self.issued <= at < self.issued + INTENT_LIFETIME
        )


# -- journal --------------------------------------------------------------


class Journal:
    """Per-PR current record plus an append-only audit trail, owner-only."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def path(self, number: int) -> Path:
        return self.directory / f"pr-{number}.json"

    def read(self, number: int) -> dict[str, Any]:
        return read_state(self.path(number))

    def record(self, number: int, status: str, detail: str, **facts: Any) -> dict[str, Any]:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        record = {**self.read(number), **facts, "pr": number, "status": status, "detail": detail}
        record["updated_at"] = now()
        write_state(self.path(number), record)
        with (self.directory / "audit.jsonl").open("a") as audit:
            audit.write(json.dumps({"at": record["updated_at"], **record}, sort_keys=True) + "\n")
        return record

    @contextmanager
    def lease(self) -> Iterator[bool]:
        """One owner merge at a time across CLI and Admin requests."""
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.directory / "lease.lock").open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def opportunistic(path: Path, wait: float, sleep: Callable[[float], None]) -> Iterator[bool]:
    """Hold the controller's reconciliation lock if it frees up within `wait` seconds.

    GitHub's exact-head conditional merge already prevents a double merge, so a
    busy or stalled controller cycle never blocks the owner; it only skips the
    in-process main sync, which the controller does on its next cycle.
    """
    if not path.parent.is_dir():
        yield False
        return
    with path.open("a") as handle:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                sleep(1)
                continue
            try:
                yield True
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
            return


# -- GitHub outcome inspection ----------------------------------------------


def inspect_outcome(read: GitHub, number: int, head: str) -> Outcome | None:
    """Return the merge outcome GitHub shows for this exact head, or None if not merged.

    Raises GitHubError when GitHub cannot be read.
    """
    pull = read.get(f"/pulls/{number}")
    if not pull.get("merged"):
        if pull["state"] != "open":
            raise Outcome(POLICY_BLOCKED, f"PR #{number} is closed without merging")
        return None
    head = head or str(pull["head"]["sha"])  # No local record: the PR's own final head.
    sha = str(pull["merge_commit_sha"])
    parents = [row["sha"] for row in read.get(f"/commits/{sha}")["parents"]]
    by = (pull.get("merged_by") or {}).get("login", "unknown")
    if head not in parents:
        return Outcome(
            ALREADY_MERGED,
            f"PR #{number} merged at {sha} from a different head than {head}",
            merge_sha=sha,
            merged_by=by,
        )
    return Outcome(
        ALREADY_MERGED, f"PR #{number} merged at {sha} by {by}", merge_sha=sha, merged_by=by
    )


# -- deployment handoff -------------------------------------------------------


def deployment(release_state: Path, sha: str) -> tuple[str, str]:
    """Read the release agent's local record for an exact merge SHA."""
    try:
        state = read_release_state(release_state)
    except (OSError, ValueError):
        return DEPLOYMENT_PENDING, "Release agent state is unreadable; run `make services-status`."
    running = (state.get("running") or {}).get("sha")
    record = next((row for row in reversed(state["releases"]) if row.get("sha") == sha), None)
    if record is None:
        return DEPLOYMENT_PENDING, (
            f"Release agent has not discovered {sha[:12]} yet; services run {str(running)[:12]}."
        )
    if record.get("state") == "SUCCEEDED" and running == sha:
        return DEPLOYED, f"Release {record['release_id']} serves {sha}: {record.get('outcome')}"
    if record.get("state") == "FAILED":
        retry = (record.get("retry_action") or {}).get("reason", "")
        return DEPLOYMENT_FAILED, (
            f"Release {record['release_id']} failed at {record.get('step')}: "
            f"{record.get('outcome')} {retry} Services still run {str(running)[:12]}."
        )
    return DEPLOYMENT_PENDING, f"Release {record['release_id']} is at {record.get('step')}."


RECOVERY = (
    "Verify with `make owner-merge-status PR={pr}` and `make services-status`. If the release "
    "stalls, read the release agent log and follow the release recovery procedure in "
    "docs/operations/rollback-policy.md#automated-releases; never repeat the merge."
)


# -- engine ---------------------------------------------------------------------


class EvidenceOnly(LocalVerification):
    """Consume signed local CI evidence; never start a runner from the owner's shell."""

    def start(self, source: Path, base: str, head: str) -> None:
        raise Blocked(
            f"CI_WAITING: no signed local CI evidence for {head} into {base}. The controller "
            f"produces it, or run `make local-ci BASE={base} HEAD={head}`"
        )


class OwnerController(Controller):
    """The scheduled controller's policy, minus its autonomous-mode switches.

    The global `pause` file and the repository auto-merge setting control
    *autonomous* delivery. An owner-present manual merge does not depend on
    them; every other gate is unchanged.
    """

    def enabled(self) -> bool:
        return True


@dataclass
class Preview:
    pull: dict[str, Any]
    base: str
    candidate: Candidate
    details: dict[str, Any]
    checks: dict[str, str]
    rules_local: bool
    notes: list[str] = field(default_factory=list)

    @property
    def ci_mode(self) -> str:
        ci = self.candidate.ci
        if isinstance(ci, Verification):
            if ci.policy:
                return f"CI_NONBLOCKING ({ci.policy}, until {ci.checked_at})"
            return f"LOCAL_CI_ONLY: {ci.summary}"
        return f"HOSTED: Deterministic checks passed in Actions run {ci[0]}, attempt {ci[1]}"


@dataclass
class Delivery:
    """Clients and policy objects assembled exactly as `scripts.pr_service` does."""

    state: Path
    release_state: Path
    primary: Path
    ci_window: Path | None
    controller: OwnerController
    tree: GitTree
    sleep: Callable[[float], None] = time.sleep

    @classmethod
    def load(
        cls, state: Path, release_state: Path, primary: Path, ci_window: Path | None
    ) -> Delivery:
        app = App(state)
        read = app.client(READ)
        owner = OwnerDecisions(state / "owner-approval.pub")
        # A private mirror: never contend with the controller's Git locks.
        tree = GitTree(mirror(state / "owner-merge" / "mirror.git"))
        local_ci = EvidenceOnly(ci_window) if ci_window and ci_window.is_dir() else None
        controller = OwnerController(
            read,
            app.client(MERGE),
            Checks(read, app.client(CHECKS), app.id),
            Registry(read, app.client(ISSUES), app.bot, owner),
            tree,
            owner,
            lambda: True,
            owner_authorization(state),
            local_ci=local_ci,
        )
        return cls(state, release_state, primary, ci_window, controller, tree)

    @property
    def read(self) -> GitHub:
        return self.controller.read

    @property
    def journal(self) -> Journal:
        return Journal(self.state / "owner-merge")

    def autonomous(self) -> str:
        active = (self.state / "active").is_file()
        paused = (self.state / "pause").exists()
        health = read_state(self.state / "controller-status.json")
        last = health.get("last_success_at")
        when = datetime.fromtimestamp(last, UTC).isoformat(timespec="seconds") if last else "never"
        mode = "paused" if paused else ("active" if active else "shadow")
        return f"{mode}; last reconciliation {when}; last error {health.get('last_error')}"

    def preview(self, number: int) -> Preview:
        """Read authoritative GitHub state and run the canonical gates. Raises Outcome."""
        try:
            pull = self.read.get(f"/pulls/{number}")
            if pull.get("merged"):
                found = inspect_outcome(self.read, number, pull["head"]["sha"])
                assert found is not None
                raise found
            base = self.controller.base()
            self.read.git_fetch(self.tree.path, f"refs/heads/{MAIN}")
            fetch_head(self.read, self.tree, pull)
            rules_local = self.controller.verify_rules()
            self.controller.local_mode = rules_local
            candidate = self.controller.evaluate(pull, base)
            if not candidate.current:
                raise Outcome(
                    POLICY_BLOCKED,
                    f"BRANCH_BEHIND: PR #{number} was reviewed against {candidate.branch_base[:12]}"
                    f", not live main {base[:12]}. Update the branch "
                    f"(`gh pr update-branch {number}`). {MERGE_ON_GITHUB}",
                )
            comments = self.controller.registry.comments(number)
            review = read_review(self.read, self.tree, pull, base, comments)
            details = {**review.details(self.tree), **review.links()}
            checks = check_states(self.read, pull["head"]["sha"])
        except GitHubError as error:
            if unreachable(error):
                raise Outcome(
                    GITHUB_UNREACHABLE,
                    f"{error}. Nothing was merged. Rerun when GitHub is reachable.",
                ) from error
            raise Outcome(POLICY_BLOCKED, f"{error}. Nothing was merged.") from error
        except (OSError, subprocess.SubprocessError) as error:
            raise Outcome(
                GITHUB_UNREACHABLE,
                f"Could not fetch from GitHub ({type(error).__name__}). Nothing was merged.",
            ) from error
        except Blocked as error:
            raise Outcome(classify(error), f"{error}. Nothing was merged.") from error
        notes = []
        if (self.state / "pause").exists():
            notes.append("Autonomous delivery is paused; this owner merge proceeds independently.")
        if pull.get("auto_merge"):
            notes.append("GitHub native auto-merge is armed; the controller will cancel it.")
        return Preview(pull, base, candidate, details, checks, rules_local, notes)

    def reconcile_previous(self, number: int) -> Outcome | None:
        """Resolve an earlier attempt whose write outcome is unknown, before any new write."""
        previous = self.journal.read(number)
        if previous.get("status") not in UNRESOLVED:
            return None
        try:
            found = inspect_outcome(self.read, number, str(previous["head"]))
        except GitHubError as error:
            raise Outcome(
                OUTCOME_UNKNOWN,
                f"An earlier merge request for {previous['head'][:12]} has no confirmed outcome "
                f"and GitHub is still unreachable ({error}). Nothing was resent.",
            ) from error
        if found is not None:
            return found
        self.journal.record(
            number,
            "NOT_MERGED",
            "GitHub shows the earlier unknown request did not merge; revalidating.",
        )
        return None

    def execute(self, number: int, authorization: Authorization) -> Outcome:
        with self.journal.lease() as leased:
            if not leased:
                raise Outcome(IN_PROGRESS, "Another owner merge is running. Nothing was sent.")
            if (done := self.reconcile_previous(number)) is not None:
                return done
            preview = self.preview(number)
            candidate = preview.candidate
            if not authorization.valid(number, candidate.head, candidate.base, time.time()):
                raise Outcome(
                    STALE_HEAD,
                    "The PR head or main changed, or the authorization expired, after it "
                    "was confirmed. Nothing was merged; review the new state and run again.",
                )
            audit = {
                "head": candidate.head,
                "base": candidate.base,
                "risk": candidate.risk,
                "ci": preview.ci_mode,
                "owner_authorization": candidate.authorization or "not required (routine)",
                "assessment_id": candidate.assessment_id,
                "initiated_by": {
                    "method": authorization.method,
                    "identity": authorization.identity,
                },
                "started_at": now(),
            }
            lock = self.state / "reconcile.lock"
            with opportunistic(lock, LOCK_WAIT, self.sleep) as exclusive:
                try:
                    self.controller.ready(candidate)
                except Blocked as error:
                    raise Outcome(
                        classify(error), f"{error}. Nothing was merged.", **audit
                    ) from error
                except GitHubError as error:
                    status = GITHUB_UNREACHABLE if unreachable(error) else POLICY_BLOCKED
                    raise Outcome(
                        status, f"{error} before the merge. Nothing was merged."
                    ) from error
                self.journal.record(
                    number, MERGE_REQUESTED, "Sending the conditional merge.", **audit
                )
                outcome = self.write(candidate, audit)
                if exclusive and outcome.status == MERGED:
                    outcome.facts["main_sync"] = self.sync(outcome.facts["merge_sha"])
            return outcome

    def write(self, candidate: Candidate, audit: dict[str, Any]) -> Outcome:
        number, head = candidate.number, candidate.head
        try:
            sha = self.controller.submit(candidate)
        except GitHubError as error:
            if error.status in {0, 500, 502, 503, 504}:
                return self.after_unknown(number, head, error)
            code = {409: STALE_HEAD, 405: POLICY_BLOCKED}.get(error.status, POLICY_BLOCKED)
            if error.status in {405, 409, 422}:
                try:
                    found = inspect_outcome(self.read, number, head)
                except GitHubError:
                    found = None
                if found is not None:
                    return found
            if error.status == 429:
                code = GITHUB_UNREACHABLE
            raise Outcome(
                code, f"GitHub refused the merge ({error}). Nothing was merged.", **audit
            ) from error
        except Blocked as error:
            return self.after_unknown(number, head, error)
        return Outcome(MERGED, f"PR #{number} merged at {sha}.", merge_sha=sha)

    def after_unknown(self, number: int, head: str, error: Exception) -> Outcome:
        """Never resend: look at GitHub to learn what the single write did."""
        for attempt in range(3):
            try:
                found = inspect_outcome(self.read, number, head)
            except GitHubError:
                self.sleep(5 * (attempt + 1))
                continue
            if found is not None:
                return Outcome(MERGED, found.detail, **found.facts)
            raise Outcome(
                POLICY_BLOCKED,
                f"GitHub did not merge PR #{number} ({error}). Rerun to revalidate.",
            )
        raise Outcome(
            OUTCOME_UNKNOWN,
            f"The merge request was sent but GitHub's answer was lost ({error}). Do not "
            f"merge again. Run `make owner-merge-status PR={number}` when GitHub is "
            "reachable to see whether the merge happened.",
        )

    def sync(self, sha: str) -> str:
        from scripts.pr_main_sync import MainSync

        try:
            self.read.git_fetch(self.tree.path, f"refs/heads/{MAIN}", timeout=30)
            outcome = MainSync(
                self.primary, self.tree.path, self.state, self.release_state
            ).observe(sha, fetched=True)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            return f"not attempted ({type(error).__name__}); the controller retries next cycle"
        return outcome or "UP_TO_DATE"


def check_states(read: GitHub, head: str) -> dict[str, str]:
    runs = read.get(f"/commits/{head}/check-runs?per_page=100")["check_runs"]
    latest: dict[str, str] = {}
    for run in sorted(runs, key=lambda row: row["id"]):
        output = run.get("output") or {}
        latest[run["name"]] = (
            f"{run.get('conclusion') or run['status']}: {output.get('summary') or ''}"
        )
    return latest


def mirror(path: Path) -> Path:
    if not (path / "HEAD").is_file():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        subprocess.run(["git", "init", "--bare", "--quiet", str(path)], check=True, timeout=30)
    return path


# -- terminal adapter -------------------------------------------------------------


def show(preview: Preview, delivery: Delivery) -> None:
    pull, details, candidate = preview.pull, preview.details, preview.candidate
    files = details["files"]
    print(f"\nMERGE PR #{candidate.number}: {pull['title']}")
    print(f"  author        {details['author']}")
    print(f"  head          {candidate.head}")
    print(f"  live main     {candidate.base}")
    print(f"  risk          {candidate.risk}")
    print(f"  review        assessment comment {candidate.assessment_id} is current for this head")
    print(f"  CI mode       {preview.ci_mode}")
    print(f"  owner auth    {candidate.authorization or 'not required (routine change)'}")
    print("  follow-ups    none blocking")
    print(f"  mergeable     {pull['mergeable']} ({pull.get('mergeable_state', 'unknown')})")
    print(f"  autonomous    {delivery.autonomous()}")
    for name in (GATE, INDEPENDENT_GATE):
        if name in preview.checks:
            print(f"  {name}: {preview.checks[name][:200]}")
    migrations = [path for path in files if path.startswith("infrastructure/migrations/")]
    print(f"  files ({len(files)}):")
    for path in files[:40]:
        print(f"    {path}")
    if len(files) > 40:
        print(f"    … {len(files) - 40} more: {details['diff']}")
    print(
        "  release       the release agent deploys the merge commit after its own backup, "
        "migration classification and probes"
        + (f"; migrations: {', '.join(migrations)}" if migrations else "; no migrations")
    )
    for line in preview.notes:
        print(f"  note          {line}")
    print()


def watch(delivery: Delivery, number: int, sha: str, wait: int) -> tuple[str, str]:
    deadline = time.monotonic() + wait
    last = ""
    while True:
        state, detail = deployment(delivery.release_state, sha)
        if detail != last:
            print(f"  deployment  {state}: {detail}")
            last = detail
        if state != DEPLOYMENT_PENDING or time.monotonic() >= deadline:
            delivery.journal.record(number, state, detail, merge_sha=sha)
            return state, detail
        delivery.sleep(15)


def ssh_authorization(delivery: Delivery, preview: Preview) -> Authorization:
    from scripts.pr_owner_cli import Paths, confirm, key_custody, sign

    paths = Paths(delivery.state.parent)
    key, pinned = paths.owner_key(), delivery.state / "owner-approval.pub"
    if problems := key_custody(key, pinned):
        raise Outcome(POLICY_BLOCKED, "Owner SSH authorization unavailable: " + "; ".join(problems))
    number, head = preview.candidate.number, preview.candidate.head
    confirm(f"Type `merge {number}` to merge exactly {head[:12]} into main: ", f"merge {number}")
    issued = int(time.time())
    message = intent_message(number, head, preview.base, issued)
    signature = sign(key, message)
    if not OwnerDecisions(pinned).verify(message, signature):
        raise Outcome(POLICY_BLOCKED, "The signature does not verify against the pinned owner key")
    fingerprint = subprocess.run(
        ["ssh-keygen", "-l", "-f", str(pinned)], capture_output=True, text=True, timeout=10
    ).stdout.split()[1:2]
    identity = f"{os.environ.get('USER', 'owner')} {fingerprint[0] if fingerprint else 'owner key'}"
    return Authorization("SSH", number, head, preview.base, issued, identity, signature)


def merge_command(delivery: Delivery, number: int, wait: int) -> int:
    from scripts.pr_owner_cli import require_owner_terminal

    require_owner_terminal()
    print(f"Reading PR #{number} and live main from GitHub…")
    try:
        if (done := delivery.reconcile_previous(number)) is not None:
            raise done
        preview = delivery.preview(number)
        show(preview, delivery)
        authorization = ssh_authorization(delivery, preview)
        result = delivery.execute(number, authorization)
    except Outcome as outcome:
        result = outcome
    return report(delivery, number, result, wait)


def report(delivery: Delivery, number: int, outcome: Outcome, wait: int) -> int:
    facts = {k: v for k, v in outcome.facts.items() if k != "main_sync"}
    if outcome.status not in {IN_PROGRESS}:
        delivery.journal.record(number, outcome.status, outcome.detail, **facts)
    print(f"{outcome.status}: {outcome.detail}")
    if "main_sync" in outcome.facts:
        print(f"  local main  {outcome.facts['main_sync']} (governed fast-forward only)")
    sha = outcome.facts.get("merge_sha")
    if outcome.status in {MERGED, ALREADY_MERGED} and sha:
        state, _ = watch(delivery, number, sha, wait)
        print(RECOVERY.format(pr=number))
        return 0 if state != DEPLOYMENT_FAILED else 4
    return EXIT.get(outcome.status, 2)


def status_command(delivery: Delivery, number: int) -> int:
    record = delivery.journal.read(number)
    print(f"Owner merge status for PR #{number}")
    if not record:
        print("  No owner merge has been attempted for this PR.")
    for key in ("status", "detail", "head", "base", "merge_sha", "risk", "ci", "updated_at"):
        if key in record:
            print(f"  {key:<12}{record[key]}")
    if by := record.get("initiated_by"):
        print(f"  {'initiated':<12}{by.get('method')} by {by.get('identity')}")
    print(f"  {'autonomous':<12}{delivery.autonomous()}")
    sha = github_status(delivery, number, str(record.get("head", ""))) or record.get("merge_sha")
    if sha:
        state, detail = deployment(delivery.release_state, str(sha))
        print(f"  {'deployment':<12}{state}: {detail}")
        sync = read_state(delivery.state / "main-sync.json")
        local = sync.get("reason") or sync.get("local_sha")
        print(f"  {'local main':<12}{sync.get('outcome')}: {local}")
    return 0


def github_status(delivery: Delivery, number: int, head: str) -> str | None:
    """Print GitHub's authoritative merge state; return the merge SHA if merged."""
    try:
        found = inspect_outcome(delivery.read, number, head)
    except GitHubError as error:
        print(f"  {'github':<12}{GITHUB_UNREACHABLE}: {error}")
        return None
    except Outcome as outcome:
        print(f"  {'github':<12}{outcome}")
        return None
    if found is None:
        print(f"  {'github':<12}open and not merged")
        return None
    print(f"  {'github':<12}{found}")
    return str(found.facts["merge_sha"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--release-state", type=Path, required=True)
    parser.add_argument("--primary", type=Path, required=True)
    parser.add_argument("--ci-window", type=Path)
    parser.add_argument("--wait", type=int, default=DEPLOY_WAIT)
    parser.add_argument("command", choices=["merge", "status"])
    parser.add_argument("number", type=int)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        delivery = Delivery.load(args.state, args.release_state, args.primary, args.ci_window)
        if args.command == "merge":
            code = merge_command(delivery, args.number, args.wait)
        else:
            code = status_command(delivery, args.number)
    except KeyboardInterrupt:
        print("\nInterrupted. Check `make owner-merge-status PR=…` before doing anything else.")
        code = 130
    except (GitHubError, OSError, ValueError, RuntimeError) as error:
        print(f"owner-merge: {error}", file=sys.stderr)
        code = 2
    raise SystemExit(code)


if __name__ == "__main__":
    main()
