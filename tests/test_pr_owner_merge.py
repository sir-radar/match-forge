"""Owner manual merge (Issue #434): one write, exact head, safe outcomes under outages."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, cast

import pytest

from scripts import pr_owner_merge as om
from scripts.pr_assessment import Blocked
from scripts.pr_controller import Candidate, Controller
from scripts.pr_github import GitHubError
from scripts.pr_owner_cli import OwnerError

HEAD, BASE, OTHER, MERGE_SHA = "b" * 40, "a" * 40, "c" * 40, "d" * 40
NONE: Any = None
NUMBER = 429


class FakeRead:
    """Serves GitHub reads; an Exception value is raised, simulating an outage."""

    def __init__(self) -> None:
        self.urls: dict[str, Any] = {}

    def get(self, path: str) -> Any:
        value = self.urls[path.split("?")[0]]
        if isinstance(value, Exception):
            raise value
        return json.loads(json.dumps(value))


class FakeController:
    def __init__(self, read: FakeRead) -> None:
        self.read = read
        self.ready_error: Exception | None = None
        self.submit_error: Exception | None = None
        self.submitted: list[tuple[int, str]] = []
        self.on_submit: Any = None

    def ready(self, candidate: Candidate) -> None:
        if self.ready_error:
            raise self.ready_error

    def submit(self, candidate: Candidate) -> str:
        self.submitted.append((candidate.number, candidate.head))
        if self.on_submit:
            self.on_submit()
        if self.submit_error:
            raise self.submit_error
        return MERGE_SHA


def candidate(head: str = HEAD, base: str = BASE) -> Candidate:
    return Candidate(NUMBER, head, base, base, 77, (11, 1), "ROUTINE")


def open_pull() -> dict[str, Any]:
    return {"number": NUMBER, "state": "open", "merged": False, "head": {"sha": HEAD}}


def merged_pull(head: str = HEAD) -> tuple[dict[str, Any], dict[str, Any]]:
    pull = {
        "number": NUMBER,
        "state": "closed",
        "merged": True,
        "merge_commit_sha": MERGE_SHA,
        "merged_by": {"login": "app/matchforge-delivery-gate"},
        "head": {"sha": head},
    }
    return pull, {"parents": [{"sha": BASE}, {"sha": head}]}


def merged_on_github(read: FakeRead, head: str = HEAD) -> None:
    read.urls[f"/pulls/{NUMBER}"], read.urls[f"/commits/{MERGE_SHA}"] = merged_pull(head)


@pytest.fixture
def delivery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> om.Delivery:
    read = FakeRead()
    read.urls[f"/pulls/{NUMBER}"] = open_pull()
    controller = FakeController(read)
    state = tmp_path / "pr-delivery"
    state.mkdir()
    value = om.Delivery(
        state,
        tmp_path / "state.json",
        tmp_path,
        None,
        cast(Any, controller),
        NONE,
        lambda _s: None,
    )
    preview = om.Preview(open_pull(), BASE, candidate(), {"files": []}, {}, False)
    monkeypatch.setattr(value, "preview", lambda _number: preview)
    monkeypatch.setattr(value, "sync", lambda _sha: "FAST_FORWARDED")
    return value


def owner(head: str = HEAD, base: str = BASE, issued: float | None = None) -> om.Authorization:
    at = int(issued if issued is not None else time.time())
    return om.Authorization("SSH", NUMBER, head, base, at, "owner SHA256:test", "sig")


def fake(delivery: om.Delivery) -> FakeController:
    return cast(FakeController, cast(Any, delivery.controller))


def read_of(delivery: om.Delivery) -> FakeRead:
    return cast(FakeRead, cast(Any, delivery.read))


def test_merge_writes_once_with_exact_head_and_audits(delivery: om.Delivery) -> None:
    outcome = delivery.execute(NUMBER, owner())
    assert (outcome.status, outcome.facts["merge_sha"]) == (om.MERGED, MERGE_SHA)
    assert fake(delivery).submitted == [(NUMBER, HEAD)]
    audit = [
        json.loads(line)
        for line in (delivery.state / "owner-merge" / "audit.jsonl").read_text().splitlines()
    ]
    assert audit[-1]["status"] == om.MERGE_REQUESTED
    assert audit[-1]["initiated_by"] == {"method": "SSH", "identity": "owner SHA256:test"}
    assert (audit[-1]["head"], audit[-1]["base"], audit[-1]["risk"]) == (HEAD, BASE, "ROUTINE")


def test_timeout_after_successful_write_is_recognised_without_resending(
    delivery: om.Delivery,
) -> None:
    controller, read = fake(delivery), read_of(delivery)
    controller.submit_error = GitHubError("PUT", 0, "connection or response error")
    controller.on_submit = lambda: merged_on_github(read)
    outcome = delivery.execute(NUMBER, owner())
    assert (outcome.status, outcome.facts["merge_sha"]) == (om.MERGED, MERGE_SHA)
    assert len(controller.submitted) == 1


def test_unknown_outcome_blocks_every_new_write_until_github_answers(
    delivery: om.Delivery,
) -> None:
    controller, read = fake(delivery), read_of(delivery)
    controller.submit_error = GitHubError("PUT", 0)
    controller.on_submit = lambda: read.urls.update({f"/pulls/{NUMBER}": GitHubError("GET", 0)})
    with pytest.raises(om.Outcome) as unknown:
        delivery.execute(NUMBER, owner())
    assert unknown.value.status == om.OUTCOME_UNKNOWN
    delivery.journal.record(NUMBER, om.OUTCOME_UNKNOWN, "lost", head=HEAD)
    controller.submit_error, controller.on_submit = None, None
    # Still unreachable: nothing is resent.
    with pytest.raises(om.Outcome) as again:
        delivery.execute(NUMBER, owner())
    assert again.value.status == om.OUTCOME_UNKNOWN
    assert len(controller.submitted) == 1
    # GitHub recovers and shows the merge: report it, still without a write.
    merged_on_github(read)
    assert delivery.execute(NUMBER, owner()).status == om.ALREADY_MERGED
    assert len(controller.submitted) == 1


def test_unknown_outcome_that_did_not_merge_revalidates_then_writes(
    delivery: om.Delivery,
) -> None:
    delivery.journal.record(NUMBER, om.OUTCOME_UNKNOWN, "lost", head=HEAD)
    assert delivery.execute(NUMBER, owner()).status == om.MERGED
    statuses = [
        json.loads(line)["status"]
        for line in (delivery.state / "owner-merge" / "audit.jsonl").read_text().splitlines()
    ]
    assert statuses == [om.OUTCOME_UNKNOWN, "NOT_MERGED", om.MERGE_REQUESTED]


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (409, om.STALE_HEAD),
        (405, om.POLICY_BLOCKED),
        (422, om.POLICY_BLOCKED),
        (429, om.GITHUB_UNREACHABLE),
    ],
)
def test_github_refusals_are_definite_and_named(
    delivery: om.Delivery, status: int, expected: str
) -> None:
    fake(delivery).submit_error = GitHubError("PUT", status)
    with pytest.raises(om.Outcome) as refused:
        delivery.execute(NUMBER, owner())
    assert refused.value.status == expected
    assert "Nothing was merged" in refused.value.detail


def test_intervening_controller_merge_is_already_merged(delivery: om.Delivery) -> None:
    controller, read = fake(delivery), read_of(delivery)
    controller.submit_error = GitHubError("PUT", 405)
    controller.on_submit = lambda: merged_on_github(read)
    outcome = delivery.execute(NUMBER, owner())
    assert (outcome.status, outcome.facts["merged_by"]) == (
        om.ALREADY_MERGED,
        "app/matchforge-delivery-gate",
    )


@pytest.mark.parametrize(
    "authorization",
    [
        owner(head=OTHER),  # head moved after confirmation
        owner(base=OTHER),  # main moved (intervening merge)
        owner(issued=time.time() - om.INTENT_LIFETIME - 1),  # expired
    ],
)
def test_stale_or_expired_authorization_never_writes(
    delivery: om.Delivery, authorization: om.Authorization
) -> None:
    with pytest.raises(om.Outcome) as stale:
        delivery.execute(NUMBER, authorization)
    assert stale.value.status == om.STALE_HEAD
    assert fake(delivery).submitted == []


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (Blocked("FOLLOW_UP_BLOCKING: verify completion in Issues [12]"), om.POLICY_BLOCKED),
        (Blocked("MERGE_CONFLICT: docs/ci.md Resolve and re-review."), om.CONFLICT),
        (Blocked("OWNER_APPROVAL_REQUIRED: approve this exact review"), om.POLICY_BLOCKED),
        (Blocked("OWNER_REJECTED: the owner rejected this exact review"), om.POLICY_BLOCKED),
        (Blocked("CI_WAITING: waiting for Deterministic checks"), om.POLICY_BLOCKED),
        (Blocked("CI_NONBLOCKING_ENDED: the signed policy expired"), om.POLICY_BLOCKED),
        (Blocked("RULESET_NOT_ACTIVE: restore strict checks"), om.POLICY_BLOCKED),
        (Blocked("STALE_DECISION: the pull request changed"), om.STALE_HEAD),
        (GitHubError("GET", 0), om.GITHUB_UNREACHABLE),
    ],
)
def test_revalidation_blockers_are_precise_and_never_write(
    delivery: om.Delivery, error: Exception, expected: str
) -> None:
    fake(delivery).ready_error = error
    with pytest.raises(om.Outcome) as blocked:
        delivery.execute(NUMBER, owner())
    assert blocked.value.status == expected
    if isinstance(error, Blocked):
        assert str(error) in blocked.value.detail
    assert fake(delivery).submitted == []


def test_parallel_requests_share_one_lease(delivery: om.Delivery) -> None:
    started, release = threading.Event(), threading.Event()

    def hold() -> None:
        started.set()
        release.wait(5)

    fake(delivery).on_submit = hold
    first = threading.Thread(target=delivery.execute, args=(NUMBER, owner()))
    first.start()
    assert started.wait(5)
    try:
        with pytest.raises(om.Outcome) as busy:
            delivery.execute(NUMBER, owner())
        assert busy.value.status == om.IN_PROGRESS
    finally:
        release.set()
        first.join(5)
    assert len(fake(delivery).submitted) == 1


def test_busy_controller_lock_does_not_block_the_owner(delivery: om.Delivery) -> None:
    lock = delivery.state / "reconcile.lock"
    with om.opportunistic(lock, 0, lambda _s: None) as held:
        assert held
        outcome = delivery.execute(NUMBER, owner())
    assert outcome.status == om.MERGED
    assert "main_sync" not in outcome.facts  # The controller syncs on its next cycle.
    delivery.journal.record(NUMBER, "MERGED", "done", head=HEAD)
    assert delivery.execute(NUMBER, owner()).facts["main_sync"] == "FAST_FORWARDED"


def test_owner_controller_ignores_autonomous_pause_only() -> None:
    checks: Any = type("C", (), {"app_id": 1})()
    paused = Controller(NONE, NONE, checks, NONE, NONE, NONE, lambda: False)
    assert not paused.active()
    owned = om.OwnerController(NONE, NONE, checks, NONE, NONE, NONE, lambda: False)
    assert owned.enabled()
    # Gates still come from the shared Controller implementation.
    assert om.OwnerController.ready is Controller.ready
    assert om.OwnerController.evaluate is Controller.evaluate
    assert om.OwnerController.submit is Controller.submit


def test_controller_merge_is_ready_then_one_submit(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    checks: Any = type("C", (), {"app_id": 1})()
    controller = Controller(NONE, NONE, checks, NONE, NONE, NONE, lambda: True)

    def submit(_candidate: Candidate) -> str:
        calls.append("submit")
        return MERGE_SHA

    monkeypatch.setattr(controller, "ready", lambda _c: calls.append("ready"))
    monkeypatch.setattr(controller, "submit", submit)
    assert controller.merge(candidate()) == f"Merged PR #{NUMBER} at {MERGE_SHA}."
    assert calls == ["ready", "submit"]


def test_preview_outage_reproduces_pr_429_failure_precisely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = FakeRead()
    read.urls[f"/pulls/{NUMBER}"] = GitHubError("GET", 0, "connection or response error")
    value = om.Delivery(
        tmp_path, tmp_path / "s.json", tmp_path, None, cast(Any, FakeController(read)), NONE
    )
    with pytest.raises(om.Outcome) as down:
        value.preview(NUMBER)
    assert down.value.status == om.GITHUB_UNREACHABLE
    assert "Nothing was merged" in down.value.detail


def test_preview_of_merged_pr_reports_exact_merge(tmp_path: Path) -> None:
    read = FakeRead()
    merged_on_github(read)
    value = om.Delivery(
        tmp_path, tmp_path / "s.json", tmp_path, None, cast(Any, FakeController(read)), NONE
    )
    with pytest.raises(om.Outcome) as merged:
        value.preview(NUMBER)
    assert (merged.value.status, merged.value.facts["merge_sha"]) == (om.ALREADY_MERGED, MERGE_SHA)


def test_merged_from_other_head_is_flagged(tmp_path: Path) -> None:
    read = FakeRead()
    merged_on_github(read, head=OTHER)
    found = om.inspect_outcome(cast(Any, read), NUMBER, HEAD)
    assert found is not None and "different head" in found.detail


def test_deployment_handoff_reads_exact_release(tmp_path: Path) -> None:
    path = tmp_path / "state.json"

    def write(releases: list[dict[str, Any]], running: str) -> None:
        path.write_text(json.dumps({"releases": releases, "running": {"sha": running}}))

    write([], BASE)
    assert om.deployment(path, MERGE_SHA)[0] == om.DEPLOYMENT_PENDING
    record = {"sha": MERGE_SHA, "release_id": "r1", "state": "RUNNING", "step": "PREPARE"}
    write([record], BASE)
    assert om.deployment(path, MERGE_SHA) == (om.DEPLOYMENT_PENDING, "Release r1 is at PREPARE.")
    write(
        [record | {"state": "FAILED", "step": "ASSESS", "outcome": "Declare BEHAVIOR_CHANGE."}],
        BASE,
    )
    state, detail = om.deployment(path, MERGE_SHA)
    assert state == om.DEPLOYMENT_FAILED and "Declare BEHAVIOR_CHANGE" in detail
    write([record | {"state": "SUCCEEDED", "outcome": "verified"}], MERGE_SHA)
    assert om.deployment(path, MERGE_SHA)[0] == om.DEPLOYED
    assert om.deployment(tmp_path / "missing.json", MERGE_SHA)[0] == om.DEPLOYMENT_PENDING


def test_signed_intent_binds_exact_scope_and_expiry() -> None:
    message = om.intent_message(NUMBER, HEAD, BASE, 1000)
    assert message.splitlines() == [
        om.VERSION,
        "sir-radar/match-forge",
        "merge",
        str(NUMBER),
        HEAD,
        BASE,
        "1000",
        str(1000 + om.INTENT_LIFETIME),
        "ssh",
    ]
    assert om.intent_message(NUMBER, OTHER, BASE, 1000) != message
    assert owner(issued=1000).valid(NUMBER, HEAD, BASE, 1000)
    assert not owner(issued=1000).valid(NUMBER, HEAD, BASE, 1000 + om.INTENT_LIFETIME)


def test_merge_command_refuses_coding_agent_environment(
    delivery: om.Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    with pytest.raises(OwnerError, match="coding-agent"):
        om.merge_command(delivery, NUMBER, 0)
    assert fake(delivery).submitted == []


def test_owner_merge_never_starts_the_local_ci_runner(tmp_path: Path) -> None:
    with pytest.raises(Blocked, match="CI_WAITING: no signed local CI evidence"):
        om.EvidenceOnly(tmp_path).start(tmp_path, BASE, HEAD)
