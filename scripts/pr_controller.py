"""Evaluate PRs from trusted host code and issue at most one Git mutation per cycle."""

from __future__ import annotations

import dataclasses
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlencode

from scripts.actions_attempt import actions_budget_refusal
from scripts.pr_assessment import GATE, MAIN, REPOSITORY, Blocked, require_complete
from scripts.pr_ci_window import LocalVerification, Verification
from scripts.pr_follow_ups import Registry
from scripts.pr_freshness import Freshness, eligible
from scripts.pr_github import GitHub, GitHubError
from scripts.pr_owner_auth import OwnerAuthority
from scripts.pr_policy import GitTree, OwnerDecisions
from scripts.pr_review import Review, fetch_head, read_review

DETERMINISTIC = "Deterministic checks"
ACTIONS_APP = 15368
INDEPENDENT_GATE = "MatchForge Owner Authorization"


@dataclasses.dataclass(frozen=True)
class OwnerAuthorizationMode:
    """Public, non-secret pin of the isolated authority, from the delivery state."""

    app_id: int
    active: bool


@dataclasses.dataclass(frozen=True)
class Candidate:
    number: int
    head: str
    base: str
    branch_base: str
    assessment_id: int
    ci: tuple[int, int] | Verification
    risk: str
    authorization: str = ""

    @property
    def current(self) -> bool:
        return self.base == self.branch_base


class Checks:
    def __init__(self, read: GitHub, write: GitHub, app_id: int, name: str = GATE) -> None:
        self.read, self.write, self.app_id, self.name = read, write, app_id, name

    def latest(self, head: str) -> dict[str, Any] | None:
        query = urlencode({"check_name": self.name, "app_id": self.app_id})
        result = self.read.get(f"/commits/{head}/check-runs?{query}")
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
            "name": self.name,
            "head_sha": head,
            "status": "completed",
            "conclusion": conclusion,
            "completed_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "output": {"title": self.name, "summary": summary},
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
    jobs = read.get(f"/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")["jobs"]
    exact = [job for job in jobs if (job["head_sha"], job["run_id"]) == (head, run_id)]
    if latest["conclusion"] != "success":
        if actions_budget_refusal(
            exact, lambda job_id: read.get(f"/check-runs/{job_id}/annotations?per_page=100")
        ):
            raise Blocked(f"CI_BUDGET_BLOCKED: Actions refused run {run_id}, attempt {attempt}")
        raise Blocked(f"CI_FAILED: inspect Actions run {run_id}, attempt {attempt}")
    gates = [job for job in exact if job["name"] == DETERMINISTIC]
    if len(gates) != 1 or gates[0]["conclusion"] != "success":
        raise Blocked(f"CI_FAILED: required aggregate missing or failed in Actions run {run_id}")
    current = read.get(f"/actions/runs/{run_id}")
    if (current["run_attempt"], current["status"]) != (attempt, "completed"):
        raise Blocked("CI_WAITING: required CI is being rerun")
    return run_id, attempt


def required_rules(
    read: GitHub, app_id: int, approval_app: int | None = None, *, allow_local: bool = False
) -> bool:
    rules = read.get(f"/rules/branches/{MAIN}")
    strict = {
        (entry["context"], entry.get("integration_id"))
        for rule in rules
        if rule["type"] == "required_status_checks"
        and rule["parameters"]["strict_required_status_checks_policy"]
        for entry in rule["parameters"]["required_status_checks"]
    }
    hosted = (DETERMINISTIC, ACTIONS_APP) in strict
    configured = any(
        entry["context"] == DETERMINISTIC
        for rule in rules
        if rule["type"] == "required_status_checks"
        for entry in rule["parameters"]["required_status_checks"]
    )
    local = allow_local and not configured
    required = {(GATE, app_id)}
    if approval_app is not None:
        required.add((INDEPENDENT_GATE, approval_app))
    kinds = {rule["type"] for rule in rules}
    expected = {"deletion", "non_fast_forward", "pull_request", "update"}
    if not (hosted or local) or not required.issubset(strict) or not expected.issubset(kinds):
        raise Blocked("RULESET_NOT_ACTIVE: restore strict, source-bound checks and protected main")
    pull_rules = [rule["parameters"] for rule in rules if rule["type"] == "pull_request"]
    if not any(
        rule["allowed_merge_methods"] == ["merge"] and rule["required_approving_review_count"] == 0
        for rule in pull_rules
    ):
        raise Blocked("RULESET_NOT_ACTIVE: verify merge-commit and automated review settings")
    return local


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
        authority: OwnerAuthorizationMode | None = None,
        local_ci: LocalVerification | None = None,
        observe_main: Callable[[str, bool], None] | None = None,
        freshness: Freshness | None = None,
        progress: Callable[[str, int | None], None] | None = None,
    ) -> None:
        self.read, self.writer = read, writer
        self.checks, self.registry, self.tree, self.owner = checks, registry, tree, owner
        self.active, self.local_ci = active, local_ci
        self.local_mode: bool | None = None
        self.observe_main, self.freshness = observe_main, freshness
        self.authority = authority
        self.progress = progress or (lambda phase, number: None)
        if authority is not None and authority.app_id == checks.app_id:
            raise ValueError("Owner authorization and delivery checks need distinct GitHub Apps")

    def base(self) -> str:
        return str(self.read.get(f"/git/ref/heads/{MAIN}")["object"]["sha"])

    def evaluate(self, pull: dict[str, Any], base: str) -> Candidate:
        number, head = pull["number"], pull["head"]["sha"]
        review = read_review(self.read, self.tree, pull, base, self.registry.comments(number))
        branch_base, risk = review.branch_base, review.risk
        self.registry.sync_all(review.assessment["follow_ups"], number, head)
        require_complete(review.assessment)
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
        self.release_safety(base, head)
        ci = self.verification(pull, base, head)
        authorization = (
            self.authorization(review, base) if risk == "HIGH" and branch_base == base else ""
        )
        return Candidate(
            number, head, base, branch_base, review.comment_id, ci, risk, authorization
        )

    def release_safety(self, base: str, head: str) -> None:
        """Refuse a merge the release agent would refuse to deploy.

        The migration release rules need only local Git objects, so they apply in
        every CI mode, including an owner-signed CI_NONBLOCKING window (#410).
        """
        problems = self.tree.release_problems(base, head)
        if problems:
            first = problems[0]
            more = f" (+{len(problems) - 1} more)" if len(problems) > 1 else ""
            raise Blocked(
                f"MIGRATION_RELEASE_UNSAFE: {first['path']}:{first['line']} {first['message']}"
                f"{more} Fix the migration so the release agent can deploy it."
            )

    def verification(
        self, pull: dict[str, Any], base: str, head: str
    ) -> tuple[int, int] | Verification:
        # During the window GitHub no longer requires the hosted check, so local
        # evidence for the merge preview into live main replaces it entirely.
        # Keying on main lets the same evidence cover update-branch and the merge.
        if self.local_ci is not None:
            if self.local_mode is None:  # One rules read per cycle, not per PR.
                self.local_mode = self.verify_rules()
            if self.local_mode:
                return self.local_ci.verify(self.tree, base, head)
        return deterministic_ci(self.read, pull)

    def authorization(self, review: Review, base: str) -> str:
        # One policy for both adapters, bound to the same exact review scope.
        # The delivery UID verifies SSH decisions itself. Passkey decisions
        # live only in the isolated authority, whose source-pinned check is
        # also strictly required by GitHub once activated.
        scope = review.scope(base, review.details(self.tree))
        resolved = OwnerAuthority(self.owner).resolve(scope, self.registry.comments(scope.number))
        if resolved is not None and resolved.kind == "reject":
            raise Blocked(
                f"OWNER_REJECTED: the owner rejected this exact review ({resolved.source})"
            )
        if self.authority is not None and self.authority.active:
            latest = Checks(self.read, self.read, self.authority.app_id, INDEPENDENT_GATE).latest(
                scope.head
            )
            summary = latest["output"]["summary"] if latest else ""
            if summary.startswith("OWNER_REJECTED:") and scope.fingerprint in summary:
                raise Blocked("OWNER_REJECTED: the owner rejected this exact review")
            if (
                latest
                and latest["conclusion"] == "success"
                and summary.startswith("OWNER_APPROVED:")
                and summary.endswith(scope.fingerprint)
            ):
                return f"Owner Authorization {summary.removeprefix('OWNER_APPROVED: ')}"
        if resolved is not None:
            return f"{resolved.source} approval of {scope.fingerprint}"
        raise Blocked(
            "OWNER_APPROVAL_REQUIRED: approve this exact review in Admin → Approvals "
            f"or with `make owner-approve PR={scope.number}`"
        )

    def verify_rules(self) -> bool:
        active = self.authority is not None and self.authority.active
        app_id = self.authority.app_id if active and self.authority else None
        allow_local = self.local_ci is not None and self.local_ci.authorized_time() is not None
        return required_rules(self.read, self.checks.app_id, app_id, allow_local=allow_local)

    def publish_gate(self, head: str, summary: str, *, success: bool = False) -> None:
        self.checks.publish(head, summary, success=success)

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
        self.progress("reading GitHub main", None)
        base = self.base()
        self.progress("fetching GitHub main", None)
        try:
            self.read.git_fetch(self.tree.path, f"refs/heads/{MAIN}")
        except (OSError, subprocess.SubprocessError):
            if self.observe_main:
                self.observe_main(base, False)
            raise
        if self.observe_main:
            self.observe_main(base, True)
        self.progress("listing open PRs", None)
        pulls = list(
            self.read.pages("/pulls", state="open", base=MAIN, sort="created", direction="asc")
        )
        live = self.enabled()
        current, updated = self.reconcile_branches(pulls, base, self.active())
        if updated:
            return updated
        if live:
            self.local_mode = self.verify_rules()
        for pull in current:
            candidate = self.discover(pull, base, live)
            if candidate and live:
                return self.merge(candidate)
        if not live:
            return "Validated without merging (paused or shadow mode)."
        return "No eligible merge or branch update."

    def reconcile_branches(
        self, listed_pulls: list[dict[str, Any]], base: str, live: bool
    ) -> tuple[list[dict[str, Any]], str]:
        current = []
        queued = []
        if self.freshness:
            self.freshness.prune({str(pull["number"]) for pull in listed_pulls})
        for listed in listed_pulls:
            self.progress("checking branch freshness", listed["number"])
            pull = self.read.get(f"/pulls/{listed['number']}")
            if not self.freshness:
                current.append(pull)
                continue
            state = self.branch_state(pull, base, live)
            if state == "UPDATE_QUEUED":
                queued.append(pull)
            elif state in {"CURRENT", "UPDATED"}:
                current.append(pull)
        if queued and self.freshness and self.active():
            rules = self.read.get(f"/rules/branches/{MAIN}")
            if not {"pull_request", "update", "non_fast_forward"}.issubset(
                rule["type"] for rule in rules
            ):
                raise Blocked("RULESET_NOT_ACTIVE: restore main branch protections before updating")
            self.progress("requesting branch update", queued[0]["number"])
            return current, self.freshness.update(queued[0], base, self.read, self.writer)
        return current, ""

    def branch_state(self, pull: dict[str, Any], base: str, live: bool) -> str:
        assert self.freshness is not None
        head = pull["head"]["sha"]
        self.cancel_native(pull)
        if not eligible(pull):
            reason = "PR is closed, paused, or outside the repository's main delivery route."
            self.freshness.record(pull, base, "HELD", reason)
            self.publish_gate(head, f"PR_HELD: {reason}")
            return "HELD"
        fetch_head(self.read, self.tree, pull)
        state = self.freshness.observe(pull, base, self.read, live)
        if state not in {"CURRENT", "UPDATED"}:
            self.publish_gate(head, f"{state}: branch freshness pending; see controller status.")
        return state

    def discover(self, pull: dict[str, Any], base: str, live: bool) -> Candidate | None:
        head = pull["head"]["sha"]
        self.progress("evaluating merge gates", pull["number"])
        try:
            candidate = self.evaluate(pull, base)
            if not candidate.current:
                self.publish_gate(head, "BRANCH_BEHIND: current main is required")
                return None
            self.publish_discovery_check(candidate, live)
        except Blocked as error:
            self.publish_gate(head, str(error))
            self.record_review(pull, str(error))
            return None
        except GitHubError:
            self.publish_gate(
                head, "API_RETRY: GitHub request failed; reconciling on the next cycle"
            )
            raise
        self.record_review(pull, "REVIEW_VALID")
        return candidate

    def record_review(self, pull: dict[str, Any], message: str) -> None:
        if self.freshness:
            prefix = message.partition(":")[0]
            state = prefix
            if prefix.startswith(("SELF_REVIEW_", "REVIEW_REFRESH_", "RISK_MISMATCH")):
                state = "AWAITING_NEW_ASSESSMENT"
            elif prefix == "OWNER_APPROVAL_REQUIRED":
                state = "AWAITING_OWNER_APPROVAL"
            self.freshness.review_state(pull["number"], state)

    def publish_discovery_check(self, candidate: Candidate, live: bool) -> None:
        if not live and isinstance(candidate.ci, Verification):
            self.publish_gate(candidate.head, "DELIVERY_PAUSED: live approvals are paused")
        else:
            self.pass_gate(candidate)

    def pass_gate(self, candidate: Candidate) -> None:
        if isinstance(candidate.ci, Verification):
            verification = candidate.ci.summary
        else:
            run, attempt = candidate.ci
            verification = f"Deterministic checks passed in Actions run {run}, attempt {attempt}."
        self.publish_gate(
            candidate.head,
            f"Assessment comment {candidate.assessment_id} applies to `{candidate.head}` "
            f"against `{candidate.base}`. "
            f"[Exact PR diff](https://github.com/{REPOSITORY}/compare/"
            f"{candidate.base}...{candidate.head}). Issue synchronization passed. "
            f"{verification} {candidate.authorization}",
            success=True,
        )

    def refresh(self, candidate: Candidate) -> None:
        if not self.enabled() or self.base() != candidate.base:
            raise Blocked("STALE_DECISION: policy or main changed; reconciling before mutation")
        self.verify_rules()
        pull = self.read.get(f"/pulls/{candidate.number}")
        # Fresh API responses for mutable evidence. A new registry discards the
        # discovery cycle's cached comments and Issue state.
        self.registry = Registry(
            self.registry.read, self.registry.write, self.registry.bot, self.registry.approvals
        )
        if self.evaluate(pull, candidate.base) != candidate:
            raise Blocked("STALE_DECISION: the pull request or required evidence changed")

    def merge(self, candidate: Candidate) -> str:
        self.ready(candidate)
        self.progress("merging", candidate.number)
        try:
            sha = self.submit(candidate)
        except GitHubError as error:
            if not error.uncertain:
                raise
            sha = str(self.confirm_merge(candidate)["sha"])
        if self.observe_main:
            try:
                self.read.git_fetch(self.tree.path, f"refs/heads/{MAIN}", timeout=15)
            except (OSError, subprocess.SubprocessError):
                self.observe_main(sha, False)
            else:
                self.observe_main(sha, True)
        return f"Merged PR #{candidate.number} at {sha}."

    def ready(self, candidate: Candidate) -> None:
        """Revalidate every gate and publish the passing gate immediately before merging.

        Shared by the scheduled controller and the owner's manual merge
        (`scripts.pr_owner_merge`), so both enforce one policy.
        """
        self.refresh(candidate)
        if isinstance(candidate.ci, Verification) and (
            self.local_ci is None or self.local_ci.authorized_time() is None
        ):
            message = "LOCAL_CI_EXPIRED: wait for the restored hosted checks"
            self.publish_gate(candidate.head, message)
            raise Blocked(message)
        if (
            isinstance(candidate.ci, Verification)
            and candidate.ci.policy
            and (self.local_ci is None or not self.local_ci.nonblocking_active(candidate.ci.policy))
        ):
            message = "CI_NONBLOCKING_ENDED: the signed nonblocking policy expired or changed"
            self.publish_gate(candidate.head, message)
            raise Blocked(message)
        self.pass_gate(candidate)

    def submit(self, candidate: Candidate) -> str:
        """The single conditional merge write, bound to the exact reviewed head."""
        result = self.writer.write(
            "PUT",
            f"/pulls/{candidate.number}/merge",
            {"sha": candidate.head, "merge_method": "merge"},
        )
        if not result.get("merged"):
            raise Blocked("MERGE_REJECTED: GitHub did not merge; rechecking the rules and head")
        return str(result["sha"])

    def confirm_merge(self, candidate: Candidate) -> dict[str, Any]:
        """Read GitHub's truth after an unconfirmed merge instead of sending it again."""
        self.progress("confirming unconfirmed merge", candidate.number)
        pull = self.read.get(f"/pulls/{candidate.number}")
        merged = pull.get("merged") and pull["head"]["sha"] == candidate.head
        if merged and pull.get("merge_commit_sha"):
            return {"merged": True, "sha": pull["merge_commit_sha"]}
        raise Blocked(
            f"MERGE_UNCONFIRMED: GitHub did not confirm PR #{candidate.number} at "
            f"{candidate.head}; it is not merged there, so the next cycle re-evaluates every gate"
        )


def event_cursor(read: GitHub, *, window: bool = False) -> int | str:
    if window:
        # Actions are suspended, so the signal workflow never runs. The newest
        # issue or PR update covers pushes, comments, reviews and Issue closure
        # in one request; local runner completion wakes the service directly.
        latest = read.get("/issues?state=all&sort=updated&direction=desc&per_page=1")
        return str(latest[0]["updated_at"]) if latest else ""
    try:
        response = read.get(f"/actions/workflows/{quote('pr-delivery-events.yml')}/runs?per_page=1")
    except GitHubError as error:
        if error.status == 404:
            return 0
        raise
    return max((run["id"] for run in response["workflow_runs"]), default=0)
