"""Concurrent agent delivery over GitHub registrations, on real Git checkouts.

A bare repository is the shared remote and each agent has its own clone. Only
GitHub's Issue/PR API is simulated; its merges are real Git merges.
"""

from __future__ import annotations

import argparse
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
        self.runs: dict[str, list[tuple[str, str]]] = {}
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
        self.pull(number)
        return number

    def pulls_into(self, base: str) -> list[dict[str, Any]]:
        return [
            dict(p)
            for p in self.items.values()
            if "head" in p and p["state"] == "open" and p["base"]["ref"] == base
        ]

    def retarget(self, number: int, base: str) -> None:
        self.items[number]["base"] = {"ref": base}

    def close_pull(self, number: int) -> None:
        self.items[number]["state"] = "closed"

    def to_draft(self, number: int) -> None:
        self.items[number]["draft"] = True

    def add_label(self, number: int, label: str) -> None:
        if {"name": label} not in self.items[number]["labels"]:
            self.items[number]["labels"].append({"name": label})

    def owner_authorizes(self, number: int) -> None:
        self.items[number]["labels"].append({"name": at.AUTH_LABEL})
        self.labelled[number] = self.clock()

    def labelled_at(self, number: int, label: str) -> datetime | None:
        return self.labelled.get(number)

    def commit_date(self, sha: str) -> datetime:
        return datetime.fromisoformat(git(self.origin, "show", "-s", "--format=%cI", sha))

    def checks(self, sha: str) -> list[tuple[str, str]]:
        return self.runs.get(sha, [])

    def ready_for_review(self, number: int) -> None:
        self.items[number]["draft"] = False

    def merge(self, number: int, head: str, ready: bool) -> None:
        pull = self.pull(number)
        assert pull["head"]["sha"] == head and (not pull.get("draft") or ready)
        work = self.scratch / f"merge-{number}"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(work)], check=True)
        git(work, "switch", "-q", pull["base"]["ref"])
        git(work, "merge", "-q", "--no-ff", "-m", f"Merge pull request #{number}", head)
        git(work, "push", "-q", "origin", pull["base"]["ref"])
        self.items[number].update(state="closed", merged=True)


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


def agent(world: dict[str, Any], n: int, github: Any = None) -> at.Agent:
    gh = github or world["github"]
    return at.Agent(gh, world["clones"][n], world["clock"], settle=0.05, pause=lambda _: None)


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
        return agent(world, n).start(f"task {n}", scope=at.MULTI)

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
    track = integration.start("odds", scope=at.MULTI)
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
    track = integration.start("xg", scope=at.MULTI)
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


class Flaky:
    """A FakeGitHub view that fails the way the network does. ``down`` fails every
    call, ``failing`` names calls that fail, ``hidden`` delays list consistency for a
    number of reads, ``lose_create`` creates the Issue but loses the response."""

    def __init__(self, github: FakeGitHub) -> None:
        self.github, self.down = github, False
        self.failing: set[str] = set()
        self.hidden: dict[int, int] = {}
        self.lose_create = False

    def check(self, name: str) -> None:
        if self.down or name in self.failing:
            raise at.Unavailable("GitHub is unavailable: HTTP 503")

    def __getattr__(self, name: str) -> Any:
        target = getattr(self.github, name)

        def call(*args: Any, **kwargs: Any) -> Any:
            self.check(name)
            return target(*args, **kwargs)

        return call

    def issues(self) -> list[dict[str, Any]]:
        self.check("issues")
        listed = []
        for issue in self.github.issues():
            if self.hidden.get(issue["number"], 0) > 0:
                self.hidden[issue["number"]] -= 1
                continue
            listed.append(issue)
        return listed

    def create_issue(self, title: str, body: str) -> dict[str, Any]:
        self.check("create_issue")
        created = self.github.create_issue(title, body)
        if self.lose_create:
            raise at.Unavailable("GitHub is unavailable: i/o timeout")
        return created


def side_effects(world: dict[str, Any]) -> tuple[int, int, str]:
    gh = world["github"]
    issues = sum(1 for i in gh.items.values() if "head" not in i)
    pulls = sum(1 for i in gh.items.values() if "head" in i)
    return issues, pulls, git(world["origin"], "branch", "--list", "integration/*")


def test_outage_keeps_task_pending_without_side_effects_then_recovers(
    world: dict[str, Any],
) -> None:
    flaky = Flaky(world["github"])
    flaky.down = True
    worker = agent(world, 0, flaky)
    for _ in range(3):  # a prolonged outage: repeated starts and commands
        pending = worker.start("api")
        assert pending.pending and pending.number == 0
        with pytest.raises(at.Unavailable, match="Delivery pending"):
            _ = worker.current().base
        with pytest.raises(at.Unavailable):
            worker.checkpoint("note")
    assert side_effects(world) == (0, 0, "")
    args = argparse.Namespace(action="base")
    assert at.run(worker, args) == "main"  # local work only
    flaky.down = False
    recovered = worker.current()  # any later command rechecks on its own
    assert (recovered.mode, recovered.pending) == (at.PRIMARY, "")
    assert side_effects(world) == (1, 0, "")
    assert "pending" not in worker.state()


def test_lost_create_response_is_found_again_not_duplicated(world: dict[str, Any]) -> None:
    flaky = Flaky(world["github"])
    flaky.lose_create = True
    assert agent(world, 0, flaky).start("api").mode == at.PRIMARY
    assert side_effects(world)[0] == 1
    # Lost response and a list that is not yet consistent: pending, then found by nonce.
    flaky.hidden = {2: 10}
    worker = agent(world, 1, flaky)
    assert worker.start("odds", scope=at.MULTI).pending
    flaky.lose_create, flaky.hidden = False, {}
    assert worker.current().mode == at.INTEGRATION
    assert side_effects(world)[0] == 2  # Issues: #1, #2; the mother PR is #3
    assert side_effects(world)[1] == 1


def test_inconsistent_list_is_retried_never_demoted(world: dict[str, Any]) -> None:
    flaky = Flaky(world["github"])
    flaky.hidden = {1: 2}  # the new registration shows up on the third read
    assert agent(world, 0, flaky).start("api").mode == at.PRIMARY
    flaky.hidden = {2: 1000}  # never shows up: pending, and its record is untouched
    pending = agent(world, 1, flaky).start("odds")
    assert pending.pending and pending.mode == at.PRIMARY
    assert "mode: PRIMARY" in world["github"].items[2]["body"]
    assert side_effects(world)[1:] == (0, "")


def test_confirmed_other_owner_after_recovery_means_integration(world: dict[str, Any]) -> None:
    agent(world, 0).start("api")
    flaky = Flaky(world["github"])
    flaky.failing = {"issues"}
    worker = agent(world, 1, flaky)
    assert worker.start("odds", scope=at.MULTI).pending
    assert side_effects(world)[1:] == (0, "")
    flaky.failing = set()
    track = worker.current()
    assert track.mode == at.INTEGRATION and not track.pending
    again = worker.start("odds")
    assert again.fields["mother_pr"] == track.fields["mother_pr"]
    mother = world["github"].items[int(track.fields["mother_pr"])]
    assert {"name": at.MOTHER_LABEL} in mother["labels"]
    assert side_effects(world)[1] == 1


def test_explicit_integration_survives_outage_and_is_not_promoted(world: dict[str, Any]) -> None:
    flaky = Flaky(world["github"])
    flaky.down = True
    worker = agent(world, 0, flaky)
    assert worker.start("odds", integration=True).pending
    flaky.down = False
    assert worker.current().mode == at.INTEGRATION
    assert (
        world["github"].issues() and at.Agent(world["github"], world["clones"][0]).primary() is None
    )


def test_merge_revalidates_primary_ownership_immediately_before(world: dict[str, Any]) -> None:
    gh = world["github"]
    flaky = Flaky(gh)
    primary = agent(world, 0, flaky)
    primary.start("api")
    push_change(world["clones"][0], "ft/api", "main", "api.txt")
    pull = gh.create_pull("ft/api", "main", "api", "", False)
    flaky.failing = {"issues"}  # ownership cannot be read: nothing merges
    with pytest.raises(at.Unavailable, match="Merge paused"):
        primary.merge(pull)
    assert gh.items[pull]["state"] == "open"
    flaky.failing = set()
    world["clock"].at += at.STALE + timedelta(minutes=1)
    agent(world, 1).start("lineups")  # abandons the silent primary and takes over
    with pytest.raises(at.Blocked):
        primary.merge(pull)
    assert gh.items[pull]["state"] == "open"
    assert "api.txt" not in git(world["origin"], "ls-tree", "--name-only", "main")


def test_simultaneous_startup_with_flaky_reads_elects_one_primary(world: dict[str, Any]) -> None:
    barrier = threading.Barrier(6)
    views = [Flaky(world["github"]) for _ in range(6)]
    for n in (0, 3):
        views[n].failing = {"issues"}

    def begin(n: int) -> at.Registration:
        barrier.wait()
        return agent(world, n, views[n]).start(f"task {n}", scope=at.MULTI)

    with ThreadPoolExecutor(6) as pool:
        first = list(pool.map(begin, range(6)))
    assert [bool(r.pending) for r in first].count(True) == 2
    assert [r.mode for r in first if not r.pending].count(at.PRIMARY) <= 1
    for view in views:
        view.failing = set()
    final = [agent(world, n, views[n]).current() for n in range(6)]
    modes = [r.mode for r in final]
    assert modes.count(at.PRIMARY) == 1 and not any(r.pending for r in final)
    assert next(r for r in final if r.mode == at.PRIMARY).number == min(r.number for r in final)
    issues, pulls, branches = side_effects(world)
    assert (issues, pulls, len(branches.split())) == (6, 5, 5)


def test_cli_classifies_failures_and_backs_off_with_jitter() -> None:
    calls: list[list[str]] = []
    pauses: list[float] = []
    script: list[Any] = []

    def runner(command: list[str], **_: Any) -> Any:
        calls.append(command)
        outcome = script.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return subprocess.CompletedProcess(command, 0, stdout=outcome)

    def failure(stderr: str) -> subprocess.CalledProcessError:
        return subprocess.CalledProcessError(1, "gh", stderr=stderr)

    cli = at.GitHubCLI(runner=runner, pause=pauses.append)
    script[:] = [
        failure("HTTP 502: Bad Gateway"),
        failure("API rate limit exceeded for user (HTTP 403)"),
        subprocess.TimeoutExpired("gh", 60),
        "{",  # truncated body
        '{"number": 7}',
    ]
    assert cli.issue(7) == {"number": 7}
    assert len(calls) == 5 and len(pauses) == 4
    assert all(2**i / 2 <= p <= 2**i for i, p in enumerate(pauses))
    calls.clear()
    script[:] = [failure("HTTP 404: Not Found")]
    with pytest.raises(at.Blocked) as refused:
        cli.issue(7)
    assert not isinstance(refused.value, at.Unavailable) and len(calls) == 1
    calls.clear()
    script[:] = [failure("HTTP 503")]
    with pytest.raises(at.Unavailable):
        cli.create_issue("t", "b")  # a POST runs once; callers deduplicate
    assert len(calls) == 1
    calls.clear()
    pauses.clear()
    script[:] = [failure("dial tcp: i/o timeout")] * at.ATTEMPTS
    with pytest.raises(at.Unavailable):
        cli.issue(7)
    assert len(calls) == at.ATTEMPTS and sum(pauses) <= 15


def open_draft(world: dict[str, Any], worker: at.Agent, n: int, branch: str, name: str) -> int:
    base, draft = worker.delivery_target(branch)
    push_change(world["clones"][n], branch, base, name)
    number: int = world["github"].create_pull(branch, base, name, "", draft)
    worker.checkpoint("", branch=branch, pr=str(number))
    return number


def test_single_pr_task_is_one_standalone_draft_pr_gated_by_the_owner(
    world: dict[str, Any],
) -> None:
    gh, clock = world["github"], world["clock"]
    agent(world, 0).start("api")
    worker = agent(world, 1)
    track = worker.start("typo", scope=at.SINGLE)
    assert (track.mode, track.standalone, track.base) == (at.INTEGRATION, True, "main")
    assert side_effects(world)[1:] == (0, "")  # no mother PR, no integration branch
    pull = open_draft(world, worker, 1, "fix/typo", "typo.txt")
    assert gh.items[pull]["draft"] and gh.items[pull]["base"]["ref"] == "main"
    with pytest.raises(at.Blocked, match="needs the owner"):
        worker.merge(pull)
    gh.owner_authorizes(pull)
    gh.labelled[pull] = clock.at = datetime.now(UTC) - timedelta(days=1)  # before the head
    with pytest.raises(at.Blocked, match="predates"):
        worker.merge(pull)
    gh.labelled[pull] = datetime.now(UTC) + timedelta(seconds=1)
    push_change(world["clones"][0], "ft/other", "main", "other.txt")  # main moves on
    other = gh.create_pull("ft/other", "main", "other", "", False)
    with pytest.raises(at.Blocked, match="not task"):
        worker.merge(other)  # an integration task reaches main only through its own PR
    worker.merge(pull)
    assert "typo.txt" in git(world["origin"], "ls-tree", "--name-only", "main")
    assert side_effects(world)[1] == 2


def test_second_pr_expands_into_mother_pr_keeping_the_first(world: dict[str, Any]) -> None:
    gh = world["github"]
    agent(world, 0).start("api")
    flaky = Flaky(gh)
    worker = agent(world, 1, flaky)
    assert worker.start("odds").fields["scope"] == at.UNKNOWN  # uncertain: no mother yet
    first = open_draft(world, worker, 1, "ft/odds-a", "a.txt")
    assert side_effects(world)[1:] == (1, "")
    flaky.failing = {"retarget"}  # interrupted half way through the expansion
    with pytest.raises(at.Unavailable):
        worker.delivery_target("ft/odds-b")
    flaky.failing = set()
    base, draft = worker.delivery_target("ft/odds-b")
    track = worker.current()
    assert (track.fields["scope"], base, draft) == (at.MULTI, track.base, False)
    assert base.startswith("integration/") and track.fields["mother_pr"]
    assert gh.items[first]["base"]["ref"] == base and gh.items[first]["state"] == "open"
    assert side_effects(world)[1] == 2  # the first PR and exactly one mother PR
    # The adopted PR is a child now: sync it with its base, then the agent merges it.
    clone = world["clones"][1]
    git(clone, "fetch", "-q", "origin")
    git(clone, "switch", "-q", "ft/odds-a")
    git(clone, "merge", "-q", "--no-edit", f"origin/{base}")
    git(clone, "push", "-q", "origin", "ft/odds-a")
    worker.merge(first)
    assert "a.txt" in git(world["origin"], "ls-tree", "--name-only", base)


def test_unused_mother_pr_consolidates_into_one_standalone_pr(world: dict[str, Any]) -> None:
    gh = world["github"]
    agent(world, 0).start("api")
    flaky = Flaky(gh)
    worker = agent(world, 1, flaky)
    track = worker.start("xg", scope=at.MULTI)
    mother, branch = int(track.fields["mother_pr"]), track.fields["integration_branch"]
    push_change(world["clones"][1], "ft/xg", branch, "xg.txt")
    child = gh.create_pull("ft/xg", branch, "xg", "", False)
    flaky.failing = {"close_pull"}  # interrupted after the child was retargeted
    with pytest.raises(at.Unavailable):
        worker.set_scope(at.SINGLE)
    flaky.failing = set()
    assert "consolidated" in worker.set_scope(at.SINGLE)
    track = worker.current()
    assert track.standalone and (track.fields["pr"], track.fields["branch"]) == (
        str(child),
        "ft/xg",
    )
    assert gh.items[mother]["state"] == "closed"
    assert gh.items[child]["draft"] and gh.items[child]["base"]["ref"] == "main"
    assert side_effects(world)[1:] == (2, "")  # no new PR, integration branch removed
    with pytest.raises(at.Blocked, match="needs the owner"):
        worker.merge(child)


def test_mother_pr_with_merged_work_is_kept_as_the_single_pr(world: dict[str, Any]) -> None:
    gh = world["github"]
    agent(world, 0).start("api")
    worker = agent(world, 1)
    track = worker.start("xg", scope=at.MULTI)
    branch = track.base
    push_change(world["clones"][1], "ft/xg", branch, "xg.txt")
    worker.merge(gh.create_pull("ft/xg", branch, "xg", "", False))
    assert "already carries merged work" in worker.set_scope(at.SINGLE)
    assert gh.items[int(track.fields["mother_pr"])]["state"] == "open"
    assert worker.current().base == branch


def test_simultaneous_mixed_scopes_create_mother_prs_only_for_multi(
    world: dict[str, Any],
) -> None:
    barrier = threading.Barrier(6)
    scopes = [at.SINGLE, at.MULTI, at.UNKNOWN, at.MULTI, at.SINGLE, at.UNKNOWN]

    def begin(n: int) -> at.Registration:
        barrier.wait()
        return agent(world, n).start(f"task {n}", scope=scopes[n])

    with ThreadPoolExecutor(6) as pool:
        tracks = list(pool.map(begin, range(6)))
    assert [t.mode for t in tracks].count(at.PRIMARY) == 1
    mothers = [t for t in tracks if t.fields["mother_pr"]]
    assert all(t.mode == at.INTEGRATION and t.fields["scope"] == at.MULTI for t in mothers)
    expected = sum(1 for t in tracks if t.mode == at.INTEGRATION and t.fields["scope"] == at.MULTI)
    assert len(mothers) == expected and side_effects(world)[1] == expected
    assert all(t.base == "main" for t in tracks if t.fields["scope"] != at.MULTI)


def test_pr_delivery_publishes_standalone_prs_only_as_drafts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import pr_delivery
    from scripts.pr_assessment import Blocked

    sync = tmp_path / "sync.json"
    monkeypatch.setattr(pr_delivery, "SYNC", sync)
    sync.write_text('{"branch": "fix/typo", "base_ref": "main", "draft": true}')
    pull = {"state": "open", "draft": False, "base": {"ref": "main"}}
    with pytest.raises(Blocked, match="open, draft PR against main"):
        pr_delivery.publish(pull, {}, {}, opening=True)
    sync.write_text('{"branch": "fix/typo", "base_ref": "main"}')
    with pytest.raises(Blocked, match="open, ready PR against main"):
        pr_delivery.publish({**pull, "draft": True}, {}, {}, opening=True)


def commit_push(tree: Path, branch: str, name: str, text: str) -> str:
    path = tree / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(tree, "add", name)
    git(tree, "commit", "-q", "-m", name)
    git(tree, "push", "-q", "origin", branch)
    return git(tree, "rev-parse", "HEAD")


def test_primary_adopts_its_own_earlier_standalone_integration_pr(world: dict[str, Any]) -> None:
    gh, clock = world["github"], world["clock"]
    clone = world["clones"][1]
    elsewhere = agent(world, 2)  # another clone holds primary ownership first
    elsewhere.start("PIC PR 6 guards")
    tree = clone.parent / "pic5"
    git(clone, "worktree", "add", "-q", "--detach", str(tree), "origin/main")
    earlier = at.Agent(gh, tree, clock, settle=0.05, pause=lambda _: None)
    track = earlier.start("PIC PR 5 assessments", scope=at.SINGLE)
    assert track.standalone
    git(tree, "switch", "-q", "-c", "ft/pic5")
    operation = "infrastructure/release/operations/pic5.json"
    protected = '{"version":1,"classification":"APPROVAL_REQUIRED","operations":[]}'
    commit_push(tree, "ft/pic5", "pic5.txt", "pic5")
    head = commit_push(tree, "ft/pic5", operation, protected)
    pull = gh.create_pull("ft/pic5", "main", "PIC PR 5", "", True)
    earlier.checkpoint("", branch="ft/pic5", pr=str(pull))
    gh.runs[head] = [("ci", "success")]
    with pytest.raises(at.Blocked, match="belongs to INTEGRATION task"):
        elsewhere.merge(pull)  # a primary never merges another task's PR implicitly
    earlier.done()
    with pytest.raises(at.Blocked, match="No worktree of this clone"):
        elsewhere.merge(pull, "PIC")  # not this clone's own registration
    elsewhere.done()

    primary = agent(world, 1)
    assert primary.start("PIC PR 7 fence").mode == at.PRIMARY
    passed = {"status": "success", "jobs": [{"name": "python", "status": "success"}]}
    primary.local_ci = lambda base, sha: passed  # type: ignore[method-assign,assignment]
    claimant = track.number
    with pytest.raises(at.Blocked, match="not both in programme"):
        primary.merge(pull, "V3")
    with pytest.raises(at.Blocked, match="protected release operation"):
        primary.merge(pull, "PIC")
    head = commit_push(
        tree, "ft/pic5", operation, '{"version":1,"classification":"NONE","operations":[]}'
    )
    gh.runs[head] = [("ci", "success"), ("integration", "in_progress")]
    with pytest.raises(at.Blocked, match="not verified: integration=in_progress"):
        primary.merge(pull, "PIC")
    gh.runs[head] = [("ci", "success"), ("integration", "success")]
    (tree / "wip.txt").write_text("unfinished")
    with pytest.raises(at.Blocked, match="uncommitted work"):
        primary.merge(pull, "PIC")
    (tree / "wip.txt").unlink()
    assert gh.items[pull]["state"] == "open"
    report = primary.merge(pull, "PIC")
    assert "pic5.txt" in git(world["origin"], "ls-tree", "--name-only", "main")
    assert any("Adopted by primary task" in line for line in report)
    assert gh.items[claimant]["state"] == "closed"
    assert at.parse(gh.items[claimant]["body"])["status"] == "DONE"  # type: ignore[index]
    assert not tree.exists()  # its clean worktree is cleaned up after the merge


def test_adoption_never_bypasses_mother_prs_or_active_tasks(world: dict[str, Any]) -> None:
    gh = world["github"]
    agent(world, 2).start("PIC PR 6 guards")
    clone = world["clones"][1]
    tree = clone.parent / "pic8"
    git(clone, "worktree", "add", "-q", "--detach", str(tree), "origin/main")
    earlier = at.Agent(gh, tree, world["clock"], settle=0.05, pause=lambda _: None)
    track = earlier.start("PIC PR 8 multi", scope=at.MULTI)
    mother = int(track.fields["mother_pr"])
    with pytest.raises(at.Blocked, match="needs the owner"):
        agent(world, 2).merge(mother, "PIC")  # mother PRs keep the owner's label
    git(tree, "switch", "-q", "-c", "ft/pic9")
    worker = at.Agent(gh, clone, world["clock"], settle=0.05, pause=lambda _: None)
    worker.start("PIC PR 9 single", scope=at.SINGLE)
    git(clone, "switch", "-q", "-c", "ft/pic9b", "origin/main")
    head = commit_push(clone, "ft/pic9b", "pic9.txt", "pic9")
    pull = gh.create_pull("ft/pic9b", "main", "PIC PR 9", "", True)
    worker.checkpoint("", branch="ft/pic9b", pr=str(pull))
    gh.runs[head] = [("ci", "success")]
    with pytest.raises(at.Blocked, match="ACTIVE and active"):
        agent(world, 2).merge(pull, "PIC")  # still being worked: no competing adoption


def standalone_draft(world: dict[str, Any], n: int, task: str) -> tuple[at.Agent, int, str]:
    worker = agent(world, n)
    assert worker.start(task, scope=at.SINGLE).mode == at.INTEGRATION
    pull = open_draft(world, worker, n, f"ft/{task}", f"{task}.txt")
    head = git(world["clones"][n], "rev-parse", "HEAD")
    world["github"].runs[head] = [("ci", "success")]
    return worker, pull, head


def test_standalone_task_delivers_normally_once_it_safely_acquires_primary(
    world: dict[str, Any],
) -> None:
    gh = world["github"]
    first = agent(world, 0)
    first.start("api")
    worker, pull, _ = standalone_draft(world, 1, "typo")
    with pytest.raises(at.Blocked, match="needs the owner"):
        worker.merge(pull)  # another primary is active: the label still decides
    assert worker.current().mode == at.INTEGRATION
    first.done()
    worker.merge(pull)  # no active primary: promoted, elected, merged without the label
    assert "typo.txt" in git(world["origin"], "ls-tree", "--name-only", "main")
    assert worker.current().mode == at.PRIMARY and not gh.labelled


def test_concurrent_promotions_elect_one_primary(world: dict[str, Any]) -> None:
    gh = world["github"]
    first = agent(world, 0)
    first.start("api")
    racers = [standalone_draft(world, n, f"fix{n}") for n in (1, 2, 3)]
    first.done()

    def attempt(racer: tuple[at.Agent, int, str]) -> str:
        try:
            racer[0].merge(racer[1])
            return "merged"
        except at.Blocked as error:
            return str(error)

    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(attempt, racers))
    assert results.count("merged") == 1  # exactly one task acquires primary ownership
    assert all("needs the owner" in r for r in results if r != "merged")
    modes = [at.parse(gh.items[r[0].current().number]["body"])["mode"] for r in racers]  # type: ignore[index]
    winner = results.index("merged")
    assert modes == [at.PRIMARY if n == winner else at.INTEGRATION for n in range(3)]


def test_promotion_survives_outages_and_interruptions(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    gh = world["github"]
    first = agent(world, 0)
    first.start("api")
    _, pull, _ = standalone_draft(world, 1, "typo")
    first.done()
    flaky = Flaky(gh)
    worker = agent(world, 1, flaky)
    flaky.failing = {"issues"}  # ownership unreadable: nothing changes, nothing merges
    with pytest.raises(at.Unavailable, match="Delivery paused"):
        worker.merge(pull)
    flaky.failing = set()
    assert worker.current().mode == at.INTEGRATION and gh.items[pull]["state"] == "open"

    def interrupted(number: int) -> int:
        raise at.Unavailable("GitHub is unavailable: HTTP 503")

    monkeypatch.setattr(worker, "elect", interrupted)  # interrupted after recording PRIMARY
    with pytest.raises(at.Unavailable, match="Delivery paused"):
        worker.merge(pull)
    assert gh.items[pull]["state"] == "open"
    monkeypatch.undo()
    worker.merge(pull)  # the rerun revalidates the recorded ownership and completes
    assert "typo.txt" in git(world["origin"], "ls-tree", "--name-only", "main")


def test_agent_ready_marks_only_own_verified_standalone_prs(world: dict[str, Any]) -> None:
    gh = world["github"]
    agent(world, 0).start("api")
    worker, pull, head = standalone_draft(world, 1, "typo")
    other, theirs, _ = standalone_draft(world, 2, "other")
    with pytest.raises(at.Blocked, match="not task"):
        worker.ready(theirs)
    gh.runs[head] = [("ci", "success"), ("integration", "failure")]
    with pytest.raises(at.Blocked, match="integration=failure"):
        worker.ready(pull)
    gh.runs[head] = []
    with pytest.raises(at.Blocked, match="no signed local CI evidence"):
        worker.ready(pull)  # the exact integrated revision must have been verified
    go = {"name": "go", "status": "failure", "failures": ["a.go: complexity (cyclop)"]}
    runs: dict[str, dict[str, Any]] = {
        head: {"status": "failure", "jobs": [go, {"name": "python", "status": "not_run"}]}
    }
    worker.local_ci = lambda base, sha: runs.get(sha)  # type: ignore[method-assign,assignment]
    with pytest.raises(at.Blocked, match="did not verify every applicable job"):
        worker.ready(pull)  # a job that never ran is unverified
    runs[head]["jobs"][1]["status"] = "success"
    with pytest.raises(at.Blocked, match="no signed baseline"):
        worker.ready(pull)  # signed failed evidence alone is never success
    base = git(world["clones"][1], "rev-parse", "origin/main")
    runs[base] = {"status": "failure", "jobs": [{**go, "failures": ["b.go: x (cyclop)"]}]}
    with pytest.raises(at.Blocked, match="not on"):
        worker.ready(pull)  # a failure the baseline does not show is a regression
    runs[base]["jobs"][0]["failures"].append("a.go: complexity (cyclop)")
    note = worker.ready(pull)
    assert "ready for review" in note and "pre-existing" in note
    assert not gh.items[pull]["draft"]
    with pytest.raises(at.Blocked, match="needs the owner"):
        worker.merge(pull)  # ready for review is not authorization while another is primary
    push_change(world["clones"][0], "ft/main", "main", "moved.txt")
    agent(world, 0).merge(gh.create_pull("ft/main", "main", "moved", "", False))
    with pytest.raises(at.Blocked, match="Integrate the current main"):
        other.ready(theirs)
    multi = agent(world, 3).start("xg", scope=at.MULTI)
    with pytest.raises(at.Blocked, match="mother PR"):
        agent(world, 3).ready(int(multi.fields["mother_pr"]))


PASSED_CI: dict[str, Any] = {"status": "success", "jobs": [{"name": "python", "status": "success"}]}


def queued(world: dict[str, Any], n: int, task: str) -> tuple[at.Agent, int]:
    """A standalone task whose verified PR waits for the next primary turn."""
    worker, pull, _ = standalone_draft(world, n, task)
    worker.local_ci = lambda base, sha: PASSED_CI  # type: ignore[method-assign,assignment]
    worker.ready(pull)
    assert worker.current().fields["status"] == at.VERIFIED
    return worker, pull


def test_verified_standalone_task_takes_the_next_turn_despite_new_arrivals(
    world: dict[str, Any],
) -> None:
    holder = agent(world, 0)
    holder.start("api")
    worker, pull = queued(world, 1, "typo")
    with pytest.raises(at.Blocked, match="needs the owner"):
        worker.merge(pull)  # the holder is never preempted
    holder.done()
    for n, task in ((2, "odds"), (3, "xg")):  # continuous arrivals yield to the queue
        assert agent(world, n).start(task).mode == at.INTEGRATION
    worker.merge(pull)
    assert worker.current().mode == at.PRIMARY
    assert "typo.txt" in git(world["origin"], "ls-tree", "--name-only", "main")
    worker.done()
    assert agent(world, 4).start("ratings").mode == at.PRIMARY  # queue empty again


def test_queue_never_preempts_a_newer_holder_and_idle_entries_lose_their_turn(
    world: dict[str, Any],
) -> None:
    gh, clock = world["github"], world["clock"]
    first = agent(world, 0)
    first.start("api")
    worker, pull, _ = standalone_draft(world, 1, "typo")
    first.done()
    holder = agent(world, 2)
    assert holder.start("odds").mode == at.PRIMARY  # typo was not yet verified
    worker.local_ci = lambda base, sha: PASSED_CI  # type: ignore[method-assign,assignment]
    worker.ready(pull)
    push_change(world["clones"][2], "ft/odds", "main", "odds.txt")
    holder.merge(gh.create_pull("ft/odds", "main", "odds", "", False))  # still the owner
    holder.done()
    clock.at += at.STALE + timedelta(minutes=1)  # the queued agent never came back
    assert agent(world, 3).start("xg").mode == at.PRIMARY


def test_queued_promotion_races_simultaneous_registrations(world: dict[str, Any]) -> None:
    holder = agent(world, 0)
    holder.start("api")
    worker, pull = queued(world, 1, "typo")
    holder.done()

    def promote() -> str:
        worker.merge(pull)
        return at.PRIMARY

    def register(n: int) -> str:
        return agent(world, n).start(f"task{n}").mode

    with ThreadPoolExecutor(4) as pool:
        jobs = [pool.submit(promote)] + [pool.submit(register, n) for n in (2, 3, 4)]
        modes = [job.result() for job in jobs]
    assert modes == [at.PRIMARY, at.INTEGRATION, at.INTEGRATION, at.INTEGRATION]
    assert at.Agent(world["github"], world["clones"][0]).active_primaries() == [
        worker.current().number
    ]


def test_queue_reads_survive_outages_without_changing_ownership(world: dict[str, Any]) -> None:
    holder = agent(world, 0)
    holder.start("api")
    _, pull = queued(world, 1, "typo")
    holder.done()
    flaky = Flaky(world["github"])
    flaky.failing = {"issues"}
    newcomer = agent(world, 2, flaky)
    assert newcomer.start("odds").pending  # unknown queue: nothing decided or recorded
    flaky.failing = set()
    assert newcomer.current().mode == at.INTEGRATION  # the recheck honours the queue
    assert world["github"].items[pull]["state"] == "open"
