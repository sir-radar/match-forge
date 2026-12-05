"""Exercise branch freshness and human refresh with disposable Git objects."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from scripts import pr_delivery, pr_review_checks, pr_review_refresh
from scripts.pr_assessment import OWNER_ID, Blocked
from scripts.pr_freshness import Freshness
from scripts.pr_github import GitHub, GitHubError
from scripts.pr_policy import GitTree
from tests.test_pr_delivery import FakeGitHub, assessment, commit, git, note, pull, setup_git

PASS = {"command": "git diff --check", "outcome": "PASS", "result": "Exit 0"}


@pytest.fixture
def history(tmp_path: Path) -> tuple[GitTree, str, str, str]:
    root = tmp_path / "repo"
    root.mkdir()
    base = setup_git(root)
    git(root, "switch", "-c", "ft/task")
    declarations = root / "infrastructure/release/operations"
    declarations.mkdir(parents=True)
    commit(
        root,
        "infrastructure/release/operations/task.json",
        '{"version":1,"classification":"NONE","operations":[]}\n',
    )
    head = commit(root, "feature.txt", "reviewed\n")
    git(root, "switch", "main")
    upstream = commit(root, "common.txt", "upstream\n")
    git(root, "switch", "ft/task")
    return GitTree(root), base, head, upstream


def metadata(head: str) -> dict[str, Any]:
    value = pull() | {"title": "Test requirements", "body": "Preserve behavior."}
    value["head"]["sha"] = head
    return value


def fake_api(head: str, base: str) -> tuple[FakeGitHub, GitHub]:
    api = FakeGitHub()
    api.urls = {
        "/pulls/7": metadata(head),
        "/git/ref/heads/main": {"object": {"sha": base}},
        "/git/ref/heads/ft/task": {"ref": "refs/heads/ft/task", "object": {"sha": head}},
    }
    return api, cast(GitHub, api)


def test_clean_draft_update_reconciles_without_review_or_ci(
    history: tuple[GitTree, str, str, str],
    tmp_path: Path,
) -> None:
    tree, base, head, upstream = history
    api, client = fake_api(head, upstream)
    api.urls["/pulls/7"]["draft"] = True
    fresh = Freshness(tmp_path, tree.path, tree)
    original = api.urls["/pulls/7"]
    assert fresh.observe(original, upstream, client, False) == "BEHIND"
    assert fresh.observe(original, upstream, client, True) == "UPDATE_QUEUED"
    fresh.update(original, upstream, client, client)
    assert api.writes == [("PUT", "/pulls/7/update-branch", {"expected_head_sha": head})]
    restarted = Freshness(tmp_path, tree.path, tree)
    assert restarted.observe(original, upstream, client, True) == "UPDATING"
    git(tree.path, "merge", "--no-edit", upstream)
    integrated = tree.git("rev-parse", "HEAD")
    assert restarted.observe(metadata(integrated), upstream, client, True) == "UPDATED"
    original_review = assessment() | {"head_sha": head, "base_sha": base}
    current = pr_review_refresh.inspect(
        tree, metadata(integrated), upstream, original_review, note(original_review)
    )
    assert current["state"] == "UNCHANGED_REVIEW_VALID"
    assert current["changed_since_review"] == {}


def test_conflict_handoff_and_dirty_worktree(
    history: tuple[GitTree, str, str, str],
    tmp_path: Path,
) -> None:
    tree, _base, head, upstream = history
    _api, client = fake_api(head, upstream)
    fresh = Freshness(tmp_path, tree.path, tree)
    (tree.path / "uncommitted.txt").write_text("active agent")
    assert fresh.observe(metadata(head), upstream, client, True) == "BLOCKED_BY_AGENT"
    conflict = commit(tree.path, "common.txt", "conflicting implementation\n")
    assert fresh.observe(metadata(conflict), upstream, client, True) == "CONFLICT_NEEDS_REPAIR"
    data = json.loads(fresh.path.read_text())["7"]
    assert data["head"] == conflict and data["base"] == upstream
    assert "common.txt" in data["reason"] and "make pr-review-refresh" not in data["reason"]
    fresh.observe(metadata(conflict), upstream, client, True)
    assert json.loads(fresh.path.read_text())["7"] == data


def test_branch_update_race_and_retry(
    history: tuple[GitTree, str, str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree, _base, head, upstream = history
    api, client = fake_api(head, upstream)
    fresh = Freshness(tmp_path, tree.path, tree)
    api.urls["/pulls/7"]["head"]["sha"] = upstream
    assert "refs moved" in fresh.update(metadata(head), upstream, client, client)
    assert api.writes == []
    api.urls["/pulls/7"] = metadata(head)

    def outage(*_args: Any) -> None:
        raise GitHubError("PUT", 503)

    monkeypatch.setattr(api, "write", outage)
    with pytest.raises(GitHubError, match="503"):
        fresh.update(metadata(head), upstream, client, client)
    assert fresh.observe(metadata(head), upstream, client, True) == "RETRY"


def test_review_packet_detects_exact_content_and_mode_changes(
    history: tuple[GitTree, str, str, str],
) -> None:
    tree, base, head, upstream = history
    git(tree.path, "merge", "--no-edit", upstream)
    changed = commit(tree.path, "feature.txt", "changed\n")
    git(tree.path, "update-index", "--chmod=+x", "feature.txt")
    git(tree.path, "commit", "-m", "Change file mode")
    current = tree.git("rev-parse", "HEAD")
    old = assessment() | {"head_sha": head, "base_sha": base}
    packet = pr_review_refresh.inspect(tree, metadata(current), upstream, old, note(old))
    assert packet["state"] == "REVIEW_REFRESH_REQUIRED"
    assert packet["changed_since_review"]["feature.txt"]["current"][1] == "100755"
    assert packet["diff"].endswith(f"/compare/{upstream}...{current}")
    assert changed != current


def mock_refresh(
    monkeypatch: pytest.MonkeyPatch,
    tree: GitTree,
    base: str,
    old_head: str,
    new_head: str,
    tmp_path: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    monkeypatch.chdir(tree.path)
    value = metadata(new_head)
    value["user"]["id"] = OWNER_ID
    old = assessment() | {"head_sha": old_head, "base_sha": base}
    comments = [note(old, user=value["user"], html_url="https://example.invalid/original")]
    published: list[dict[str, Any]] = []
    actor = value["user"].copy()
    ref = {"object": {"sha": base}}

    def github(*args: str, input_text: str | None = None) -> Any:
        if args == ("user",):
            return actor
        if args[0] == "--paginate":
            return [comments]
        if args[0] == "--method":
            body = json.loads(input_text or "")["body"]
            record = note(
                old,
                id=3,
                body=body,
                user=value["user"],
                html_url="https://example.invalid/comment",
                created_at=datetime.now(UTC).isoformat(),
                updated_at="",
            )
            record["updated_at"] = record["created_at"]
            comments.append(record)
            published.append(record)
            return record
        if args[0].endswith("/heads/main"):
            return ref
        return value

    monkeypatch.setattr(pr_delivery, "github", github)
    monkeypatch.setattr(pr_delivery, "run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(pr_review_checks, "verify", lambda *_args: (["policy"], [PASS]))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: "")
    return value, comments, published, ref


def test_material_refresh_requires_notes_then_publishes_once(
    history: tuple[GitTree, str, str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree, base, head, _upstream = history
    changed = commit(tree.path, "feature.txt", "revised\n")
    _value, comments, published, _ref = mock_refresh(
        monkeypatch, tree, base, head, changed, tmp_path
    )
    with pytest.raises(Blocked, match="REVIEW_NOTES_REQUIRED"):
        pr_review_refresh.refresh(7, tmp_path)
    assert not published
    answers = iter(
        ["Compared implementation", "Read logs", "Reviewed", "", "no", f"reviewed {changed} {base}"]
    )
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    pr_review_refresh.refresh(7, tmp_path)
    pr_review_refresh.refresh(7, tmp_path)
    assert len(published) == 1 and len(comments) == 2
    refreshed, _ = pr_review_refresh.previous(
        metadata(changed) | {"user": {"id": OWNER_ID, "login": "agent"}}
    )
    assert refreshed["head_sha"] == changed
    assert refreshed["agent"]["name"] == "agent (human review)"
    assert refreshed["verification"] == [PASS]


def test_refresh_blocks_failed_checks_wrong_author_schema_and_head_race(
    history: tuple[GitTree, str, str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree, base, head, _upstream = history
    changed = commit(tree.path, "feature.txt", "revised\n")
    value, _comments, published, _ref = mock_refresh(
        monkeypatch, tree, base, head, changed, tmp_path
    )
    with monkeypatch.context() as alternate:
        alternate.setattr(pr_delivery, "check_author", lambda _prior: {"id": 991})
        with pytest.raises(Blocked, match="authenticate"):
            pr_review_refresh.refresh(7, tmp_path)
    with monkeypatch.context() as failing:
        failing.setattr(
            pr_review_checks, "verify", lambda *_args: ([], [PASS | {"outcome": "FAIL"}])
        )
        with pytest.raises(Blocked, match="TEST_FAILURE"):
            pr_review_refresh.refresh(7, tmp_path)
    answers = iter(["Code notes", "Reports", "Summary", "[{}]", "no", f"reviewed {changed} {base}"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    with pytest.raises(Blocked, match="SELF_REVIEW_INVALID"):
        pr_review_refresh.refresh(7, tmp_path)

    def race(prompt: str) -> str:
        if prompt.startswith("Confirm"):
            value["head"]["sha"] = head
            return f"reviewed {changed} {base}"
        return {"New": "", "Any": "no"}.get(prompt.split()[0], "Notes")

    monkeypatch.setattr("builtins.input", race)
    with pytest.raises(Blocked, match="STALE_DECISION"):
        pr_review_refresh.refresh(7, tmp_path)
    assert not published


def test_advisory_policy_selects_review_checks_and_changed_tests(tmp_path: Path) -> None:
    setup_git(tmp_path)
    tests = tmp_path / "tests"
    tests.mkdir()
    for name in ("test_pr_delivery.py", "test_pr_ci_window.py", "test_release_risk.py"):
        (tests / name).touch()
    base = commit(tmp_path, "tests/test_result.py", "def test_old(): pass\n")
    head = commit(
        tmp_path,
        "tests/test_result.py",
        "def test_old(): pass\n\n\ndef test_new(): pass\n",
    )
    plan = dict(
        pr_review_checks.commands(["policy"], ["tests/test_result.py"], tmp_path, base, head)
    )
    assert plan["pytest"][-3:] == [
        "tests/test_pr_ci_window.py",
        "tests/test_pr_delivery.py",
        "tests/test_result.py::test_new",
    ]


def _sandbox_usable() -> bool:
    """sandbox-exec exists and may apply a profile here (it cannot nest in a sandbox)."""
    if not Path("/usr/bin/sandbox-exec").is_file() or os.getenv("MATCHFORGE_REVIEW_SANDBOX"):
        return False
    probe = ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"]
    return subprocess.run(probe, capture_output=True, check=False).returncode == 0


@pytest.mark.skipif(not _sandbox_usable(), reason="macOS sandbox required and cannot run nested")
def test_advisory_runner_executes_tests_in_disposable_offline_checkout(tmp_path: Path) -> None:
    repo = tmp_path / "source"
    repo.mkdir()
    base = setup_git(repo)
    (repo / "scripts").mkdir()
    commit(repo, "scripts/check_docs.py", "print('fixture docs checked')\n")
    (repo / "tests").mkdir()
    head = commit(
        repo,
        "tests/test_sample.py",
        "import socket\n"
        "import subprocess\n"
        "import pytest\n"
        "def test_snapshots_are_visible():\n"
        "    content = subprocess.check_output(['git', 'show', 'HEAD:common.txt'])\n"
        "    assert content == b'base\\n'\n"
        "def test_ephemeral_signature_key(tmp_path):\n"
        "    subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', "
        "'-f', str(tmp_path / 'key')], check=True)\n"
        "def test_network_blocked():\n"
        "    with pytest.raises(PermissionError):\n"
        "        socket.create_connection(('127.0.0.1', 1), timeout=1)\n",
    )
    logs = tmp_path / "logs"
    logs.mkdir()
    _plan, results = pr_review_checks.offline_checks(
        GitTree(repo), base, head, ["tests/test_sample.py"], logs
    )
    assert [result["outcome"] for result in results] == ["PASS", "PASS"], [
        path.read_text() for path in logs.iterdir()
    ]
    assert "3 passed" in (logs / "pytest.log").read_text()
