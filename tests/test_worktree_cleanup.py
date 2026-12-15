"""Retirement of merged worktrees on real Git worktrees. The development servers and
GitHub are simulated; tests/integration/test_dev_services.py uses the real servers."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts import worktree_cleanup as wc
from scripts.dev_services import ID_FILE, DevServicesError, Record

ROOT = Path(__file__).resolve().parents[1]


def git(path: Path, *args: str) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    done = subprocess.run(
        ["git", "-C", str(path), *identity, *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


class FakeServices:
    """The parts of DevServices a retirement uses."""

    def __init__(self) -> None:
        self.owned: dict[str, Record] = {}
        self.down = False

    def give(self, tree: Path, branch: str) -> Record:
        git_dir = git(tree, "rev-parse", "--path-format=absolute", "--git-dir")
        number = f"{len(self.owned) + 1:012x}"
        record = Record(
            number, str(tree), git_dir, branch, f"mf_dev_t_{number}", 1, "p", "r", "ACTIVE",
            "2026-01-01T00:00:00Z",
        )  # fmt: skip
        self.owned[number] = record
        (Path(git_dir) / ID_FILE).write_text(number)
        return record

    def lock(self) -> contextlib.AbstractContextManager[None]:
        return contextlib.nullcontext()

    def start(self) -> None:
        if self.down:
            raise DevServicesError("mf-dev does not answer")

    def records(self) -> list[Record]:
        return list(self.owned.values())

    def load(self, worktree_id: str) -> Record | None:
        return self.owned.get(worktree_id)

    def owner(self, git_dir: Path) -> Record | None:
        path = git_dir / ID_FILE
        return self.owned.get(path.read_text()) if path.exists() else None

    def release(self, record: Record) -> None:
        del self.owned[record.id]

    def database(self, name: str) -> tuple[int, str] | None:
        return next(((1, "") for r in self.owned.values() if r.database == name), None)


class World:
    def __init__(self, root: Path) -> None:
        self.origin, self.primary = root / "origin.git", root / "primary"
        self.services = FakeServices()
        self.pulls: list[wc.Pull] = []
        self.history: dict[str, list[dict[str, Any]]] = {}  # unmerged pull requests by branch
        self.offline = False
        self.time = 0.0
        git(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(root, "clone", "-q", str(self.origin), str(self.primary))
        (self.primary / ".gitignore").write_text(".local/\n.env\nnode_modules/\n")
        (self.primary / "code.txt").write_text("one\n")
        (self.primary / ".env").write_text("SECRET=1\n")
        git(self.primary, "add", ".")
        git(self.primary, "commit", "-q", "-m", "base")
        git(self.primary, "push", "-q", "origin", "HEAD:main")

    def worktree(self, name: str, branch: str = "") -> Path:
        tree = self.primary / ".local/worktrees" / name
        if branch:
            git(self.primary, "worktree", "add", "-q", "-f", str(tree), branch)
            return tree
        git(self.primary, "worktree", "add", "-q", "-b", f"feat/{name}", str(tree), "main")
        (tree / f"{name}.txt").write_text(name)
        git(tree, "add", ".")
        git(tree, "commit", "-q", "-m", name)
        return tree

    def release(self, pull: wc.Pull, running: str = "") -> None:
        """The release agent's side: a verified release lists the merge and serves it."""
        state = self.primary / ".local/release-agent"
        state.mkdir(parents=True, exist_ok=True)
        released = state / "released-pulls.json"
        listed = json.loads(released.read_text()) if released.exists() else []
        listed.append({"number": pull.number, "merge_sha": pull.merge, "head_ref": pull.branch})
        released.write_text(json.dumps(listed))
        self.serve(running or pull.merge)

    def serve(self, sha: str) -> None:
        """The running release, for example after a rollback to an older one."""
        git(self.primary, "fetch", "-q", "origin", "main")
        state = self.primary / ".local/release-agent"
        state.mkdir(parents=True, exist_ok=True)
        (state / "state.json").write_text(json.dumps({"running": {"sha": sha}}))

    def merge(self, name: str, how: str = "--squash", deploy: bool = True) -> wc.Pull:
        """GitHub's side: merge, keep refs/pull/N/head, delete the branch."""
        branch, number = f"feat/{name}", len(self.pulls) + 1
        head = git(self.primary, "rev-parse", branch)
        git(self.primary, "push", "-q", "origin", f"{head}:refs/pull/{number}/head")
        merger = self.primary / f".local/merger-{number}"
        git(self.primary, "clone", "-q", str(self.origin), str(merger))
        git(merger, "commit", "-q", "--allow-empty", "-m", "main moved")
        git(merger, "fetch", "-q", "origin", f"refs/pull/{number}/head")
        if how == "rebase":
            git(merger, "cherry-pick", "FETCH_HEAD")
        else:
            git(merger, "merge", "-q", *([how] if how else ["--no-ff", "--no-edit"]), "FETCH_HEAD")
            if how:
                git(merger, "commit", "-q", "-m", "squashed")
        git(merger, "push", "-q", "origin", "HEAD:main")
        self.time = time.time() + 60
        merged = git(merger, "rev-parse", "HEAD")
        self.pulls.append(wc.Pull(number, branch, head, merged, wc.iso(self.time)))
        if deploy:
            self.release(self.pulls[-1])
        return self.pulls[-1]

    def idle(self, days: float) -> None:
        """Move the clock so everything made so far was last touched `days` ago."""
        self.time = time.time() + days * 86400

    def cleaner(self) -> wc.Cleaner:
        def pulls(_: str) -> tuple[list[wc.Pull], str]:
            if self.offline:
                raise wc.CleanupError("GitHub is unreachable")
            return self.pulls, ""

        def history(branch: str) -> list[dict[str, Any]]:
            if self.offline:
                raise wc.CleanupError("GitHub is unreachable")
            return self.history.get(branch, [])

        services: Any = self.services
        return wc.Cleaner(self.primary, services, pulls, lambda: self.time, history)

    def passes(self, **options: Any) -> list[str]:
        self.cleaner().reconcile(**options)
        return [c.state for c in self.cleaner().cleanups()]


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    monkeypatch.setattr(wc.Cleaner, "drop_dedicated_stack", lambda *_: None)
    yield World(tmp_path.resolve())


@pytest.mark.parametrize("how", ["", "--squash", "rebase"])
def test_every_merge_method_removes_worktree_and_database(world: World, how: str) -> None:
    tree, other = world.worktree("done"), world.worktree("active")
    world.services.give(tree, "feat/done")
    kept = world.services.give(other, "feat/active")
    sleeper = subprocess.Popen(["sleep", "60"], cwd=tree)
    assert world.passes() == []  # open or closed without a merge: nothing happens
    world.merge("done", how)
    assert world.passes() == [wc.COMPLETED]
    assert sleeper.wait(5) < 0
    assert not tree.exists() and str(tree) not in git(world.primary, "worktree", "list")
    assert world.services.records() == [kept] and other.is_dir()
    assert world.passes() == [wc.COMPLETED]  # the same merge again changes nothing


def test_unique_work_is_archived_and_readable(world: World) -> None:
    tree = world.worktree("work")
    (tree / "unpushed.txt").write_text("older than the merge")
    git(tree, "add", ".")
    pushed = git(tree, "rev-parse", "HEAD")
    git(tree, "commit", "-q", "-m", "unpushed")
    unpushed = git(tree, "rev-parse", "HEAD")
    git(world.primary, "update-ref", "refs/heads/feat/pushed", pushed)
    world.merge("pushed")
    world.pulls[0] = wc.Pull(**{**vars(world.pulls[0]), "branch": "feat/work"})
    (tree / "code.txt").write_bytes(b"caf\xe9\n")
    (tree / "new.txt").write_text("untracked")
    (tree / ".local").mkdir()
    (tree / ".local/notes.md").write_text("ignored but unique")
    (tree / ".env").write_text("SECRET=old\n")  # credentials are never archived
    (tree / "node_modules").mkdir()
    (tree / "node_modules/x.js").write_text("rebuilt by any install")
    assert world.passes() == [wc.COMPLETED] and not tree.exists()
    archive = Path(world.cleaner().cleanups()[0].archive)
    with tarfile.open(archive / "files.tar.gz") as files:
        assert files.getnames() == [".local/notes.md", "code.txt", "new.txt"]
    assert b"+caf\xe9" in (archive / "changes.patch").read_bytes()
    assert unpushed in git(world.primary, "bundle", "list-heads", str(archive / "commits.bundle"))
    assert json.loads((archive / "manifest.json").read_text())["head"] == unpushed
    world.time += wc.ARCHIVE_RETENTION + 1
    world.passes()
    assert not archive.exists()


def test_new_work_and_locked_worktrees_are_held_and_reported(world: World) -> None:
    tree, locked = world.worktree("again"), world.worktree("locked")
    record = world.services.give(tree, "feat/again")
    world.merge("again")
    world.merge("locked")
    git(world.primary, "worktree", "lock", str(locked))
    (tree / "next.txt").write_text("next")
    git(tree, "add", ".")
    late = f"{int(world.time) + 3600} +0000"
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@e.invalid", "commit", "-qm", "next"],
        cwd=tree, check=True, env={**os.environ, "GIT_COMMITTER_DATE": late},
    )  # fmt: skip
    assert world.passes() == [wc.HELD, wc.HELD]
    assert tree.is_dir() and locked.is_dir() and world.services.records() == [record]
    assert len(world.cleaner().problems()) == 2
    # Continued on another branch, it is that branch's worktree; unlocked, it goes.
    git(tree, "switch", "-q", "-c", "feat/next")
    git(world.primary, "worktree", "unlock", str(locked))
    assert world.passes() == [wc.COMPLETED]
    assert tree.is_dir() and not locked.exists() and world.cleaner().problems() == []


def test_all_worktrees_of_the_branch_go_and_a_later_one_stays(world: World) -> None:
    first = world.worktree("shared")
    second = world.worktree("second", branch="feat/shared")
    world.passes()  # the branch each worktree is on is known before it detaches
    git(second, "switch", "-q", "--detach")
    world.merge("shared")
    assert world.passes() == [wc.COMPLETED, wc.COMPLETED]
    assert not first.exists() and not second.exists()
    merged = world.pulls[0]
    world.pulls[0] = wc.Pull(**{**vars(merged), "merged_at": "2026-01-02T00:00:00Z"})
    later = world.worktree("later", branch="feat/shared")
    world.passes()
    assert later.is_dir()  # created after the merge


def test_failures_are_retried_reported_and_never_claimed_complete(world: World) -> None:
    tree = world.worktree("retry")
    world.services.give(tree, "feat/retry")
    world.passes()
    world.merge("retry")
    world.offline = True
    assert world.passes() == []
    world.time += wc.MERGE_CHECK_OVERDUE + 1
    assert "last read" in world.cleaner().problems()[0]
    world.offline, world.services.down = False, True  # both were down; the merge is found later
    for _ in range(wc.FAILING):
        assert world.passes() == [wc.RETIRING]
        assert world.passes() == [wc.RETIRING]  # not due again yet
        world.time += 3600
        (tree / "late.txt").write_text(f"added after attempt {world.time}")
    assert "does not answer after 3 attempts" in world.cleaner().problems()[0]
    assert tree.is_dir() and world.services.records()
    world.services.down = False
    assert world.passes() == [wc.COMPLETED]
    assert not tree.exists() and not world.services.records() and not world.cleaner().problems()
    with tarfile.open(Path(world.cleaner().cleanups()[0].archive) / "files.tar.gz") as files:
        assert files.getnames() == ["late.txt"]


def test_work_added_during_removal_stops_it(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = world.worktree("busy")
    world.merge("busy")

    def write(*_: Any) -> None:
        (tree / "new.txt").write_text("written after the archive")

    with monkeypatch.context() as patch:
        patch.setattr(wc.Cleaner, "drop_dedicated_stack", write)
        assert world.passes() == [wc.RETIRING]
    assert (tree / "new.txt").exists() and "changed" in world.cleaner().cleanups()[0].detail


@pytest.mark.parametrize("step", ["drop_database", "drop_dedicated_stack", "remove_worktree"])
def test_an_interrupted_cleanup_resumes(
    world: World, step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = world.worktree("cut")
    world.services.give(tree, "feat/cut")
    world.merge("cut")
    real = getattr(wc.Cleaner, step)

    def killed(self: wc.Cleaner, *args: Any) -> None:
        if step == "remove_worktree":  # Git was stopped after it deleted the link file
            (tree / ".git").unlink()
        else:
            real(self, *args)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(wc.Cleaner, step, killed)
        with pytest.raises(KeyboardInterrupt):
            world.passes()
    assert [c.state for c in world.cleaner().cleanups()] == [wc.RETIRING]
    assert world.passes() == [wc.COMPLETED]
    assert not tree.exists() and not world.services.records()
    assert str(tree) not in git(world.primary, "worktree", "list")


def test_half_removed_pairs_are_finished(world: World) -> None:
    removed, folder = world.worktree("removed"), world.worktree("folder")
    orphan = world.worktree("orphan")
    for tree in (removed, folder, orphan):
        world.services.give(tree, "")  # provisioned while detached: no branch recorded
    world.passes()
    git(world.primary, "worktree", "remove", "--force", str(removed))
    git(world.primary, "worktree", "remove", "--force", str(orphan))
    shutil.rmtree(folder)
    world.merge("removed")
    world.merge("folder")
    assert world.passes() == [wc.COMPLETED, wc.COMPLETED]
    assert str(folder) not in git(world.primary, "worktree", "list")
    assert [r.path for r in world.services.records()] == [str(orphan)]  # its merge is unknown
    world.time += wc.ORPHAN_GRACE + 1
    world.passes()
    assert not world.services.records()


def test_an_open_session_delays_removal_and_is_never_stopped(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = world.worktree("session")
    world.merge("session")
    monkeypatch.setattr(wc, "processes_in", lambda _: {1: ("/opt/bin/claude", "claude")})
    monkeypatch.setattr(os, "kill", lambda *_: pytest.fail("a session was signalled"))
    assert world.passes() == [wc.RETIRING] and tree.is_dir()
    assert "waiting up to 60 min for claude" in world.cleaner().summary()[1]
    world.time += wc.SESSION_GRACE
    assert world.passes() == [wc.COMPLETED] and not tree.exists()


def test_sessions_and_scripts_are_told_apart() -> None:
    assert wc.is_session("-zsh", "-zsh")
    assert wc.is_session("/Applications/Visual Studio Code.app/Contents/MacOS/Code", "Code x")
    assert not wc.is_session("/bin/zsh", "/bin/zsh -c make test")
    assert not wc.is_session("/bin/sh", "/bin/sh scripts/dev.sh")
    assert not wc.is_session("node", "node server.js")


def test_the_primary_checkout_and_a_new_repository_are_never_removed(world: World) -> None:
    git(world.primary, "switch", "-q", "-c", "feat/primary")
    git(world.primary, "push", "-q", "origin", "HEAD:refs/heads/feat/primary")
    world.merge("primary", "")
    assert world.passes() == [] and (world.primary / "code.txt").exists()
    cleaner = world.cleaner()
    cleanup = wc.Cleanup("k", str(world.primary), "", "b", 1, "", "", "", 0, removing=True)
    with pytest.raises(wc.CleanupError, match="repository of its own"):
        cleaner.remove_worktree(cleanup)


def test_only_one_pass_runs_at_a_time(world: World) -> None:
    tree = world.worktree("once")
    world.merge("once")
    with world.cleaner().lock(0) as acquired:
        assert acquired and world.passes() == [] and tree.is_dir()


def test_merged_pulls_read_back_to_the_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    def row(number: int, merged: bool = True, own: bool = True) -> dict[str, Any]:
        at = f"2026-12-{number:02d}T00:00:00Z"
        return {
            "number": number, "updated_at": at, "merged_at": at if merged else None,
            "merge_commit_sha": "m", "branch": "b", "head": "h", "own": own,
        }  # fmt: skip

    pages = [[row(9), row(8, merged=False), row(7, own=False)] + [row(6)] * 97, [row(5), row(1)]]
    asked: list[str] = []

    def run(*args: str) -> str:
        asked.append(args[2])
        return json.dumps(pages[len(asked) - 1])

    monkeypatch.setattr(wc, "run", run)
    pulls, cursor = wc.merged_pulls("2026-12-03T00:00:00Z")
    assert {p.number for p in pulls} >= {9, 6, 5} and not {p.number for p in pulls} & {8, 7}
    assert cursor == "2026-12-09T00:00:00Z" and len(asked) == 2


def test_regenerable_paths_match_the_storage_lifecycle() -> None:
    source = (ROOT / "go/api/internal/storage/adapter_git.go").read_text()
    block = source.split("var regenerableIgnored = []string{")[1].split("\n}")[0]
    assert tuple(re.findall(r'"([^"]+)"', block)) == wc.REGENERABLE


# -- deployment-aware retirement (#1247) -------------------------------------------


def test_a_merge_waits_for_its_verified_deployment(world: World) -> None:
    tree = world.worktree("shipping")
    world.services.give(tree, "feat/shipping")
    pull = world.merge("shipping", deploy=False)
    # Merged on GitHub, release still running or failed: nothing is retired.
    assert world.passes() == [] and tree.is_dir() and world.services.records()
    world.release(pull)
    assert world.passes() == [wc.COMPLETED]
    assert not tree.exists() and world.services.records() == []
    assert world.passes() == [wc.COMPLETED]  # an earlier release is not processed again


def test_a_rollback_keeps_the_worktree_and_withdraws_its_retirement(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = git(world.primary, "rev-parse", "HEAD")
    tree = world.worktree("reverted")
    pull = world.merge("reverted", deploy=False)
    world.release(pull, running=base)  # listed, but the running release is older
    assert world.passes() == [] and tree.is_dir()

    world.serve(pull.merge)
    sessions = subprocess.Popen(["zsh"], cwd=tree, stdin=subprocess.PIPE)
    try:
        assert world.passes() == [wc.RETIRING]  # waits for the open session
        world.serve(base)  # rolled back before the removal started
        assert world.passes() == [] and tree.is_dir()
    finally:
        sessions.kill()
        sessions.wait()


def unmerged(world: World, name: str) -> Path:
    tree = world.worktree(name)
    (tree / "code.txt").write_text("uncommitted\n")
    (tree / "notes.txt").write_text("untracked\n")
    return tree


def test_a_branch_without_a_pull_request_retires_after_14_idle_days(world: World) -> None:
    tree = unmerged(world, "idea")
    world.services.give(tree, "feat/idea")
    world.idle(13)
    assert world.passes() == [] and tree.is_dir()
    world.idle(15)
    assert world.passes() == [wc.COMPLETED]
    assert not tree.exists() and world.services.records() == []
    assert git(world.primary, "branch", "--list", "feat/idea")  # the branch is kept
    (cleanup,) = world.cleaner().cleanups()
    assert cleanup.reason == wc.ABANDONED and cleanup.activity
    manifest = json.loads((Path(cleanup.archive) / "manifest.json").read_text())
    assert manifest["reason"] == wc.ABANDONED and manifest["branch"] == "feat/idea"
    assert set(manifest["files"]) == {"notes.txt", "code.txt"}
    assert "uncommitted" in (Path(cleanup.archive) / "changes.patch").read_text()
    with tarfile.open(Path(cleanup.archive) / "files.tar.gz") as archive:
        assert sorted(archive.getnames()) == ["code.txt", "notes.txt"]
    git(world.primary, "bundle", "verify", "-q", str(Path(cleanup.archive) / "commits.bundle"))


def test_a_closed_pull_request_retires_7_days_after_closing_or_activity(world: World) -> None:
    tree = unmerged(world, "dropped")
    world.idle(20)
    closed = wc.iso(world.time - 5 * 86400)
    world.history["feat/dropped"] = [{"number": 9, "state": "CLOSED", "closedAt": closed}]
    assert world.passes() == [] and tree.is_dir()  # closed 5 days ago
    world.idle(23)
    assert world.passes() == [wc.COMPLETED] and not tree.exists()
    (cleanup,) = world.cleaner().cleanups()
    assert cleanup.reason == wc.CLOSED and cleanup.pull == 9


def test_open_pull_requests_processes_and_locks_keep_idle_worktrees(world: World) -> None:
    reviewed, running, locked = (unmerged(world, n) for n in ("reviewed", "running", "locked"))
    world.history["feat/reviewed"] = [{"number": 3, "state": "OPEN", "closedAt": None}]
    git(world.primary, "worktree", "lock", str(locked))
    sleeper = subprocess.Popen(["sleep", "60"], cwd=running)
    try:
        world.idle(30)
        assert world.passes() == []
        assert reviewed.is_dir() and running.is_dir() and locked.is_dir()
    finally:
        sleeper.kill()
        sleeper.wait()


def test_unknown_ownership_is_kept_and_flagged_for_review(world: World) -> None:
    idle = unmerged(world, "unknown")
    head = git(world.primary, "rev-parse", "HEAD")
    detached = world.primary / ".local/worktrees/detached"
    git(world.primary, "worktree", "add", "-q", "--detach", str(detached), head)
    world.offline = True  # pull requests unreadable
    world.idle(30)
    assert world.passes() == [] and idle.is_dir() and detached.is_dir()
    problems = world.cleaner().problems()
    assert any("WORKTREE REVIEW" in p and "unknown" in p for p in problems)
    assert any("WORKTREE REVIEW" in p and "branch is unknown" in p for p in problems)


def test_a_failed_archive_deletes_nothing_and_is_retried(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = unmerged(world, "fragile")
    world.idle(15)

    def broken(*_: Any) -> None:
        raise wc.CleanupError("the recovery archive does not match the worktree")

    monkeypatch.setattr(wc, "archive_files", broken)
    assert world.passes() == [wc.RETIRING] and (tree / "notes.txt").is_file()
    monkeypatch.undo()
    world.time += 3600
    assert world.passes() == [wc.COMPLETED] and not tree.exists()


def test_a_pass_stops_at_its_budget_and_the_next_one_resumes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    trees = [unmerged(world, f"old{i}") for i in range(3)]
    monkeypatch.setattr(wc, "PASS_BUDGET", 0.0)
    world.idle(15)
    world.passes()
    assert sum(t.exists() for t in trees) == 2  # one retirement, then it yields
    world.passes()
    world.passes()
    assert not any(t.exists() for t in trees)
