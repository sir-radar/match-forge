"""Deterministic coverage of review, Git provenance and delivery safety."""

from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.check_test_footprint import check_description, footprint
from scripts.pr_assessment import (
    REPOSITORY,
    Blocked,
    comment_body,
    read_assessment,
    require_complete,
    submitted_assessment,
)
from scripts.pr_controller import Controller, deterministic_ci, required_rules
from scripts.pr_follow_ups import Registry
from scripts.pr_github import GitHub
from scripts.pr_policy import GitTree, OwnerDecisions, decision
from scripts.pr_settings import exclusive_rule, protected_main

BASE, HEAD, OTHER = "a" * 40, "b" * 40, "c" * 40
BEFORE, AFTER, PUBLISHED = ("2026-11-20T04:00:00Z", "2026-11-20T05:00:00Z", "2026-11-20T06:00:00Z")
BOT = "delivery[bot]"


def assessment() -> dict[str, Any]:
    return {
        "version": 1,
        "repository": REPOSITORY,
        "task": "task",
        "branch": "ft/task",
        "head_sha": HEAD,
        "base_sha": BASE,
        "agent": {"name": "Codex", "github_login": "agent"},
        "reviewed_at": BEFORE,
        "requirements": ["Preserve behavior."],
        "status": "COMPLETE_NO_FOLLOWUPS",
        "code_review": "Compared exact diff.",
        "report_review": "Checked test output.",
        "verification": [
            {"command": "make docs-check", "result": "Exit 0", "outcome": "PASS"},
        ],
        "limitations": [],
        "operational_dependencies": [],
        "follow_ups": [],
        "risk": "ROUTINE",
        "blocking_issues": [],
        "summary": "Complete.",
    }


def pull() -> dict[str, Any]:
    return {
        "user": {"login": "agent", "id": 23},
        "created_at": AFTER,
        "head": {"sha": HEAD, "ref": "ft/task", "repo": {"id": 9}},
        "base": {"sha": BASE, "ref": "main", "repo": {"id": 9}},
        "number": 7,
        "mergeable": True,
        "draft": False,
        "labels": [],
        "state": "open",
    }


def note(review: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    return {
        "user": {"id": 23, "login": "agent"},
        "id": 2,
        "body": comment_body(review),
        "created_at": PUBLISHED,
        "updated_at": PUBLISHED,
    } | overrides


def task(timing: str = "AFTER_DEPLOYMENT") -> dict[str, Any]:
    return {
        "key": "verify-worker",
        "title": "Verify worker",
        "problem": "Worker is pending.",
        "evidence": ["Release log"],
        "components": ["worker"],
        "severity": "CRITICAL",
        "timing": timing,
        "prerequisites": [],
        "dependencies": [],
        "implementation": "Enable approved worker.",
        "acceptance": "Worker verified.",
        "verification": "Read worker log.",
        "deployment": "Use the release agent.",
        "recovery": "Disable worker if needed.",
        "completion_evidence": "Verified checkpoint.",
    }


def test_assessment_requires_exact_author_and_verifiable_fields() -> None:
    review = assessment()
    assert submitted_assessment(pull(), [note(review)])[0] == review
    with pytest.raises(Blocked, match="NOT_SUBMITTED"):
        submitted_assessment(pull(), [note(review, user={"id": 24})])
    with pytest.raises(Blocked, match="unedited"):
        submitted_assessment(pull(), [note(review, updated_at="2026-11-20T07:00:00Z")])
    with pytest.raises(Blocked, match="duplicate"):
        read_assessment('{"version":1,"version":2}')
    with pytest.raises(Blocked, match="requirements"):
        read_assessment(json.dumps(review | {"requirements": []}))
    with pytest.raises(Blocked, match="blocking|outstanding"):
        require_complete(review | {"blocking_issues": ["Defect"]})


def test_later_review_requires_original_and_newest_invalid_record_blocks() -> None:
    original = note(assessment())
    updated = note(assessment() | {"reviewed_at": PUBLISHED, "head_sha": OTHER}, id=4)
    with pytest.raises(Blocked, match="original pre-opening"):
        submitted_assessment(pull(), [updated])
    assert submitted_assessment(pull(), [original, updated])[0]["head_sha"] == OTHER
    with pytest.raises(Blocked, match="INVALID"):
        submitted_assessment(pull(), [original, updated | {"updated_at": AFTER}])


def git(path: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()


def commit(path: Path, filename: str, content: str) -> str:
    (path / filename).write_text(content)
    git(path, "add", filename)
    git(path, "commit", "-m", filename)
    return git(path, "rev-parse", "HEAD")


def setup_git(path: Path) -> str:
    git(path, "init", "-b", "main")
    git(path, "config", "user.name", "MatchForge Test")
    git(path, "config", "user.email", "matchforge@example.invalid")
    git(path, "config", "commit.gpgsign", "false")
    return commit(path, "common.txt", "base\n")


def test_upstream_only_merge_carries_review_but_new_code_invalidates(tmp_path: Path) -> None:
    base = setup_git(tmp_path)
    git(tmp_path, "switch", "-c", "ft/task")
    head = commit(tmp_path, "feature.txt", "reviewed\n")
    git(tmp_path, "switch", "main")
    upstream = commit(tmp_path, "upstream.txt", "upstream\n")
    git(tmp_path, "switch", "ft/task")
    git(tmp_path, "merge", "--no-edit", "main")
    integrated = git(tmp_path, "rev-parse", "HEAD")
    tree = GitTree(tmp_path)
    review = assessment() | {"base_sha": base, "head_sha": head}
    assert tree.reviewed(review, integrated, upstream) == upstream
    changed = commit(tmp_path, "feature.txt", "unreviewed\n")
    with pytest.raises(Blocked, match="new implementation"):
        tree.reviewed(review, changed, upstream)
    with pytest.raises(Blocked, match="reviewed base"):
        tree.reviewed(review | {"base_sha": head}, integrated, upstream)


def test_risk_reads_real_release_declaration_and_protects_workflow(tmp_path: Path) -> None:
    base = setup_git(tmp_path)
    declared = tmp_path / "infrastructure/release/operations"
    declared.mkdir(parents=True)
    commit(
        tmp_path,
        "infrastructure/release/operations/delivery.json",
        '{"version":1,"classification":"NONE","operations":[]}\n',
    )
    routine = commit(tmp_path, "feature.txt", "updated\n")
    tree = GitTree(tmp_path)
    assert tree.risk(base, routine) == "ROUTINE"
    (tmp_path / ".github/workflows").mkdir(parents=True)
    high = commit(tmp_path, ".github/workflows/ci.yml", "name: Test\n")
    assert tree.risk(base, high) == "HIGH"


def test_conflict_names_exact_paths(tmp_path: Path) -> None:
    setup_git(tmp_path)
    git(tmp_path, "switch", "-c", "ft/task")
    head = commit(tmp_path, "common.txt", "branch\n")
    git(tmp_path, "switch", "main")
    upstream = commit(tmp_path, "common.txt", "other branch\n")
    assert "common.txt" in GitTree(tmp_path).conflicts(upstream, head)


def test_test_footprint_requires_an_explanation_only_for_new_files_removals_and_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = setup_git(tmp_path)
    (tmp_path / "tests").mkdir()
    existing = commit(tmp_path, "tests/test_a.py", "def test_one():\n    pass\n")
    monkeypatch.chdir(tmp_path)
    explained = "## Test Footprint\n\nNew file protects the retry contract; none existed.\n"
    added = footprint(base, existing)
    assert added["files_added"] == ["tests/test_a.py"]
    assert check_description("## Summary\n\nx\n", added)
    assert not check_description(explained, added)
    extended = commit(
        tmp_path, "tests/test_a.py", "def test_one():\n    pass\n\n\ndef test_two():\n    pass\n"
    )
    grown = footprint(existing, extended)
    assert grown["languages"]["python"]["cases_added"] == 1
    assert not grown["explanation_required"]
    skipped = commit(
        tmp_path,
        "tests/test_a.py",
        "import pytest\n\n\ndef test_one():\n    pass\n\n\n"
        "@pytest.mark.skip\ndef test_two():\n    pass\n",
    )
    assert footprint(extended, skipped)["skips_added"]
    removed = commit(tmp_path, "tests/test_a.py", "def test_one():\n    pass\n")
    shrunk = footprint(skipped, removed)
    assert shrunk["cases_removed_in"] == ["tests/test_a.py (1)"]
    assert check_description("", shrunk) and not check_description(explained, shrunk)


def test_owner_signature_is_exact_and_independent(tmp_path: Path) -> None:
    key = tmp_path / "owner"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    message = decision("approve", "7", f"{HEAD}\n{BASE}")
    source = tmp_path / "message"
    source.write_text(message)
    subprocess.run(
        ["ssh-keygen", "-Y", "sign", "-n", "matchforge-delivery", "-f", str(key), str(source)],
        check=True,
        capture_output=True,
    )
    signature = source.with_suffix(".sig").read_text().strip()
    owner = OwnerDecisions(key.with_suffix(".pub"))
    assert owner.verify(message, signature)
    assert not owner.verify(decision("approve", "7", f"{OTHER}\n{BASE}"), signature)
    assert not OwnerDecisions(tmp_path / "missing.pub").verify(message, signature)


class FakeGitHub:
    def __init__(self) -> None:
        self.urls: dict[str, Any] = {}
        self.writes: list[tuple[str, str, dict[str, Any]]] = []
        self.issues: dict[int, dict[str, Any]] = {}
        self.notes: dict[int, list[dict[str, Any]]] = {}

    def get(self, path: str) -> Any:
        return copy.deepcopy(self.urls[path.split("?")[0]])

    def write(self, method: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
        self.writes.append((method, path, body))
        if path == "/issues":
            number = len(self.issues) + 1
            self.issues[number] = body | {
                "number": number,
                "user": {"login": BOT, "type": "Bot", "id": 101},
                "state": "open",
            }
            return copy.deepcopy(self.issues[number])
        number = int(path.split("/")[2])
        if method == "PATCH":
            self.issues[number].update(body)
            return copy.deepcopy(self.issues[number])
        result = body | {"user": {"login": BOT, "type": "Bot", "id": 101}}
        self.notes.setdefault(number, []).append(result)
        return copy.deepcopy(result)

    def pages(self, path: str, **_query: str) -> list[dict[str, Any]]:
        if path == "/issues":
            return copy.deepcopy(list(self.issues.values()))
        if path == "/pulls":
            return []
        return copy.deepcopy(self.notes.get(int(path.split("/")[2]), []))


def test_issue_retry_deduplicates_notifications_and_preserves_blockers(tmp_path: Path) -> None:
    api = FakeGitHub()
    client = cast(GitHub, api)
    owner = OwnerDecisions(tmp_path / "missing.pub")
    first = Registry(client, client, BOT, owner)
    assert first.sync_all([task()], 7, HEAD) == []
    assert len(api.issues) == 1
    recovered = Registry(client, client, BOT, owner)
    assert recovered.sync_all([task()], 7, HEAD) == []
    assert sum(path == "/issues/1/comments" for _, path, _ in api.writes) == 2
    assert recovered.sync_all([task("BEFORE_DEPLOYMENT")], 8, OTHER) == [1]
    assert recovered.blockers_for_pr(8) == [1]
    assert recovered.blockers_for_pr(7) == []
    api.issues[1]["state"] = "closed"
    assert Registry(client, client, BOT, owner).blockers_for_pr(8) == [1]
    assert api.issues[1]["state"] == "open"


def test_ci_requires_the_exact_successful_aggregate_and_attempt() -> None:
    api = FakeGitHub()
    run = {
        "id": 13,
        "run_number": 10,
        "run_attempt": 2,
        "head_sha": HEAD,
        "head_branch": "ft/task",
        "event": "pull_request",
        "path": ".github/workflows/ci.yml",
        "status": "completed",
        "conclusion": "success",
    }
    jobs = [
        {"name": "Deterministic checks", "head_sha": HEAD, "run_id": 13, "conclusion": "success"}
    ]
    api.urls = {
        "/actions/workflows/ci.yml/runs": {"workflow_runs": [run]},
        "/actions/runs/13/attempts/2/jobs": {"jobs": jobs},
        "/actions/runs/13": run.copy(),
    }
    client = cast(GitHub, api)
    assert deterministic_ci(client, pull()) == (13, 2)
    jobs[0]["conclusion"] = "skipped"
    with pytest.raises(Blocked, match="CI_FAILED"):
        deterministic_ci(client, pull())
    jobs[0]["conclusion"] = "success"
    api.urls["/actions/runs/13"]["run_attempt"] = 3
    with pytest.raises(Blocked, match="rerun"):
        deterministic_ci(client, pull())
    run["conclusion"] = "failure"
    with pytest.raises(Blocked, match="CI_FAILED:.*13, attempt 2"):
        deterministic_ci(client, pull())

    refusal = {
        "annotation_level": "failure",
        "message": (
            "The job was not started because recent account payments have failed "
            "or your spending limit needs to be increased."
        ),
    }
    refused_job = {
        "id": 31,
        "name": "Classify changes",
        "head_sha": OTHER,
        "run_id": 13,
        "conclusion": "failure",
        "steps": [],
    }
    jobs.append(refused_job)
    api.urls["/check-runs/31/annotations"] = [refusal]
    with pytest.raises(Blocked, match="CI_FAILED"):
        deterministic_ci(client, pull())
    refused_job["head_sha"] = HEAD
    with pytest.raises(Blocked, match="CI_BUDGET_BLOCKED:.*13, attempt 2"):
        deterministic_ci(client, pull())
    # A runner that executed a test cannot masquerade as a startup billing refusal.
    refused_job["steps"] = [{"name": "Test", "conclusion": "failure"}]
    with pytest.raises(Blocked, match="CI_FAILED"):
        deterministic_ci(client, pull())


def test_requirement_rejects_forged_gate_source_and_preserves_ci() -> None:
    old = {
        "name": "Protect main",
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}},
        "bypass_actors": [{"actor_id": 1, "actor_type": "User", "bypass_mode": "always"}],
        "rules": [
            {"type": "deletion"},
            {"type": "non_fast_forward"},
            {
                "type": "pull_request",
                "parameters": {
                    "allowed_merge_methods": ["merge", "squash"],
                    "required_approving_review_count": 1,
                },
            },
            {
                "type": "required_status_checks",
                "parameters": {
                    "strict_required_status_checks_policy": True,
                    "required_status_checks": [
                        {"context": "Deterministic checks", "integration_id": 15368},
                    ],
                },
            },
        ],
    }
    body = protected_main(old, 123)
    assert not body["bypass_actors"]
    exclusive = exclusive_rule(123)
    assert exclusive["bypass_actors"] == [
        {"actor_id": 123, "actor_type": "Integration", "bypass_mode": "pull_request"},
    ]
    api = FakeGitHub()
    api.urls["/rules/branches/main"] = body["rules"] + exclusive["rules"]
    client = cast(GitHub, api)
    required_rules(client, 123)
    with pytest.raises(Blocked, match="strict, source-bound"):
        required_rules(client, 15368)

    with pytest.raises(Blocked, match="source-bound"):
        required_rules(client, 123, 456)
    check = {"context": "MatchForge Owner Authorization", "integration_id": 123}
    body["rules"][-1]["parameters"]["required_status_checks"].append(check)
    with pytest.raises(Blocked, match="source-bound"):
        required_rules(client, 123, 456)
    check["integration_id"] = 456
    required_rules(client, 123, 456)


def test_branch_update_precedes_merge_gates(monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeGitHub()
    client = cast(GitHub, api)
    controller = Controller(client, client, None, None, None, None, lambda: True)  # type: ignore[arg-type]
    monkeypatch.setattr(controller, "base", lambda: BASE)
    monkeypatch.setattr(controller, "enabled", lambda: True)
    monkeypatch.setattr(controller, "tree", type("Tree", (), {"path": Path(".")})())
    monkeypatch.setattr(api, "git_fetch", lambda *_args: None, raising=False)

    def gated(*_args: Any) -> None:
        pytest.fail("branch synchronization must not evaluate merge authorization")

    monkeypatch.setattr(controller, "verify_rules", gated)
    monkeypatch.setattr(controller, "discover", gated)
    monkeypatch.setattr(controller, "reconcile_branches", lambda *_args: ([], "updated"))
    assert controller.cycle() == "updated"


@pytest.mark.parametrize("branch_base", [BASE, OTHER])
def test_use_live_main_when_pull_payload_has_old_base(
    branch_base: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = FakeGitHub()
    api.notes[7] = [note(assessment())]
    client = cast(GitHub, api)
    owner = OwnerDecisions(tmp_path / "missing.pub")
    registry = Registry(client, client, BOT, owner)
    tree = GitTree(tmp_path)
    controller = Controller(client, client, None, registry, tree, owner, lambda: True)  # type: ignore[arg-type]
    monkeypatch.setattr(api, "git_fetch", lambda *_args: None, raising=False)
    monkeypatch.setattr(tree, "reviewed", lambda *_args: branch_base)
    monkeypatch.setattr(tree, "risk", lambda *_args: "ROUTINE")
    monkeypatch.setattr(tree, "release_problems", lambda *_args: [])
    monkeypatch.setattr("scripts.pr_controller.deterministic_ci", lambda *_args: (11, 1))
    candidate = controller.evaluate(pull(), OTHER)
    assert candidate.base == OTHER
    assert candidate.current == (branch_base == OTHER)


def test_remote_git_uses_bounded_transport_and_pauses_when_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import agent_tasks, pr_delivery

    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(agent_tasks, "git", lambda *args: calls.append(args) or "ok")
    assert pr_delivery.remote_git("push", "-u", "origin", "HEAD:refs/heads/x") == "ok"
    assert calls == [("push", "-u", "origin", "HEAD:refs/heads/x")]

    def unreachable(*_args: str) -> str:
        raise agent_tasks.Unavailable("Failed to connect to github.com port 443")

    monkeypatch.setattr(agent_tasks, "git", unreachable)
    with pytest.raises(pr_delivery.Blocked, match="unreachable"):
        pr_delivery.remote_git("fetch", "origin", "main")
