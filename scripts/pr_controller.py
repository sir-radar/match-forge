"""Evaluate PRs from trusted host code and issue at most one Git mutation per cycle."""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlencode

from scripts.pr_assessment import GATE, MAIN, Blocked, clock, require_complete, submitted_assessment
from scripts.pr_follow_ups import Registry
from scripts.pr_github import GitHub, GitHubError
from scripts.pr_policy import GitTree, OwnerDecisions, decision

DETERMINISTIC = "Deterministic checks"
ACTIONS_APP = 15368
PAUSE = "matchforge:pause"
UPDATE_WAIT_SECONDS = 300


@dataclasses.dataclass(frozen=True)
class Candidate:
    number: int
    head: str
    base: str
    branch_base: str
    assessment_id: int
    ci: tuple[int, int]
    risk: str

    @property
    def current(self) -> bool:
        return self.base == self.branch_base


class Checks:
    def __init__(self, read: GitHub, write: GitHub, app_id: int) -> None:
        self.read, self.write, self.app_id = read, write, app_id

    def latest(self, head: str) -> dict[str, Any] | None:
        result = self.read.get(
            f"/commits/{head}/check-runs?{urlencode({'check_name': GATE, 'app_id': self.app_id})}"
        )
        runs = [run for run in result["check_runs"] if run["app"]["id"] == self.app_id]
        return max(runs, key=lambda run: run["id"], default=None)

    def publish(
        self,
        head: str,
        summary: str,
        *,
        success: bool = False,
        previous: dict[str, Any] | None = None,
    ) -> None:
        conclusion = "success" if success else "failure"
        if previous is None:
            previous = self.latest(head)
        if (
            previous
            and previous["output"]["summary"] == summary
            and previous["conclusion"] == conclusion
        ):
            return
        body = {
            "name": GATE,
            "head_sha": head,
            "status": "completed",
            "conclusion": conclusion,
            "completed_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "output": {"title": GATE, "summary": summary},
        }
        if previous:
            del body["head_sha"]
            self.write.write("PATCH", f"/check-runs/{previous['id']}", body)
        else:
            self.write.write("POST", "/check-runs", body)


def deterministic_ci(read: GitHub, pull: dict[str, Any]) -> tuple[int, int]:
    head, branch = pull["head"]["sha"], pull["head"]["ref"]
    query = urlencode(
        {"head_sha": head, "branch": branch, "event": "pull_request", "per_page": 100}
    )
    runs = read.get(f"/actions/workflows/ci.yml/runs?{query}")["workflow_runs"]
    latest = max(
        (
            run
            for run in runs
            if (run["head_sha"], run["head_branch"], run["event"], run["path"])
            == (head, branch, "pull_request", ".github/workflows/ci.yml")
        ),
        key=lambda run: run["run_number"],
        default=None,
    )
    if latest is None or latest["status"] != "completed":
        raise Blocked("CI_WAITING: waiting for Deterministic checks on this head")
    run_id, attempt = latest["id"], latest["run_attempt"]
    if latest["conclusion"] != "success":
        raise Blocked(f"CI_FAILED: inspect Actions run {run_id}, attempt {attempt}")
    jobs = read.get(f"/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")["jobs"]
    gates = [
        job
        for job in jobs
        if (job["name"], job["head_sha"], job["run_id"]) == (DETERMINISTIC, head, run_id)
    ]
    if len(gates) != 1 or gates[0]["conclusion"] != "success":
        raise Blocked(f"CI_FAILED: required aggregate missing or failed in Actions run {run_id}")
    current = read.get(f"/actions/runs/{run_id}")
    if (current["run_attempt"], current["status"]) != (attempt, "completed"):
        raise Blocked("CI_WAITING: required CI is being rerun")
    return run_id, attempt


def required_rules(read: GitHub, app_id: int) -> None:
    rules = read.get(f"/rules/branches/{MAIN}")
    strict = {
        (entry["context"], entry.get("integration_id"))
        for rule in rules
        if rule["type"] == "required_status_checks"
        and rule["parameters"]["strict_required_status_checks_policy"]
        for entry in rule["parameters"]["required_status_checks"]
    }
    required = {(DETERMINISTIC, ACTIONS_APP), (GATE, app_id)}
    kinds = {rule["type"] for rule in rules}
    expected = {"deletion", "non_fast_forward", "pull_request", "update"}
    if not required.issubset(strict) or not expected.issubset(kinds):
        raise Blocked("RULESET_NOT_ACTIVE: restore strict, source-bound checks and protected main")
    pull_rules = [rule["parameters"] for rule in rules if rule["type"] == "pull_request"]
    if not any(
        rule["allowed_merge_methods"] == ["merge"] and rule["required_approving_review_count"] == 0
        for rule in pull_rules
    ):
        raise Blocked("RULESET_NOT_ACTIVE: verify merge-commit and automated review settings")


class Controller:
    def __init__(
        self,
        read: GitHub,
        writer: GitHub,
        checks: Checks,
        registry: Registry,
        tree: GitTree,
        owner: OwnerDecisions,
        active: Callable[[], bool],
    ) -> None:
        self.read, self.writer = read, writer
        self.checks, self.registry, self.tree, self.owner = checks, registry, tree, owner
        self.active = active

    def base(self) -> str:
        return str(self.read.get(f"/git/ref/heads/{MAIN}")["object"]["sha"])

    def evaluate(self, pull: dict[str, Any], base: str) -> Candidate:
        number, head = pull["number"], pull["head"]["sha"]
        if pull["draft"] or pull["state"] != "open" or pull["base"]["ref"] != MAIN:
            raise Blocked("PR_NOT_READY: mark the pull request ready against main")
        if any(label["name"] == PAUSE for label in pull["labels"]):
            raise Blocked("PR_PAUSED: remove the matchforge:pause label to resume")
        if not pull["head"]["repo"] or pull["head"]["repo"]["id"] != pull["base"]["repo"]["id"]:
            raise Blocked("FORK_NOT_SUPPORTED: use an authorized branch in this repository")
        comments = self.registry.comments(number)
        review, record = submitted_assessment(pull, comments)
        self.read.git_fetch(self.tree.path, f"refs/pull/{number}/head")
        branch_base = self.tree.reviewed(review, head, base)
        risk = self.tree.risk(branch_base, head)
        if review["risk"] != risk:
            raise Blocked(f"RISK_MISMATCH: publish a {risk} assessment")
        self.registry.sync_all(review["follow_ups"], number, head)
        require_complete(review)
        if blocked := self.registry.blockers_for_pr(number):
            raise Blocked(f"FOLLOW_UP_BLOCKING: verify completion in Issues {blocked}")
        if pull["mergeable"] is False:
            raise Blocked(
                f"MERGE_CONFLICT: {self.tree.conflicts(base, head)} Resolve and re-review."
            )
        # GitHub's PR payload can retain the original base SHA after main moves.
        # The live ref and reviewed Git ancestry already establish freshness.
        if pull["mergeable"] is not True:
            raise Blocked("GITHUB_PENDING: waiting for GitHub's mergeability calculation")
        ci = deterministic_ci(self.read, pull)
        binding = f"{head}\n{base}"
        # An upstream-only update can proceed before its new head exists. The
        # owner must sign the exact fresh head and base before merge.
        if (
            risk == "HIGH"
            and branch_base == base
            and not self.owner.accepts(decision("approve", str(number), binding), comments)
        ):
            raise Blocked(
                "OWNER_APPROVAL_REQUIRED: publish a signed decision for this head and base"
            )
        return Candidate(number, head, base, branch_base, record["id"], ci, risk)

    def cancel_native(self, pull: dict[str, Any]) -> None:
        if not pull.get("auto_merge"):
            return
        result = self.writer.request(
            "POST",
            "/graphql",
            {
                "query": "mutation($id:ID!){disablePullRequestAutoMerge(input:{pullRequestId:$id})"
                "{pullRequest{id}}}",
                "variables": {"id": pull["node_id"]},
            },
        )
        if "errors" in result:
            raise Blocked("AUTO_MERGE_CANCEL_FAILED: cancel GitHub's armed request and reconcile")

    def enabled(self) -> bool:
        return self.active() and self.writer.get("")["allow_auto_merge"] is True

    def cycle(self) -> str:
        base = self.base()
        self.read.git_fetch(self.tree.path, f"refs/heads/{MAIN}")
        pulls = list(
            self.read.pages("/pulls", state="open", base=MAIN, sort="created", direction="asc")
        )
        live = self.enabled()
        if live:
            required_rules(self.read, self.checks.app_id)
        ready, waiting = self.find_candidates(pulls, base, live)
        if not live:
            return "Validated without merging (paused or shadow mode)."
        for candidate in ready:
            if candidate.current:
                return self.merge(candidate)
        if ready and not waiting:
            return self.update(ready[0])
        return "No eligible merge or branch update."

    def find_candidates(
        self, pulls: list[dict[str, Any]], base: str, live: bool
    ) -> tuple[list[Candidate], bool]:
        ready = []
        waiting = False
        for listed in pulls:
            pull = self.read.get(f"/pulls/{listed['number']}")
            head = pull["head"]["sha"]
            try:
                self.cancel_native(pull)
                candidate = self.evaluate(pull, base)
                ready.append(candidate)
                if candidate.current:
                    self.pass_gate(candidate)
                elif self.pending_update(candidate):
                    waiting = True
                else:
                    self.checks.publish(
                        head, "BRANCH_BEHIND: waiting for a serialized branch update"
                    )
            except Blocked as error:
                message = str(error)
                self.checks.publish(head, message)
                waiting |= message.startswith(("CI_WAITING:", "GITHUB_PENDING:"))
            except GitHubError:
                self.checks.publish(
                    head, "API_RETRY: GitHub request failed; reconciling on the next cycle"
                )
                raise
            if live and ready and ready[-1].current:
                break
        return ready, waiting

    def pass_gate(self, candidate: Candidate) -> None:
        run, attempt = candidate.ci
        self.checks.publish(
            candidate.head,
            f"Assessment comment {candidate.assessment_id} applies to `{candidate.head}` "
            f"against `{candidate.base}`. Issue synchronization passed. "
            f"Deterministic checks passed in Actions run {run}, attempt {attempt}.",
            success=True,
        )

    def pending_update(self, candidate: Candidate) -> bool:
        latest = self.checks.latest(candidate.head)
        return bool(
            latest
            and latest["output"]["summary"] == self.update_summary(candidate)
            and time.time() - clock(latest["completed_at"]).timestamp() < UPDATE_WAIT_SECONDS
        )

    def update_summary(self, candidate: Candidate) -> str:
        return f"UPDATE_REQUESTED: waiting for GitHub to integrate `{candidate.base}`"

    def refresh(self, candidate: Candidate) -> None:
        if not self.enabled() or self.base() != candidate.base:
            raise Blocked("STALE_DECISION: policy or main changed; reconciling before mutation")
        required_rules(self.read, self.checks.app_id)
        pull = self.read.get(f"/pulls/{candidate.number}")
        # Fresh API responses for mutable evidence. A new registry discards the
        # discovery cycle's cached comments and Issue state.
        self.registry = Registry(
            self.registry.read, self.registry.write, self.registry.bot, self.registry.approvals
        )
        if self.evaluate(pull, candidate.base) != candidate:
            raise Blocked("STALE_DECISION: the pull request or required evidence changed")

    def update(self, candidate: Candidate) -> str:
        self.refresh(candidate)
        if self.pending_update(candidate):
            return f"PR #{candidate.number} already has an update in flight."
        self.checks.publish(candidate.head, self.update_summary(candidate))
        self.writer.write(
            "PUT", f"/pulls/{candidate.number}/update-branch", {"expected_head_sha": candidate.head}
        )
        return f"Requested the branch update for PR #{candidate.number}."

    def merge(self, candidate: Candidate) -> str:
        self.refresh(candidate)
        self.pass_gate(candidate)
        result = self.writer.write(
            "PUT",
            f"/pulls/{candidate.number}/merge",
            {"sha": candidate.head, "merge_method": "merge"},
        )
        if not result.get("merged"):
            raise Blocked("MERGE_REJECTED: GitHub did not merge; rechecking the rules and head")
        return f"Merged PR #{candidate.number} at {result['sha']}."


def event_cursor(read: GitHub) -> int:
    try:
        response = read.get(f"/actions/workflows/{quote('pr-delivery-events.yml')}/runs?per_page=1")
    except GitHubError as error:
        if error.status == 404:
            return 0
        raise
    return max((run["id"] for run in response["workflow_runs"]), default=0)
