"""Concurrent agent delivery over GitHub registrations, on real Git checkouts.

A bare repository is the shared remote and each agent has its own clone. Only
GitHub's Issue/PR API is simulated; its merges are real Git merges.
"""

from __future__ import annotations

import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts import agent_tasks as at


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args], check=True, text=True, capture_output=True
    ).stdout.strip()


class Clock:
    def __init__(self) -> None:
        self.at = datetime(2026, 12, 5, 12, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.at


class FakeGitHub:
    def __init__(self, origin: Path, scratch: Path, clock: Clock) -> None:
        self.origin, self.scratch, self.clock = origin, scratch, clock
        self.items: dict[int, dict[str, Any]] = {}  # issues and PRs share numbers
        self.notes: dict[int, list[str]] = {}
        self.labelled: dict[int, datetime] = {}
        self.lock = threading.Lock()

    def touch(self, number: int) -> None:
        self.items[number]["updated_at"] = self.clock().isoformat()

    def new(self, item: dict[str, Any]) -> int:
        with self.lock:
            number = len(self.items) + 1
            self.items[number] = {"number": number, "state": "open", "labels": [], **item}
            self.touch(number)
            return number

    def issues(self) -> list[dict[str, Any]]:
        return [dict(i) for i in self.items.values() if i["state"] == "open" and "head" not in i]

    def issue(self, number: int) -> dict[str, Any]:
        return dict(self.items[number])

    def create_issue(self, title: str, body: str) -> dict[str, Any]:
        return self.issue(self.new({"title": title, "body": body}))

    def edit_issue(self, number: int, body: str | None = None, state: str | None = None) -> None:
        if body is not None:
            self.items[number]["body"] = body
        if state is not None:
            self.items[number]["state"] = state
        self.touch(number)

    def comment(self, number: int, body: str) -> None:
        self.notes.setdefault(number, []).append(body)
        self.touch(number)

    def pull(self, number: int) -> dict[str, Any]:
        pull = self.items[number]
        if pull["state"] == "open":
            pull["head"]["sha"] = git(self.origin, "rev-parse", f"refs/heads/{pull['head']['ref']}")
            git(self.origin, "update-ref", f"refs/pull/{number}/head", pull["head"]["sha"])
        return {**pull, "head": dict(pull["head"]), "labels": list(pull["labels"])}

    def open_pulls(self, head: str) -> list[dict[str, Any]]:
        return [
            p
            for p in self.items.values()
            if "head" in p and p["state"] == "open" and p["head"]["ref"] == head
        ]

    def create_pull(self, head: str, base: str, title: str, body: str, draft: bool) -> int:
        number = self.new(
            {
                "title": title,
                "body": body,
                "draft": draft,
                "base": {"ref": base},
                "head": {"ref": head, "sha": ""},
                "pull_request": {},
            }
        )
        if draft:
            self.items[number]["labels"].append({"name": at.MOTHER_LABEL})
        self.pull(number)
        return number

    def owner_authorizes(self, number: int) -> None:
        self.items[number]["labels"].append({"name": at.AUTH_LABEL})
        self.labelled[number] = self.clock()

    def labelled_at(self, number: int, label: str) -> datetime | None:
        return self.labelled.get(number)

    def commit_date(self, sha: str) -> datetime:
        return datetime.fromisoformat(git(self.origin, "show", "-s", "--format=%cI", sha))

    def merge(self, number: int, head: str, ready: bool) -> None:
        pull = self.pull(number)
        assert pull["head"]["sha"] == head and (not pull.get("draft") or ready)
        work = self.scratch / f"merge-{number}"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(work)], check=True)
        git(work, "switch", "-q", pull["base"]["ref"])
        git(work, "merge", "-q", "--no-ff", "-m", f"Merge pull request #{number}", head)
        git(work, "push", "-q", "origin", pull["base"]["ref"])
        self.items[number]["state"] = "closed"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "test")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "test@example.invalid")
    monkeypatch.delenv("MATCHFORGE_AGENT_TASK", raising=False)
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(origin), str(seed)], check=True, capture_output=True)
    git(seed, "switch", "-q", "-c", "main")
    (seed / ".gitignore").write_text(".local/\n")
    git(seed, "add", ".")
    git(seed, "commit", "-q", "-m", "seed")
    git(seed, "push", "-q", "origin", "main")
    clones = []
    for n in range(6):
        clone = tmp_path / f"agent-{n}"
        subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
        clones.append(clone)
    (tmp_path / "scratch").mkdir()
    clock = Clock()
    return {
        "origin": origin,
        "clones": clones,
        "clock": clock,
        "github": FakeGitHub(origin, tmp_path / "scratch", clock),
    }


def agent(world: dict[str, Any], n: int) -> at.Agent:
    return at.Agent(world["github"], world["clones"][n], world["clock"], settle=0.05)


def push_change(clone: Path, branch: str, base: str, name: str) -> None:
    git(clone, "fetch", "-q", "origin")
    git(clone, "switch", "-q", "-C", branch, f"origin/{base}")
    (clone / name).write_text(name)
    git(clone, "add", name)
    git(clone, "commit", "-q", "-m", name)
    git(clone, "push", "-q", "-f", "origin", branch)


def test_simultaneous_startup_elects_one_primary_and_opens_mother_prs(
    world: dict[str, Any],
) -> None:
    barrier = threading.Barrier(6)

    def begin(n: int) -> at.Registration:
        barrier.wait()
        return agent(world, n).start(f"task {n}")

    with ThreadPoolExecutor(6) as pool:
        registrations = list(pool.map(begin, range(6)))
    modes = [r.mode for r in registrations]
    assert modes.count(at.PRIMARY) == 1 and modes.count(at.INTEGRATION) == 5
    primary = next(r for r in registrations if r.mode == at.PRIMARY)
    assert primary.number == min(r.number for r in registrations)
    branches = {r.fields["integration_branch"] for r in registrations if r.mode == at.INTEGRATION}
    assert len(branches) == 5
    for r in registrations:
        if r.mode == at.INTEGRATION:
            mother = world["github"].items[int(r.fields["mother_pr"])]
            assert mother["draft"] and mother["base"]["ref"] == "main"
            assert git(world["origin"], "rev-parse", f"refs/heads/{r.fields['integration_branch']}")


def test_resume_recovery_and_no_promotion(world: dict[str, Any]) -> None:
    clock, gh = world["clock"], world["github"]
    first = agent(world, 0).start("api")
    second = agent(world, 1).start("odds")
    assert (first.mode, second.mode) == (at.PRIMARY, at.INTEGRATION)
    # Restarting in the same checkout resumes the same registration and mother PR.
    again = agent(world, 1).start("odds")
    assert (again.number, again.fields["mother_pr"]) == (second.number, second.fields["mother_pr"])
    # The primary finishes: the integration task is not promoted; a new task is primary.
    agent(world, 0).done()
    assert agent(world, 1).start("odds").mode == at.INTEGRATION
    third = agent(world, 2).start("ratings")
    assert third.mode == at.PRIMARY
    # An interrupted primary with no activity is abandoned; the next task takes over.
    clock.at += at.STALE + timedelta(minutes=1)
    gh.touch(second.number)
    fourth = agent(world, 3).start("lineups")
    assert fourth.mode == at.PRIMARY
    assert gh.items[third.number]["state"] == "closed"
    assert "ABANDONED" in gh.items[third.number]["body"]
    with pytest.raises(at.Blocked, match="not an open registration"):
        agent(world, 2).current()


def test_child_merges_into_mother_and_only_primary_merges_main(world: dict[str, Any]) -> None:
    gh = world["github"]
    primary, integration = agent(world, 0), agent(world, 1)
    primary.start("api")
    track = integration.start("odds")
    base = track.base
    clone = world["clones"][1]
    child_tree = clone.parent / "child-tree"
    git(clone, "fetch", "-q", "origin")
    git(clone, "worktree", "add", "-q", "-b", "ft/odds-feed", str(child_tree), f"origin/{base}")
    (child_tree / "feed.txt").write_text("feed")
    git(child_tree, "add", "feed.txt")
    git(child_tree, "commit", "-q", "-m", "feed")
    git(child_tree, "push", "-q", "origin", "ft/odds-feed")
    child = gh.create_pull("ft/odds-feed", base, "feed", "", False)
    with pytest.raises(at.Blocked, match="delivers to main"):
        primary.merge(child)
    report = integration.merge(child)
    assert any("Removed worktree" in line for line in report) and not child_tree.exists()
    assert not git(world["origin"], "branch", "--list", "ft/odds-feed")
    assert "feed.txt" in git(world["origin"], "ls-tree", "--name-only", base)
    push_change(clone, "ft/stray", "main", "stray.txt")
    stray = gh.create_pull("ft/stray", "main", "stray", "", False)
    with pytest.raises(at.Blocked, match="INTEGRATION mode"):
        integration.merge(stray)
    primary.merge(stray)
    # A stale child (base moved on) must integrate its base first.
    push_change(clone, "ft/late", base, "late.txt")
    push_change(clone, "ft/other", base, "other.txt")
    integration.merge(gh.create_pull("ft/other", base, "other", "", False))
    with pytest.raises(at.Blocked, match="Integrate the current"):
        integration.merge(gh.create_pull("ft/late", base, "late", "", False))


def test_mother_pr_merges_only_after_owner_authorization_of_its_head(world: dict[str, Any]) -> None:
    gh, clock = world["github"], world["clock"]
    agent(world, 0).start("api")
    integration = agent(world, 1)
    track = integration.start("xg")
    mother = int(track.fields["mother_pr"])
    push_change(world["clones"][1], track.base, track.base, "xg.txt")
    with pytest.raises(at.Blocked, match="needs the owner"):
        integration.merge(mother)
    gh.owner_authorizes(mother)
    clock.at = datetime.now(UTC) - timedelta(days=1)  # label older than the latest commit
    gh.labelled[mother] = clock()
    with pytest.raises(at.Blocked, match="predates"):
        integration.merge(mother)
    gh.labelled[mother] = datetime.now(UTC) + timedelta(seconds=1)
    integration.merge(mother)
    assert "xg.txt" in git(world["origin"], "ls-tree", "--name-only", "main")


def test_guard_and_hook() -> None:
    assert at.guard("gh pr merge 5 --merge")
    assert at.guard("gh pr merge 5 --auto")
    assert at.guard("gh pr ready 7")
    assert at.guard("gh api -X PUT repos/o/r/pulls/5/merge")
    assert at.guard(f"gh pr edit 7 --add-label {at.AUTH_LABEL}")
    assert at.guard("make agent-merge PR=5") is None
    assert at.guard("cd x && gh pr merge 5") and at.guard("git status; gh pr ready 1")
    assert at.guard("grep -n 'gh pr merge' docs/git-delivery.md") is None
    assert at.guard(f"grep -n {at.AUTH_LABEL} docs/git-delivery.md") is None
    assert at.guard("uv run pytest tests/test_release_agent.py") is None
    out = at.hook(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "gh pr merge 3"},
        }
    )
    assert out and out["hookSpecificOutput"]["permissionDecision"] == "deny"
    start = at.hook({"hook_event_name": "SessionStart"})
    assert start and "agent-start" in start["hookSpecificOutput"]["additionalContext"]


def test_unreachable_github_falls_back_to_integration(world: dict[str, Any]) -> None:
    class Flaky(FakeGitHub):
        def issues(self) -> list[dict[str, Any]]:
            raise at.Blocked("GitHub is unavailable")

    flaky = Flaky(world["origin"], world["github"].scratch, world["clock"])
    registration = at.Agent(flaky, world["clones"][0], world["clock"], settle=0).start("x")
    assert registration.mode == at.INTEGRATION
