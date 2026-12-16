"""Concurrent agent delivery over GitHub registrations, on real Git checkouts.

A bare repository is the shared remote and each agent has its own clone. Only
GitHub's Issue/PR API is simulated; its merges are real Git merges.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts import agent_tasks as at
from scripts.worktree_cleanup import Cleaner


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
        self.items[number].update(
            state="closed", merged=True, merged_at=datetime.now(UTC).isoformat()
        )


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


PASSED_CI: dict[str, Any] = {
    "status": "success",
    "plan": ["python"],
    "jobs": [{"name": "python", "status": "success"}],
}


def agent(world: dict[str, Any], n: int, github: Any = None) -> at.Agent:
    """An agent whose local CI evidence comes from ``world["ci"]`` (base, head) -> record;
    by default every exact revision is verified."""
    gh = github or world["github"]
    worker = at.Agent(gh, world["clones"][n], world["clock"], settle=0.05, pause=lambda _: None)
    ci = world.setdefault("ci", {})

    def evidence(base: str, head: str, targeted: bool = False) -> dict[str, Any] | None:
        ci.setdefault("reads", []).append(("targeted" if targeted else "full", base, head))
        if targeted:  # never passes by default: only a recorded targeted run counts
            return ci.get(("targeted", base, head))
        found: dict[str, Any] | None = ci.get((base, head))
        return found if found or ci.get("strict") else PASSED_CI

    def reproduce(base: str, jobs: set[str]) -> dict[str, Any] | None:
        # The targeted baseline the runner would sign: only these jobs on the base.
        ci.setdefault("reproduced", []).append((base, frozenset(jobs)))
        return ci.get((base, base))

    worker.local_ci = evidence  # type: ignore[method-assign,assignment]
    worker.reproduce = reproduce  # type: ignore[method-assign,assignment]
    return worker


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


def test_mother_pr_merges_only_after_owner_authorization_of_its_head(world: dict[str, Any]) -> None:
    gh, clock = world["github"], world["clock"]
    agent(world, 0).start("api", scope=at.MULTI)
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
        pending = worker.start("api", scope=at.MULTI)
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


def test_agent_start_prints_shared_workflow_reminders(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = agent(world, 0)
    monkeypatch.setattr(at, "provision", lambda _: "\nmf-dev: database mf_dev_task")
    message = at.run(
        worker,
        argparse.Namespace(action="start", task="docs", integration=False, scope=at.SINGLE),
    )
    assert "AGENTS.md" in message and "docs/agents/README.md" in message
    assert str(worker.cwd) in message
    assert "make local-ci" in message and "TEST_DATABASE_URL" in message
    assert "mf-dev PostgreSQL and Redis" in message
    assert "infrastructure/release/operations/<id>.json" in message


def test_lost_create_response_is_found_again_not_duplicated(world: dict[str, Any]) -> None:
    flaky = Flaky(world["github"])
    flaky.lose_create = True
    assert agent(world, 0, flaky).start("api", scope=at.MULTI).mode == at.PRIMARY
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
    assert agent(world, 0, flaky).start("api", scope=at.MULTI).mode == at.PRIMARY
    flaky.hidden = {2: 1000}  # never shows up: pending, and its record is untouched
    pending = agent(world, 1, flaky).start("odds", scope=at.MULTI)  # a programme claim
    assert pending.pending and pending.mode == at.PRIMARY
    assert "mode: PRIMARY" in world["github"].items[2]["body"]
    assert side_effects(world)[1:] == (0, "")


def test_a_different_task_never_adopts_the_checkouts_registration(world: dict[str, Any]) -> None:
    worker = agent(world, 0)
    first = worker.start("api")
    assert worker.start(" api ").number == first.number  # a resumed session
    with pytest.raises(at.Blocked, match=f"already holds task #{first.number}"):
        agent(world, 0).start("odds")  # another session in the same checkout
    assert side_effects(world)[0] == 1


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


def test_mother_pr_with_merged_work_is_kept_as_the_single_pr(world: dict[str, Any]) -> None:
    gh = world["github"]
    agent(world, 0).start("api", scope=at.MULTI)
    worker = agent(world, 1)
    track = worker.start("xg", scope=at.MULTI)
    branch = track.base
    push_change(world["clones"][1], "ft/xg", branch, "xg.txt")
    worker.merge(gh.create_pull("ft/xg", branch, "xg", "", False))
    assert "already carries merged work" in worker.set_scope(at.SINGLE)
    assert gh.items[int(track.fields["mother_pr"])]["state"] == "open"
    assert worker.current().base == branch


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


def main_files(world: dict[str, Any]) -> str:
    return git(world["origin"], "ls-tree", "--name-only", "main")


def sync_with_main(clone: Path, branch: str) -> str:
    git(clone, "fetch", "-q", "origin")
    git(clone, "switch", "-q", branch)
    git(clone, "merge", "-q", "--no-edit", "origin/main")
    git(clone, "push", "-q", "origin", branch)
    return git(clone, "rev-parse", "HEAD")


def test_single_pr_tasks_are_all_primary_and_merge_independently(world: dict[str, Any]) -> None:
    gh = world["github"]
    barrier = threading.Barrier(4)

    def begin(n: int) -> at.Registration:
        barrier.wait()
        return agent(world, n).start(f"fix {n}", scope=[at.SINGLE, at.UNKNOWN][n % 2])

    with ThreadPoolExecutor(4) as pool:
        tracks = list(pool.map(begin, range(4)))
    assert [t.mode for t in tracks] == [at.PRIMARY] * 4 and all(t.base == "main" for t in tracks)
    assert side_effects(world)[1:] == (0, "")  # no mother PRs for single-PR tasks
    workers = [agent(world, n) for n in range(4)]
    pulls = [open_draft(world, w, n, f"ft/fix{n}", f"fix{n}.txt") for n, w in enumerate(workers)]
    assert not any(gh.items[p]["draft"] for p in pulls)
    with pytest.raises(at.Blocked, match="belongs to task"):
        workers[0].merge(pulls[1])  # each task merges only its own PR
    workers[0].merge(pulls[0])
    with pytest.raises(at.Blocked, match="Integrate the current main"):
        workers[1].merge(pulls[1])  # concurrent merges: the later PR integrates main first
    for n in (1, 2, 3):
        sync_with_main(world["clones"][n], f"ft/fix{n}")
        workers[n].merge(pulls[n])
    assert all(f"fix{n}.txt" in main_files(world) for n in range(4))


def test_programme_ownership_ignores_single_tasks_and_never_preempts_a_holder(
    world: dict[str, Any],
) -> None:
    single = agent(world, 0)
    single.start("typo")  # lowest Issue number, single-PR
    first = open_draft(world, single, 0, "ft/typo-a", "a.txt")
    programme = agent(world, 1).start("odds", scope=at.MULTI)
    assert programme.mode == at.PRIMARY  # active single-PR tasks do not block it
    rival = agent(world, 2).start("xg", scope=at.MULTI)
    assert rival.mode == at.INTEGRATION and rival.fields["mother_pr"]
    # The lower-numbered single task expands: ownership is reassessed, the holder kept.
    base, _ = single.delivery_target("ft/typo-b")
    track = single.current()
    assert track.mode == at.INTEGRATION and base == track.fields["integration_branch"]
    assert world["github"].items[first]["base"]["ref"] == base  # kept, now a child
    assert agent(world, 1).current().mode == at.PRIMARY
    assert agent(world, 0).primary() == programme.number


def test_expansion_without_a_programme_keeps_delivering_to_main(world: dict[str, Any]) -> None:
    worker = agent(world, 0)
    worker.start("api")
    first = open_draft(world, worker, 0, "ft/api-a", "a.txt")
    base, draft = worker.delivery_target("ft/api-b")
    track = worker.current()
    assert (track.mode, track.fields["scope"], base, draft) == (at.PRIMARY, at.MULTI, "main", False)
    assert world["github"].items[first]["base"]["ref"] == "main"
    assert side_effects(world)[1:] == (1, "")  # no mother PR
    assert agent(world, 1).start("xg", scope=at.MULTI).mode == at.INTEGRATION


def test_interrupted_expansion_into_a_mother_pr_completes_and_keeps_the_first_pr(
    world: dict[str, Any],
) -> None:
    gh = world["github"]
    agent(world, 0).start("api", scope=at.MULTI)
    flaky = Flaky(gh)
    worker = agent(world, 1, flaky)
    assert worker.start("odds").mode == at.PRIMARY  # unknown scope: standalone first
    first = open_draft(world, worker, 1, "ft/odds-a", "a.txt")
    flaky.failing = {"retarget"}  # interrupted half way through the expansion
    with pytest.raises(at.Unavailable):
        worker.delivery_target("ft/odds-b")
    flaky.failing = set()
    base, _ = worker.delivery_target("ft/odds-b")
    track = worker.current()
    assert (track.mode, track.fields["scope"]) == (at.INTEGRATION, at.MULTI)
    assert gh.items[first]["base"]["ref"] == base and gh.items[first]["state"] == "open"
    assert side_effects(world)[1] == 2  # the first PR and exactly one mother PR
    sync = world["clones"][1]
    git(sync, "fetch", "-q", "origin")
    git(sync, "switch", "-q", "ft/odds-a")
    git(sync, "merge", "-q", "--no-edit", f"origin/{base}")
    git(sync, "push", "-q", "origin", "ft/odds-a")
    worker.merge(first)  # children merge into the integration branch without the label
    assert "a.txt" in git(world["origin"], "ls-tree", "--name-only", base)
    with pytest.raises(at.Blocked, match="needs the owner"):
        worker.merge(int(track.fields["mother_pr"]))


def test_unused_mother_pr_consolidates_into_a_primary_single_pr_task(
    world: dict[str, Any],
) -> None:
    gh = world["github"]
    agent(world, 0).start("api", scope=at.MULTI)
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
    assert (track.mode, track.standalone, track.fields["pr"]) == (at.PRIMARY, True, str(child))
    assert gh.items[mother]["state"] == "closed" and gh.items[child]["base"]["ref"] == "main"
    assert side_effects(world)[1:] == (2, "")  # no new PR, integration branch removed
    sync_with_main(world["clones"][1], "ft/xg")
    worker.merge(child)  # an independent single-PR task now: no label needed
    assert "xg.txt" in main_files(world)


def test_mother_and_child_workflow_only_for_the_competing_programme(
    world: dict[str, Any],
) -> None:
    gh = world["github"]
    holder, rival = agent(world, 0), agent(world, 1)
    holder.start("api", scope=at.MULTI)
    track = rival.start("odds", scope=at.MULTI)
    base, clone = track.base, world["clones"][1]
    push_change(clone, "ft/odds-feed", base, "feed.txt")
    child = gh.create_pull("ft/odds-feed", base, "feed", "", False)
    with pytest.raises(at.Blocked, match="delivers to main"):
        holder.merge(child)
    rival.merge(child)
    assert "feed.txt" in git(world["origin"], "ls-tree", "--name-only", base)
    push_change(clone, "ft/stray", "main", "stray.txt")
    stray = gh.create_pull("ft/stray", "main", "stray", "", False)
    with pytest.raises(at.Blocked, match="INTEGRATION mode"):
        rival.merge(stray)  # the competing programme reaches main only via its mother PR
    holder.merge(stray)  # the primary programme delivers its PRs to main
    push_change(clone, "ft/late", base, "late.txt")
    push_change(clone, "ft/other", base, "other.txt")
    rival.merge(gh.create_pull("ft/other", base, "other", "", False))
    with pytest.raises(at.Blocked, match="Integrate the current"):
        rival.merge(gh.create_pull("ft/late", base, "late", "", False))


def test_programme_holder_is_revalidated_and_abandoned_holders_released(
    world: dict[str, Any],
) -> None:
    gh = world["github"]
    flaky = Flaky(gh)
    holder = agent(world, 0, flaky)
    holder.start("api", scope=at.MULTI)
    push_change(world["clones"][0], "ft/api", "main", "api.txt")
    pull = gh.create_pull("ft/api", "main", "api", "", False)
    flaky.failing = {"issues"}  # ownership cannot be read: nothing merges
    with pytest.raises(at.Unavailable, match="Merge paused"):
        holder.merge(pull)
    flaky.failing = set()
    world["clock"].at += at.STALE + timedelta(minutes=1)
    assert agent(world, 1).start("xg", scope=at.MULTI).mode == at.PRIMARY  # stale holder freed
    with pytest.raises(at.Blocked):
        holder.merge(pull)
    assert gh.items[pull]["state"] == "open" and "api.txt" not in main_files(world)


def test_interrupted_programme_claim_completes_on_rerun(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = agent(world, 0)

    def lost(number: int) -> int:
        raise at.Unavailable("GitHub is unavailable: HTTP 503")

    monkeypatch.setattr(worker, "elect", lost)
    assert worker.start("api", scope=at.MULTI).pending  # claim recorded, outcome unknown
    rival = agent(world, 1).start("xg", scope=at.MULTI)
    monkeypatch.undo()
    track = worker.current()
    owners = [t.mode for t in (track, agent(world, 1).current())]
    assert owners.count(at.PRIMARY) == 1 and rival.number > track.number


def test_merge_verifies_the_exact_integrated_revision(world: dict[str, Any]) -> None:
    gh, ci = world["github"], world.setdefault("ci", {})
    ci["strict"] = True
    worker = agent(world, 0)
    worker.start("migration")
    pull = open_draft(world, worker, 0, "ft/m1", "migration_1_a.sql")
    head = gh.pull(pull)["head"]["sha"]
    main = git(world["origin"], "rev-parse", "main")
    with pytest.raises(at.Blocked, match="no signed local CI evidence"):
        worker.merge(pull)
    go = {"name": "go", "status": "failure", "failures": ["a.go: complexity (cyclop)"]}
    ci[(main, head)] = {
        "status": "failure",
        "plan": ["go", "python"],
        "jobs": [go, {"name": "python", "status": "not_run"}],
    }
    with pytest.raises(at.Blocked, match="did not verify every applicable job"):
        worker.merge(pull)
    # An interrupted run's checkpoint, a run missing a planned job, a record without a
    # plan and a targeted baseline never stand in for a finished run of every job.
    passed = {"name": "python", "status": "success"}
    for record in (
        {"status": "running", "plan": ["python"], "jobs": [passed]},
        {"status": "success", "plan": ["python", "storage"], "jobs": [passed]},
        {"status": "success", "jobs": [passed]},
        {"status": "success", "plan": ["python"], "only": ["python"], "jobs": [passed]},
        # "not_run" (an interrupted or stopped job) never passes, even for setup.
        {"status": "success", "plan": [], "jobs": [{"name": "dependencies", "status": "not_run"}]},
    ):
        ci[(main, head)] = record
        with pytest.raises(at.Blocked, match="did not verify every applicable job"):
            worker.merge(pull)
    ci[(main, head)] = {
        "status": "failure",
        "plan": ["go", "python"],
        "jobs": [go, {"name": "python", "status": "success"}],
    }
    with pytest.raises(at.Blocked, match="no usable baseline"):
        worker.merge(pull)  # signed failed evidence alone never authorizes delivery
    # Only the failed job is reproduced on main, never the whole suite.
    assert ci["reproduced"] == [(main, frozenset({"go"}))]
    unnamed = {"name": "go", "status": "failure", "failures": []}
    ci[(main, head)] = {"status": "failure", "plan": ["go"], "jobs": [unnamed]}
    with pytest.raises(at.Blocked, match="name no test or finding"):
        worker.merge(pull)
    # A failed migration on both sides never counts as pre-existing: no test ran.
    setup = {"name": "integration-core", "status": "failure", "failures": ["migration 1_a.sql"]}
    ci[(main, head)] = {"status": "failure", "plan": ["storage"], "jobs": [setup]}
    ci[(main, main)] = {"status": "failure", "jobs": [setup]}
    with pytest.raises(at.Blocked, match="did not run its tests"):
        worker.merge(pull)
    ci[(main, head)] = {
        "status": "failure",
        "plan": ["go", "python"],
        "jobs": [go, {"name": "python", "status": "success"}],
    }
    ci[(main, main)] = {"status": "failure", "jobs": [{**go, "failures": ["b.go: x (cyclop)"]}]}
    with pytest.raises(at.Blocked, match="not on"):
        worker.merge(pull)  # a failure the baseline does not show is a regression
    gh.runs[head] = [("hosted", "failure")]
    ci[(main, main)]["jobs"][0]["failures"].append("a.go: complexity (cyclop)")
    with pytest.raises(at.Blocked, match="hosted=failure"):
        worker.merge(pull)
    gh.runs[head] = []
    # A competing migration lands first: the stale verification no longer counts.
    other = agent(world, 1)
    other.start("migration b")
    rival = open_draft(world, other, 1, "ft/m2", "migration_1_b.sql")
    ci[(main, gh.pull(rival)["head"]["sha"])] = PASSED_CI
    other.merge(rival)
    with pytest.raises(at.Blocked, match="Integrate the current main"):
        worker.merge(pull)
    new_head = sync_with_main(world["clones"][0], "ft/m1")
    with pytest.raises(at.Blocked, match="no signed local CI evidence"):
        worker.merge(pull)  # evidence is bound to the exact base and head
    new_main = git(world["origin"], "rev-parse", "main")
    ci[(new_main, new_head)] = PASSED_CI
    assert "ready for review" in worker.ready(pull)
    worker.merge(pull)
    assert "migration_1_a.sql" in main_files(world)


def test_ambiguous_merge_answers_are_checked_against_github(world: dict[str, Any]) -> None:
    gh = world["github"]
    worker = agent(world, 0)
    worker.start("api")
    pull = open_draft(world, worker, 0, "ft/api", "api.txt")
    real = gh.merge

    def dropped(number: int, head: str, ready: bool) -> None:
        real(number, head, ready)  # GitHub merged, but the answer was lost
        raise at.Unavailable("GitHub merge step failed: timed out")

    gh.merge = dropped
    report = worker.merge(pull)
    assert report[0].startswith("Merged PR") and "api.txt" in main_files(world)
    rerun = worker.merge(pull)  # a rerun is safe: it reports and resumes cleanup
    assert rerun[0] == f"PR #{pull} is already merged."
    assert not any(line.startswith("Merged PR") for line in rerun)
    gh.merge = real
    second = open_draft(world, worker, 0, "ft/api-2", "api2.txt")

    def refused(number: int, head: str, ready: bool) -> None:
        raise at.Unavailable("GitHub merge step failed: timed out")

    gh.merge = refused
    with pytest.raises(at.Unavailable):
        worker.merge(second)  # not merged on GitHub: the failure stands
    assert gh.items[second]["state"] == "open"


def test_older_integration_registrations_are_reclassified_as_primary(
    world: dict[str, Any],
) -> None:
    gh = world["github"]
    worker = agent(world, 0)
    track = worker.start("typo", scope=at.SINGLE)
    pull = open_draft(world, worker, 0, "ft/typo", "typo.txt")
    fields = {**worker.current().fields, "mode": at.INTEGRATION}  # registered by the old policy
    gh.edit_issue(track.number, body=at.render(fields))
    worker.merge(pull)  # no repeated owner authorization for a single-PR task
    assert "typo.txt" in main_files(world)
    assert worker.current().mode == at.PRIMARY


def test_agent_ready_marks_only_own_prs_and_never_mother_prs(world: dict[str, Any]) -> None:
    gh = world["github"]
    worker = agent(world, 0)
    worker.start("typo")
    pull = open_draft(world, worker, 0, "ft/typo", "typo.txt")
    gh.to_draft(pull)
    theirs_agent = agent(world, 1)
    theirs_agent.start("other")
    theirs = open_draft(world, theirs_agent, 1, "ft/other", "other.txt")
    with pytest.raises(at.Blocked, match="not task"):
        worker.ready(theirs)
    assert "ready for review" in worker.ready(pull) and not gh.items[pull]["draft"]
    agent(world, 2).start("api", scope=at.MULTI)
    rival = agent(world, 3)
    mother = int(rival.start("xg", scope=at.MULTI).fields["mother_pr"])
    with pytest.raises(at.Blocked, match="mother PR"):
        rival.ready(mother)


def test_simultaneous_mixed_scopes_elect_one_programme_and_free_every_single_task(
    world: dict[str, Any],
) -> None:
    barrier = threading.Barrier(6)
    scopes = [at.SINGLE, at.MULTI, at.UNKNOWN, at.MULTI, at.SINGLE, at.MULTI]

    def begin(n: int) -> at.Registration:
        barrier.wait()
        return agent(world, n).start(f"task {n}", scope=scopes[n])

    with ThreadPoolExecutor(6) as pool:
        tracks = list(pool.map(begin, range(6)))
    singles = [t for t in tracks if t.fields["scope"] != at.MULTI]
    programmes = [t for t in tracks if t.fields["scope"] == at.MULTI]
    assert all(t.mode == at.PRIMARY and t.base == "main" for t in singles)
    assert [t.mode for t in programmes].count(at.PRIMARY) == 1
    assert all(t.fields["mother_pr"] for t in programmes if t.mode == at.INTEGRATION)
    assert side_effects(world)[1] == 2  # mother PRs only for the two competing programmes


def _git_runs(
    monkeypatch: pytest.MonkeyPatch, outcomes: list[Any]
) -> list[tuple[list[str], float | None]]:
    calls: list[tuple[list[str], float | None]] = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((command, kwargs.get("timeout")))
        outcome = outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        code, stderr = outcome
        return subprocess.CompletedProcess(command, code, "sha\tHEAD\n", stderr)

    monkeypatch.setattr(at.subprocess, "run", run)
    monkeypatch.setattr(at.time, "sleep", lambda _: None)
    return calls


def test_hung_git_reads_are_bounded_and_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    hang = subprocess.TimeoutExpired(["git"], at.READ_TIMEOUT)
    failed = (128, "fatal: Failed to connect to github.com port 443 after 75008 ms")
    calls = _git_runs(monkeypatch, [hang, failed, (0, "")])
    assert at.git("ls-remote", "origin", "HEAD") == "sha\tHEAD"
    assert [timeout for _, timeout in calls] == [at.READ_TIMEOUT] * 3


def test_pushes_retry_only_when_they_never_connected(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _git_runs(monkeypatch, [(128, "fatal: Couldn't connect to server"), (0, "")])
    at.git("push", "--quiet", "origin", "head:refs/heads/x")
    assert len(calls) == 2 and calls[0][1] is None
    calls = _git_runs(monkeypatch, [(128, "error: RPC failed; HTTP 502 Bad Gateway")])
    with pytest.raises(at.Unavailable):
        at.git("push", "--quiet", "origin", "head:refs/heads/x")
    assert len(calls) == 1


def test_git_reads_give_up_as_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _git_runs(monkeypatch, [(128, "fatal: unable to access")] * at.ATTEMPTS)
    with pytest.raises(at.Unavailable):
        at.git("fetch", "--quiet", "origin", "main")
    assert len(calls) == at.ATTEMPTS


def test_post_merge_cleanup_retires_the_worktree_and_its_branches(
    world: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Cleaner, "drop_dedicated_stack", lambda *_: None)
    clone = world["clones"][1]
    tree = tmp_path / "merged-tree"
    git(clone, "worktree", "add", "-q", "-b", "fix/merged", str(tree))
    git(tree, "commit", "-q", "--allow-empty", "-m", "work")
    git(tree, "push", "-q", "origin", "fix/merged")
    worker = agent(world, 1)
    number = world["github"].create_pull("fix/merged", "main", "t", "b", False)
    head = git(tree, "rev-parse", "HEAD")
    world["github"].items[number].update(
        merged_at=datetime.now(UTC).isoformat(), merge_commit_sha=head, state="closed"
    )
    report = worker.clean("fix/merged", number)
    # The worktree, and so its branch, waits for the verified deployment (#1247).
    assert tree.is_dir() and any("verified deployment" in line for line in report)
    assert git(clone, "branch", "--list", "fix/merged")
    state = clone / ".local/release-agent"
    state.mkdir(parents=True)
    (state / "released-pulls.json").write_text(json.dumps([{"number": number, "merge_sha": head}]))
    (state / "state.json").write_text(json.dumps({"running": {"sha": head}}))
    report = worker.clean("fix/merged", number)
    assert not tree.exists() and any("COMPLETED" in line for line in report)
    assert not git(clone, "branch", "--list", "fix/merged")


def test_a_new_task_gets_its_database_and_a_failure_never_blocks_it(
    world: dict[str, Any], tmp_path: Path
) -> None:
    clone, tree = world["clones"][1], tmp_path / "task"
    git(clone, "worktree", "add", "-q", "--detach", str(tree))
    assert at.provision(tree) == ""  # a base without shared development servers
    (tree / "scripts").mkdir(exist_ok=True)
    (tree / "scripts/dev_services.py").touch()
    (tree / "Makefile").write_text("up:\n\t@echo starting; echo database mf_dev_task\n")
    assert at.provision(tree) == "\ndatabase mf_dev_task"
    (tree / "Makefile").write_text("up:\n\t@echo Docker is stopped >&2; exit 1\n")
    assert "Docker is stopped" in at.provision(tree) and "run make up" in at.provision(tree)
    (clone / "scripts").mkdir(exist_ok=True)
    (clone / "scripts/dev_services.py").touch()
    assert at.provision(clone) == ""  # never the primary checkout


# -- targeted-CI merge pathway (#1252) ---------------------------------------------

TARGETED_CI: dict[str, Any] = {
    "status": "success",
    "mode": "targeted",
    "full_ci": "NOT_RUN",
    "plan": ["python"],
    "jobs": [
        {"name": "release-safety", "status": "success"},
        {"name": "python", "status": "success"},
    ],
}


def targeted_setup(world: dict[str, Any], branch: str, name: str) -> tuple[at.Agent, int, str, str]:
    worker = agent(world, 0)
    worker.start(name)
    pull = open_draft(world, worker, 0, branch, f"{name}.txt")
    head = world["github"].pull(pull)["head"]["sha"]
    return worker, pull, git(world["origin"], "rev-parse", "main"), head


def test_targeted_merge_needs_its_own_passing_evidence_and_never_runs_ci(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    ci = world.setdefault("ci", {})
    worker, pull, main, head = targeted_setup(world, "ft/t1", "targeted")
    cleaned: list[tuple[str, int]] = []
    monkeypatch.setattr(worker, "clean", lambda ref, n: cleaned.append((ref, n)) or ["cleaned"])
    monkeypatch.setattr(worker, "reproduce", lambda *_: pytest.fail("a baseline was started"))
    # Full CI passing (the default here) does not qualify the targeted pathway.
    with pytest.raises(at.Blocked, match="make local-ci-targeted"):
        worker.merge(pull, targeted=True)
    blocked: list[tuple[dict[str, Any], str]] = [
        ({**TARGETED_CI, "status": "failure", "jobs": [
            {"name": "python", "status": "failure", "failures": ["tests/a.py::t"]}]},
         "Targeted CI failed"),
        ({**TARGETED_CI, "plan": ["python", "storage"]}, "did not verify every planned check"),
        ({**TARGETED_CI, "status": "running"}, "did not verify every planned check"),
        ({**TARGETED_CI, "status": "ineligible", "jobs": [],
          "targeted_blockers": ["python: every unit test is selected"]}, "needs full CI"),
        ({**TARGETED_CI, "full_ci": "PASS"}, "not a targeted run"),
    ]  # fmt: skip
    for record, reason in blocked:
        ci[("targeted", main, head)] = record
        with pytest.raises(at.Blocked, match=reason):
            worker.merge(pull, targeted=True)
    assert world["github"].items[pull]["state"] == "open" and cleaned == []
    world["github"].runs[head] = [("hosted", "failure")]
    ci[("targeted", main, head)] = TARGETED_CI
    with pytest.raises(at.Blocked, match="hosted=failure"):
        worker.merge(pull, targeted=True)  # the hosted-check gate still applies
    world["github"].runs[head] = []
    report = worker.merge(pull, targeted=True)
    assert report[0].endswith("(TARGETED_CI).") and "full CI was not run" in report[1]
    assert "targeted.txt" in main_files(world)
    # Only targeted evidence was read; no full-CI evidence was consulted or produced.
    assert {kind for kind, *_ in ci["reads"]} == {"targeted"}
    registration = worker.confirmed()
    assert registration.fields["merged"] == f"#{pull} {head[:12]} TARGETED_CI full_ci=NOT_RUN"
    # The same post-merge cleanup as the full-CI pathway ran once.
    assert cleaned == [("ft/t1", pull)]
    # Interrupted after the merge: a rerun records nothing twice and resumes cleanup.
    rerun = worker.merge(pull, targeted=True)
    assert rerun == [f"PR #{pull} is already merged.", "cleaned"]
    assert worker.confirmed().fields["merged"] == registration.fields["merged"]
    assert cleaned == [("ft/t1", pull), ("ft/t1", pull)]


def test_stale_targeted_evidence_blocks_and_full_ci_still_merges(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    ci = world.setdefault("ci", {})
    worker, pull, main, head = targeted_setup(world, "ft/t2", "stale")
    ci[("targeted", main, head)] = TARGETED_CI
    push_change(world["clones"][0], "ft/t2", "main", "later.txt")  # a new commit
    with pytest.raises(at.Blocked, match="no signed targeted CI evidence"):
        worker.merge(pull, targeted=True)  # evidence is bound to the exact head
    # The full-CI pathway is unchanged and records its own pathway.
    report = worker.merge(pull)
    assert report[0].endswith("(FULL_CI).") and report[1].startswith("Local CI passed")
    assert worker.confirmed().fields["merged"].endswith(" FULL_CI")
    assert {kind for kind, *_ in ci["reads"]} == {"targeted", "full"}


def test_a_merge_that_fails_records_nothing_and_a_record_failure_keeps_the_merge(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    ci = world.setdefault("ci", {})
    worker, pull, main, head = targeted_setup(world, "ft/t3", "fails")
    ci[("targeted", main, head)] = TARGETED_CI
    monkeypatch.setattr(worker, "clean", lambda *_: [])

    def refused(number: int, head: str, ready: bool) -> None:
        raise at.Blocked("GitHub refused the merge")

    real = world["github"].merge
    world["github"].merge = refused
    with pytest.raises(at.Blocked):
        worker.merge(pull, targeted=True)
    assert worker.confirmed().fields["merged"] == ""  # never marked merged
    world["github"].merge = real
    saving = worker.save

    def down(registration: Any) -> None:
        raise at.Unavailable("GitHub is unreachable")

    monkeypatch.setattr(worker, "save", down)
    report = worker.merge(pull, targeted=True)
    assert "fails.txt" in main_files(world)
    assert any("not recorded on the task yet" in line for line in report)
    monkeypatch.setattr(worker, "save", saving)
    assert any(line.startswith("Recorded on task") for line in worker.merge(pull, targeted=True))


def test_a_mother_pr_merges_only_through_full_ci(world: dict[str, Any]) -> None:
    gh = world["github"]
    worker = agent(world, 0)
    worker.start("programme")
    push_change(world["clones"][0], "integration/prog", "main", "prog.txt")
    number = gh.create_pull("integration/prog", "main", "mother", "", True)
    with pytest.raises(at.Blocked, match="mother PR; it merges only through full CI"):
        worker.merge(number, targeted=True)


def test_documentation_only_evidence_is_verified() -> None:
    """A documentation-only change plans no environment, so local CI records its setup job
    as not applicable; that verdict passes, while an interrupted job's not_run blocks."""
    jobs = [
        {"name": "release-safety", "status": "success"},
        {"name": "dependencies", "status": "not_applicable"},
        {"name": "baseline", "status": "success"},
    ]
    assert at.unverified_jobs({"status": "success", "plan": [], "jobs": jobs}) == []
    jobs[1]["status"] = "not_run"
    assert at.unverified_jobs({"status": "success", "plan": [], "jobs": jobs}) == ["dependencies"]
