"""Retire a worktree once its branch's pull request is merged.

GitHub's merged pull requests are the only proof of a merge: they name the branch and
its final commit, so merge, squash and rebase merges, deleted remote branches and
merges made while this machine was off are all recognised, and a pull request closed
without merging never is. Retiring a worktree:

1. stops the processes working in it;
2. archives uncommitted, untracked and unique ignored files, and commits the pull
   request does not hold, in `.local/recovery/worktrees/` of the primary checkout;
3. drops its development database, role and Redis namespace (scripts/dev_services.py)
   and any dedicated Compose stack it owns;
4. removes the worktree with Git, keeping its branch;
5. verifies that the database and the worktree are gone.

Each retirement has a record in `.local/worktree-cleanup/` from before its first step
until both are verified absent. Every step can be repeated, so an interrupted or failed
one resumes at the next pass. The release agent supervisor runs `reconcile` after each
cycle and `make agent-merge` runs it for the pull request it merged. `make
services-status`, `make agent-status` and the session start show what is outstanding.

A worktree is left alone when it was created after the merge, or has moved to another
branch. One with commits made after the merge is new work: it is held and reported.
Programs people work in are never signalled; an open session delays the retirement by
at most SESSION_GRACE.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path
from typing import IO, Any

from scripts.dev_services import DevServices, DevServicesError, Record, write_private
from scripts.worktree_services import (
    DEFAULT_CONFIG,
    OPERATING_PROJECT,
    append_event,
    expected_project,
    workspace_from,
)

REPOSITORY = "sir-radar/match-forge"
RETIRING, HELD, COMPLETED = "RETIRING", "HELD", "COMPLETED"
SESSION_GRACE = 3600  # an open agent, editor or shell session may finish its work
ORPHAN_GRACE = 24 * 3600  # a database whose worktree vanished without a known merge
ARCHIVE_RETENTION = 30 * 86400
COMPLETED_RETENTION = 90 * 86400
PER_PASS = 2  # the release agent waits for a pass
MERGE_CHECK_OVERDUE = 6 * 3600  # GitHub unreadable this long is reported
FAILING = 3  # attempts after which a failure is reported to every session
# Programs people work in: never signalled, only waited for during the grace period.
SESSIONS = {"claude", "codex", "cursor", "code", "vim", "nvim", "emacs", "tmux", "screen", "login"}
SHELLS = {"sh", "bash", "zsh", "fish"}
# Ignored output any build recreates; the same list as regenerableIgnored in
# go/api/internal/storage/adapter_git.go (tests/test_worktree_cleanup.py compares them).
REGENERABLE = (
    "node_modules/", "web/node_modules/", ".venv/", "target/", ".next/", "web/.next/",
    ".pytest_cache/", ".mypy_cache/", ".ruff_cache/", "__pycache__/", ".tools/", ".hypothesis/",
    ".local/bin/", ".local/dist/", ".local/go-cache/", ".local/go-mod-cache/", ".local/uv-cache/",
    ".local/golangci-lint-cache/", ".local/tool-build-cache/", ".local/tool-mod-cache/",
    ".local/venv/", ".fallow/", "web/test-results/", "web/playwright-report/",
    "web/tsconfig.tsbuildinfo", "web/next-env.d.ts", ".coverage",
)  # fmt: skip


class CleanupError(RuntimeError):
    """A step did not finish; the retirement stays recorded and is retried."""


def run(*args: str, cwd: Path | None = None, timeout: int = 120, check: bool = True) -> str:
    try:
        done = subprocess.run(
            args,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            errors="surrogateescape",
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise CleanupError(f"{args[0]}: {error}") from error
    if check and done.returncode:
        raise CleanupError(f"{' '.join(args[:4])}: {done.stderr.strip()[-400:]}")
    return done.stdout


def moment(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def iso(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


@dataclass(frozen=True)
class Pull:
    number: int
    branch: str
    head: str
    merge: str
    merged_at: str


@dataclass(frozen=True)
class Worktree:
    path: Path
    git_dir: Path
    branch: str
    head: str
    locked: bool
    born: float  # when its Git directory was created; a successor at the path differs


@dataclass
class Cleanup:
    """One durable retirement. `pull` is 0 for a database whose worktree vanished."""

    key: str
    path: str
    git_dir: str
    branch: str
    pull: int
    merge: str
    dev_id: str
    database: str
    detected_at: float
    born: float = 0.0
    state: str = RETIRING
    removing: bool = False  # Git may have deleted part of the worktree already
    attempts: int = 0
    next_attempt: float = 0.0
    detail: str = ""
    archive: str = ""
    steps: list[str] = field(default_factory=list)
    completed_at: float = 0.0


def merged_pulls(since: str) -> tuple[list[Pull], str]:
    """Pull requests merged since the cursor (an update time), newest first, and the
    next cursor. Closed, unmerged pull requests and forks' branches are left out."""
    query = (
        "[.[] | {number, updated_at, merged_at, merge_commit_sha, branch: .head.ref, "
        "head: .head.sha, own: (.head.repo.full_name == .base.repo.full_name)}]"
    )
    pulls: list[Pull] = []
    newest = since
    page = 1
    while True:
        path = (
            f"repos/{REPOSITORY}/pulls?state=closed&sort=updated&direction=desc"
            f"&per_page=100&page={page}"
        )
        rows = json.loads(run("gh", "api", path, "--jq", query))
        for row in rows:
            newest = max(newest, row["updated_at"])
            if row["merged_at"] and row["own"]:
                pulls.append(
                    Pull(
                        row["number"], row["branch"], row["head"],
                        row["merge_commit_sha"], row["merged_at"],
                    )
                )  # fmt: skip
        if len(rows) < 100 or rows[-1]["updated_at"] < since:
            return pulls, newest
        page += 1


def processes_in(path: Path) -> dict[int, tuple[str, str]]:
    """(program, arguments) of the processes working in the worktree or started from it."""
    programs = {}
    for line in run("ps", "-axo", "pid=,comm=").splitlines():
        pid, _, program = line.strip().partition(" ")
        programs[int(pid)] = program.strip()
    processes = {}
    for line in run("ps", "-axo", "pid=,args=").splitlines():
        pid, _, args = line.strip().partition(" ")
        processes[int(pid)] = (programs.get(int(pid), ""), args.strip())
    root = str(path)
    found = {pid for pid, (_, args) in processes.items() if args.startswith(root + "/")}
    current = 0
    # lsof exits 1 when it could not read some process; what it printed still counts.
    for line in run("lsof", "-a", "-d", "cwd", "-Fpn", check=False).splitlines():
        if line.startswith("p"):
            current = int(line[1:])
        elif line == "n" + root or line.startswith(f"n{root}/"):
            found.add(current)
    own = ancestors()
    return {pid: processes[pid] for pid in found if pid in processes and pid not in own}


def ancestors() -> set[int]:
    """This process and its parents: a cleanup never stops the command that runs it."""
    parents = {}
    for line in run("ps", "-axo", "pid=,ppid=").splitlines():
        child, parent = line.split()
        parents[int(child)] = int(parent)
    chain: set[int] = set()
    pid = os.getpid()
    while pid > 1 and pid not in chain:
        chain.add(pid)
        pid = parents.get(pid, 0)
    return chain


def is_session(program: str, args: str) -> bool:
    """A program a person or agent works in, or a shell that is not running a command."""
    if program.startswith(("/Applications/", "/System/Applications/")):
        return True
    name = Path(program).name.lstrip("-").lower()
    if name in SHELLS:
        words = args.split()[1:]
        return all(word.startswith("-") for word in words) and "-c" not in words
    return name in SESSIONS


def by_branch(pulls: Iterable[Pull]) -> dict[str, list[Pull]]:
    """Merged pull requests of each branch, newest merge first."""
    branches: dict[str, list[Pull]] = {}
    for pull in sorted(pulls, key=lambda p: p.merged_at, reverse=True):
        branches.setdefault(pull.branch, []).append(pull)
    return branches


def born(git_dir: Path) -> float:
    created = git_dir.stat()
    return float(getattr(created, "st_birthtime", created.st_ctime))


def seen_key(tree: Worktree) -> str:
    return f"{tree.git_dir}@{tree.born}"


class Cleaner:
    def __init__(
        self,
        workspace: Path,
        services: DevServices | None = None,
        pulls: Callable[[str], tuple[list[Pull], str]] = merged_pulls,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.workspace = workspace.resolve()
        self.services = services or DevServices(self.workspace / ".local/dev-services")
        self.fetch_pulls, self.now = pulls, now
        self.state = self.workspace / ".local/worktree-cleanup"
        self.warnings: list[str] = []

    # -- durable state -------------------------------------------------------

    def read(self, name: str) -> dict[str, Any]:
        try:
            value = json.loads((self.state / name).read_text("utf-8"))
        except FileNotFoundError:
            return {}
        return dict(value)

    def write(self, name: str, value: Any) -> None:
        write_private(self.state / name, json.dumps(value, indent=1, sort_keys=True) + "\n")

    def save(self, cleanup: Cleanup) -> None:
        self.write(f"retirements/{cleanup.key}.json", asdict(cleanup))

    def cleanups(self) -> list[Cleanup]:
        names = {f.name for f in fields(Cleanup)}
        paths = sorted((self.state / "retirements").glob("*.json"))
        values = [json.loads(path.read_text("utf-8")) for path in paths]
        return [Cleanup(**{k: v for k, v in value.items() if k in names}) for value in values]

    @contextlib.contextmanager
    def lock(self, wait: float) -> Iterator[bool]:
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.state / "lock").open("a") as handle:
            deadline = time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        yield False
                        return
                    time.sleep(1)
                else:
                    yield True
                    return

    # -- what is merged ------------------------------------------------------

    def git(self, *args: str, cwd: Path | None = None, timeout: int = 120) -> str:
        return run("git", "-C", str(cwd or self.workspace), *args, timeout=timeout)

    def worktrees(self) -> list[Worktree]:
        """Every linked worktree Git lists; never the primary checkout."""
        common = Path(self.git("rev-parse", "--path-format=absolute", "--git-common-dir").strip())
        by_path = {}
        for entry in (common / "worktrees").glob("*/gitdir"):
            by_path[str(Path(entry.read_text().strip()).parent)] = entry.parent
        found = []
        for block in self.git("worktree", "list", "--porcelain").split("\n\n")[1:]:
            lines = dict(line.partition(" ")[::2] for line in block.splitlines())
            path = lines.get("worktree", "")
            if path in by_path:
                branch = lines.get("branch", "").removeprefix("refs/heads/")
                head, locked = lines.get("HEAD", ""), "locked" in lines
                git_dir = by_path[path]
                found.append(Worktree(Path(path), git_dir, branch, head, locked, born(git_dir)))
        return found

    def known_pulls(self) -> dict[str, list[Pull]]:
        """Merged pull requests by branch. New ones are stored before anything uses them,
        so a failed pass never loses a merge."""
        stored = self.read("pulls.json")
        try:
            fresh, cursor = self.fetch_pulls(stored.get("cursor", ""))
        except CleanupError as error:
            # Known merges still advance; GitHub is asked again at the next pass.
            self.warnings.append(f"merged pull requests could not be read: {error}")
            return self.stored_pulls()
        values = stored.get("pulls", {}) | {str(pull.number): asdict(pull) for pull in fresh}
        self.write("pulls.json", {"cursor": cursor, "pulls": values, "checked_at": self.now()})
        return self.stored_pulls()

    def ancestor(self, commit: str, of: str) -> bool:
        done = subprocess.run(
            ["git", "-C", str(self.workspace), "merge-base", "--is-ancestor", commit, of],
            capture_output=True, text=True, timeout=60, check=False,
        )  # fmt: skip
        if done.returncode > 1:
            raise CleanupError(f"cannot compare {commit[:12]} with {of[:12]}: {done.stderr}")
        return done.returncode == 0

    def fetch_head(self, pull: Pull) -> None:
        """The pull request's final commit, which GitHub keeps after its branch is gone."""
        present = subprocess.run(
            ["git", "-C", str(self.workspace), "cat-file", "-e", pull.head + "^{commit}"],
            capture_output=True, timeout=60, check=False,
        )  # fmt: skip
        if present.returncode:
            self.git("fetch", "--quiet", "origin", f"refs/pull/{pull.number}/head")

    def extra_commits(self, head: str, pull: Pull) -> list[str]:
        """Commits of the worktree that neither the pull request nor main holds."""
        self.fetch_head(pull)
        if self.ancestor(head, pull.head):
            return []
        return self.git("rev-list", head, f"^{pull.head}", "^refs/remotes/origin/main").split()

    def merged_as(self, tree: Worktree, pulls: dict[str, list[Pull]]) -> Pull | None:
        """The merged pull request this worktree's branch belongs to. A detached worktree
        keeps the branch it was last seen on, while it still sits on that branch's work."""
        record = self.services.owner(tree.git_dir)
        seen = self.read("branches.json").get(seen_key(tree), "")
        branch = tree.branch or seen or (record.branch if record else "")
        for pull in pulls.get(branch, []):
            if tree.born > moment(pull.merged_at):
                return None  # created after the merge, so it is not that branch's worktree
            if tree.branch:
                return pull
            self.fetch_head(pull)
            return pull if self.ancestor(tree.head, pull.head) else None
        return None

    def new_work(self, tree: Worktree, pull: Pull) -> str:
        extra = self.extra_commits(tree.head, pull)
        if not extra:
            return ""
        newest = int(self.git("show", "-s", "--format=%ct", extra[0]).strip())
        if newest <= moment(pull.merged_at):
            return ""
        return (
            f"{len(extra)} commit(s) newer than the merge of #{pull.number}; move them to a "
            "new branch and worktree, or reset this one to the merged commit"
        )

    # -- planning ------------------------------------------------------------

    def plan(self) -> list[Cleanup]:
        """Record a retirement for every merged worktree and abandoned database."""
        pulls = self.known_pulls()
        trees = self.worktrees()
        seen = self.read("branches.json")
        live = {seen_key(t): t.branch or seen.get(seen_key(t), "") for t in trees}
        # A database outlives the worktree it was made for; so does its branch's name.
        owned = tuple(f"{record.git_dir}@" for record in self.services.records())
        live |= {k: v for k, v in seen.items() if k not in live and k.startswith(owned)}
        if live != seen:
            self.write("branches.json", live)
        known = {c.key: c for c in self.cleanups()}
        for tree in trees:
            try:
                pull = self.merged_as(tree, pulls)
            except CleanupError as error:
                self.warnings.append(f"{tree.path}: {error}")
                continue
            if pull:
                record = self.services.owner(tree.git_dir)
                key = f"{seen_key(tree)}\0{pull.number}"
                self.enqueue(known, key, pull, tree.path, tree.git_dir, record, tree.born)
        self.plan_orphans(known, {str(t.git_dir) for t in trees}, pulls, live)
        return sorted(known.values(), key=lambda c: c.detected_at)

    def plan_orphans(
        self, known: dict[str, Cleanup], registered: set[str], pulls: dict[str, list[Pull]],
        seen: dict[str, str],
    ) -> None:  # fmt: skip
        """Databases whose worktree is gone, for example removed by hand."""
        missing = self.read("missing.json")
        still: dict[str, float] = {}
        for record in self.services.records():
            owner = self.services.owner(Path(record.git_dir))
            if record.git_dir in registered and owner is not None and owner.id == record.id:
                continue
            if any(c.dev_id == record.id and c.state != COMPLETED for c in known.values()):
                continue
            still[record.id] = since = missing.get(record.id, self.now())
            branches = {v for k, v in seen.items() if k.startswith(record.git_dir + "@")}
            merged = [
                pull
                for branch in branches | {record.branch}
                for pull in pulls.get(branch, [])
                if moment(pull.merged_at) >= moment(record.created_at)
            ]
            if merged or self.now() - since >= ORPHAN_GRACE:
                pull = merged[0] if merged else Pull(0, record.branch, "", "", "")
                path = Path(record.path)
                self.enqueue(known, record.id, pull, path, Path(record.git_dir), record, 0.0)
        if still != missing:
            self.write("missing.json", still)

    def enqueue(
        self, known: dict[str, Cleanup], identity: str, pull: Pull, path: Path, git_dir: Path,
        record: Record | None, created: float,
    ) -> None:  # fmt: skip
        key = hashlib.sha256(identity.encode()).hexdigest()[:16]
        if key in known and known[key].state != COMPLETED:
            return
        known[key] = Cleanup(
            key, str(path), str(git_dir), pull.branch, pull.number, pull.merge,
            record.id if record else "", record.database if record else "", self.now(), created,
        )  # fmt: skip
        self.save(known[key])
        self.event(known[key], RETIRING)

    def event(self, cleanup: Cleanup, event: str) -> None:
        append_event(self.state, {"at": iso(self.now()), "event": event, **asdict(cleanup)})

    # -- retiring ------------------------------------------------------------

    def reconcile(self, only: int = 0, wait: float = 0) -> list[Cleanup]:
        """One pass: record new merges, then advance every due retirement."""
        with self.lock(wait) as acquired:
            if not acquired:
                return []
            due = [
                c for c in self.plan()
                if c.state != COMPLETED and c.next_attempt <= self.now()
                and (not only or c.pull == only)
            ]  # fmt: skip
            worked = 0
            for cleanup in due:
                if worked >= PER_PASS:
                    break
                worked += self.attempt(cleanup)
            self.prune()
            return due

    def attempt(self, cleanup: Cleanup) -> bool:
        """Advance one retirement; False when it only waits or is withdrawn."""
        try:
            waiting = self.advance(cleanup)
        except (CleanupError, DevServicesError, OSError, subprocess.SubprocessError) as error:
            cleanup.attempts += 1
            cleanup.detail = str(error)[-600:]
            cleanup.next_attempt = self.now() + min(60 * 2**cleanup.attempts, 1800)
            self.save(cleanup)
            self.event(cleanup, "FAILED")
            return True
        if waiting is None:
            return False  # withdrawn
        if waiting:
            state, cleanup.detail = cleanup.state, waiting
            cleanup.state = HELD if waiting.startswith("held: ") else RETIRING
            self.save(cleanup)
            if state != cleanup.state:
                self.event(cleanup, cleanup.state)
            return False
        cleanup.state, cleanup.detail, cleanup.completed_at = COMPLETED, "", self.now()
        self.save(cleanup)
        self.event(cleanup, COMPLETED)
        return True

    def advance(self, cleanup: Cleanup) -> str | None:
        """Run every remaining step. Returns "" when verified complete, what it waits
        for, or None when the retirement no longer applies."""
        archived: dict[str, str] = {}
        tree = next((t for t in self.worktrees() if str(t.path) == cleanup.path), None)
        taken = tree is not None and tree.born != cleanup.born  # by a newer worktree
        if tree is not None and not taken:
            refused = self.refuse(cleanup, tree)
            if refused is not None:
                return refused or None
            waiting = self.stop_processes(cleanup, tree.path)
            if waiting:
                return waiting
            record = self.services.owner(tree.git_dir)
            if record is not None:  # perhaps provisioned after the merge was recorded
                cleanup.dev_id, cleanup.database = record.id, record.database
            # Repeated at every attempt, so work added while one failed is archived too.
            archived = {} if cleanup.removing else self.preserve(cleanup, tree)
        self.drop_database(cleanup)
        ours = (tree is not None or cleanup.removing) and not taken
        if ours:
            self.drop_dedicated_stack(Path(cleanup.path))
            if tree is not None and not cleanup.removing:
                self.unchanged(tree, archived)
                cleanup.removing = True
                self.save(cleanup)
            self.remove_worktree(cleanup)
        self.verify(cleanup, ours)
        return ""

    def refuse(self, cleanup: Cleanup, tree: Worktree) -> str | None:
        """None to go on; "" when withdrawn; otherwise why it is held."""
        protected = (self.workspace, Path.home())
        if any(p == tree.path or tree.path in p.parents for p in protected):
            raise CleanupError(f"{tree.path} holds the primary checkout or home directory")
        if cleanup.removing:
            return None
        pull = self.merged_as(tree, self.stored_pulls())
        if pull is None or pull.number != cleanup.pull:
            (self.state / f"retirements/{cleanup.key}.json").unlink(missing_ok=True)
            self.event(cleanup, "WITHDRAWN")
            return ""
        if tree.locked:
            return "held: locked with git worktree lock; unlock it to let it go"
        inside = [t.path for t in self.worktrees() if tree.path in t.path.parents]
        if inside:
            return f"held: another worktree is inside it: {inside[0]}"
        newer = self.new_work(tree, pull)
        return f"held: {newer}" if newer else None

    def stored_pulls(self) -> dict[str, list[Pull]]:
        return by_branch(Pull(**v) for v in self.read("pulls.json").get("pulls", {}).values())

    def stop_processes(self, cleanup: Cleanup, path: Path) -> str:
        found = processes_in(path)
        sessions = [program for program, args in found.values() if is_session(program, args)]
        left = cleanup.detected_at + SESSION_GRACE - self.now()
        # Nothing is stopped while a session may still be using what it started.
        if sessions and left > 0 and not cleanup.removing:
            return f"waiting up to {left / 60:.0f} min for {Path(sessions[0]).name} to leave it"
        targets = [pid for pid, process in found.items() if not is_session(*process)]
        for number in (signal.SIGTERM, signal.SIGKILL):
            for pid in targets:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, number)
            deadline = time.monotonic() + 10
            while targets and time.monotonic() < deadline:
                time.sleep(0.2)
                current = processes_in(path)
                targets = [pid for pid in targets if pid in current]
        if targets:
            raise CleanupError(f"processes still run in {path}: {targets}")
        if found:
            cleanup.steps.append(f"stopped {len(found) - len(sessions)} process(es)")
        return ""

    # -- preserving ----------------------------------------------------------

    def unique_files(self, tree: Worktree) -> list[str]:
        """Changed, untracked and non-regenerable ignored files, relative to the worktree."""
        names = self.git(
            "ls-files", "-z", "--modified", "--others", "--exclude-standard", cwd=tree.path
        ).split("\0")
        staged = self.git("diff", "-z", "--name-only", "--cached", cwd=tree.path).split("\0")
        ignored = self.git(
            "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory",
            cwd=tree.path,
        ).split("\0")  # fmt: skip
        result = {name for name in (*names, *staged) if name}
        for name in filter(None, ignored):
            result.update(self.unique_ignored(tree.path, name))
        return sorted(name for name in result if os.path.lexists(tree.path / name))

    def unique_ignored(self, root: Path, name: str) -> Iterator[str]:
        path = root / name
        plain = name.rstrip("/")
        for known in REGENERABLE:
            if plain == known.rstrip("/") or name.startswith(known) or f"/{known}" in f"/{name}/":
                return
        if path.is_dir() and not path.is_symlink():
            for child in sorted(path.iterdir()):
                suffix = "/" if child.is_dir() and not child.is_symlink() else ""
                yield from self.unique_ignored(root, f"{plain}/{child.name}{suffix}")
        elif plain != ".env" or not same_content(path, self.workspace / ".env"):
            yield plain

    def unchanged(self, tree: Worktree, archived: dict[str, str]) -> None:
        """Refuse to delete a worktree that differs from what was archived."""
        now = next((t for t in self.worktrees() if t.path == tree.path), None)
        names = self.unique_files(tree) if tree.path.is_dir() else []
        if now is None or now.head != tree.head or file_hashes(tree, names) != archived:
            raise CleanupError("the worktree changed after it was archived")

    def preserve(self, cleanup: Cleanup, tree: Worktree) -> dict[str, str]:
        """Archive what only this worktree holds and read it back; returns file hashes."""
        present = tree.path.is_dir()  # false when only its folder was deleted by hand
        names = self.unique_files(tree) if present else []
        patch = self.git("diff", "--binary", "HEAD", cwd=tree.path) if present else ""
        pull = next(p for p in self.stored_pulls()[cleanup.branch] if p.number == cleanup.pull)
        extra = self.extra_commits(tree.head, pull)
        hashes = file_hashes(tree, names)
        if names or patch or extra:
            target = self.workspace / ".local/recovery/worktrees"
            target /= f"{tree.path.name}-pr{cleanup.pull}-{cleanup.key}"
            # An unfinished copy from an earlier attempt is rebuilt from the intact source.
            shutil.rmtree(target, ignore_errors=True)
            target.mkdir(mode=0o700, parents=True)
            archive_files(tree, hashes, target)
            manifest = {
                "worktree": str(tree.path), "branch": cleanup.branch, "head": tree.head,
                "pull_request": cleanup.pull, "files": hashes,
            }  # fmt: skip
            if patch:
                (target / "changes.patch").write_text(patch, errors="surrogateescape")
            if extra:
                bundle = str(target / "commits.bundle")
                # A bundle needs a ref; this one exists only while it is written.
                ref = f"refs/matchforge/retiring/{cleanup.key}"
                self.git("update-ref", ref, tree.head)
                try:
                    self.git("bundle", "create", "--quiet", bundle, ref, f"^{pull.head}")
                    self.git("bundle", "verify", "--quiet", bundle)
                finally:
                    self.git("update-ref", "-d", ref)
            write_private(target / "manifest.json", json.dumps(manifest, indent=1) + "\n")
            cleanup.archive = str(target)
            cleanup.steps.append(
                f"archived {len(names)} file(s) and {len(extra)} commit(s) to {target}"
            )
            self.save(cleanup)
        return hashes

    # -- removing ------------------------------------------------------------

    def drop_database(self, cleanup: Cleanup) -> None:
        if not cleanup.dev_id:
            return
        record = self.services.load(cleanup.dev_id)
        with self.services.lock():
            self.services.start()
            if record is not None:
                self.services.release(record)
                cleanup.steps.append(f"dropped database {record.database}")
                self.save(cleanup)

    def drop_dedicated_stack(self, path: Path) -> None:
        """The Compose stack an older worktree started for itself, with its volumes."""
        project = expected_project(str(path))
        if not project.startswith("mf-wt-") or project == OPERATING_PROJECT:
            raise CleanupError(f"{project} is not a worktree's Compose project")
        label = f"label=com.docker.compose.project={project}"
        for listing, removal in (
            (("ps", "-aq"), ("rm", "--force", "--volumes")),
            (("volume", "ls", "-q"), ("volume", "rm")),
            (("network", "ls", "-q"), ("network", "rm")),
        ):
            found = run("docker", *listing, "--filter", label).split()
            if found:
                run("docker", *removal, *found, timeout=300)

    def remove_worktree(self, cleanup: Cleanup) -> None:
        path = Path(cleanup.path)
        if (path / ".git").is_dir():
            raise CleanupError(f"{path} is now a repository of its own; it was not touched")
        if (path / ".git").is_file():
            make_module_cache_writable(path)
            self.git("worktree", "remove", "--force", str(path), timeout=1800)
        elif path.is_dir() and not path.is_symlink():
            # An interrupted removal: Git deleted the link file before the rest.
            make_module_cache_writable(path)
            shutil.rmtree(path)
        if any(t.path == path for t in self.worktrees()):
            self.git("worktree", "remove", "--force", str(path))
        cleanup.steps.append("removed the worktree")

    def verify(self, cleanup: Cleanup, worktree: bool) -> None:
        if cleanup.database and self.services.database(cleanup.database) is not None:
            raise CleanupError(f"database {cleanup.database} still exists")
        if worktree and os.path.lexists(cleanup.path):
            raise CleanupError(f"{cleanup.path} still exists")
        if worktree and any(str(t.path) == cleanup.path for t in self.worktrees()):
            raise CleanupError(f"{cleanup.path} is still a registered worktree")

    def prune(self) -> None:
        """Recovery archives are kept 30 days, completed records 90."""
        for cleanup in self.cleanups():
            age = self.now() - cleanup.completed_at
            if cleanup.state != COMPLETED:
                continue
            if cleanup.archive and age > ARCHIVE_RETENTION:
                shutil.rmtree(cleanup.archive, ignore_errors=True)
            if age > COMPLETED_RETENTION:
                (self.state / f"retirements/{cleanup.key}.json").unlink(missing_ok=True)

    # -- reporting -----------------------------------------------------------

    def problems(self) -> list[str]:
        """Outstanding retirements that need attention, for every status command."""
        checked = self.read("pulls.json").get("checked_at", self.now())
        overdue = self.now() - checked > MERGE_CHECK_OVERDUE
        note = f"WORKTREE CLEANUP: merged pull requests were last read at {iso(checked)}"
        return [note] * overdue + [
            f"WORKTREE CLEANUP {c.state}: {c.path} (PR #{c.pull}, {c.database or 'no database'}): "
            f"{c.detail}" + (f" after {c.attempts} attempts" if c.attempts else "")
            for c in self.cleanups()
            if c.state == HELD or (c.state == RETIRING and c.attempts >= FAILING)
        ]

    def summary(self) -> list[str]:
        found = self.cleanups()
        counts = {s: sum(c.state == s for c in found) for s in (RETIRING, HELD, COMPLETED)}
        line = ", ".join(f"{count} {state.lower()}" for state, count in counts.items())
        waiting = [
            f"    {c.path} (PR #{c.pull}): {c.detail or 'queued'}"
            for c in found if c.state == RETIRING and c.attempts < FAILING
        ]  # fmt: skip
        return [f"  merged worktrees: {line}", *waiting, *(f"  {p}" for p in self.problems())]

    def audit(self) -> list[str]:
        """What a pass would retire, hold or leave; changes nothing."""
        pulls, _ = self.fetch_pulls("")
        branches = by_branch(pulls)
        lines = []
        for tree in self.worktrees():
            merged = self.merged_as(tree, branches)
            if merged is None:
                lines.append(f"KEEP {tree.path} [{tree.branch or 'detached'}]")
                continue
            held = "locked" if tree.locked else self.new_work(tree, merged)
            names = self.unique_files(tree)
            size = sum((tree.path / name).lstat().st_size for name in names)
            extra = len(self.extra_commits(tree.head, merged))
            lines.append(
                f"{'HOLD' if held else 'RETIRE'} {tree.path} [{merged.branch}] PR #{merged.number} "
                f"archive {len(names)} file(s), {size / 1e6:.1f} MB, {extra} commit(s)"
                + (f"; {held}" if held else "")
            )
        return lines


def same_content(path: Path, other: Path) -> bool:
    try:
        return path.read_bytes() == other.read_bytes()
    except OSError:
        return False


def sha256(handle: IO[bytes]) -> str:
    digest = hashlib.sha256()
    while block := handle.read(1 << 20):
        digest.update(block)
    return digest.hexdigest()


def file_hashes(tree: Worktree, names: list[str]) -> dict[str, str]:
    """SHA-256 of each file's bytes, or the target of a symbolic link."""
    hashes = {}
    for name in names:
        path = tree.path / name
        if path.is_symlink():
            hashes[name] = "link:" + os.readlink(path)
        elif path.is_file():
            with path.open("rb") as handle:
                hashes[name] = sha256(handle)
    return hashes


def archive_files(tree: Worktree, hashes: dict[str, str], target: Path) -> None:
    """Write files.tar.gz and prove every member reads back as the file that was hashed."""
    if not hashes:
        return
    with tarfile.open(target / "files.tar.gz", "w:gz") as archive:
        for name in hashes:
            archive.add(tree.path / name, arcname=name, recursive=False)
    stored = {}
    with tarfile.open(target / "files.tar.gz") as archive:
        for member in archive:
            content = archive.extractfile(member) if member.isreg() else None
            if content is not None:
                stored[member.name] = sha256(content)
            elif member.issym():
                stored[member.name] = "link:" + member.linkname
    if stored != hashes:
        raise CleanupError("the recovery archive does not match the worktree")


def make_module_cache_writable(worktree: Path) -> None:
    """Go makes its module cache read-only, which would stop Git half-way."""
    cache = worktree / ".local/go-mod-cache"
    if cache.is_dir() and not cache.is_symlink():
        for directory, _, _ in os.walk(cache):
            os.chmod(directory, 0o700)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Retire worktrees whose branch is merged.")
    parser.add_argument("action", choices=("reconcile", "audit", "status"))
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--min-interval", type=float, default=0, help="seconds between passes")
    args = parser.parse_args(argv)
    cleaner = Cleaner(args.workspace or workspace_from(args.config))
    try:
        if args.action == "audit":
            print("\n".join(cleaner.audit()))
            return 0
        if args.action == "status":
            print("\n".join(cleaner.summary()))
            return 1 if cleaner.problems() else 0
        stamp = cleaner.state / "last-pass"
        if stamp.exists() and time.time() - stamp.stat().st_mtime < args.min_interval:
            return 0
        for cleanup in cleaner.reconcile():
            print(f"{cleanup.state} {cleanup.path} (PR #{cleanup.pull}) {cleanup.detail}".rstrip())
        stamp.touch()
        for warning in cleaner.warnings:
            print(f"worktree cleanup: {warning}", file=sys.stderr)
    except (CleanupError, DevServicesError, OSError, ValueError) as error:
        print(f"worktree cleanup: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
