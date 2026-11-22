"""Fast-forward the configured primary checkout from the delivery mirror."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.pr_service_state import exclusive, read_state, write_state

SHA = re.compile(r"[0-9a-f]{40}")
REF = "refs/heads/main"
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_NO_REPLACE_OBJECTS": "1",
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_TERMINAL_PROMPT": "0",
}


class UnsafeCheckout(RuntimeError):
    """The operator must resolve a condition before a fast-forward is safe."""


def git(
    root: Path, *args: str, check: bool = True, input_text: str | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "merge.autostash=false",
            "-c",
            "submodule.recurse=false",
            *args,
        ],
        env={
            **{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
            **GIT_ENV,
        },
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
        timeout=15,
    )


def config_names(path: Path) -> list[str]:
    """List setting names in one config file, outside any repository and its includes."""
    with tempfile.TemporaryDirectory() as neutral:
        result = subprocess.run(
            [
                "git",
                "config",
                "--file",
                str(path),
                "--no-includes",
                "--null",
                "--name-only",
                "--list",
            ],
            cwd=neutral,
            env={
                **{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
                **GIT_ENV,
                "GIT_CEILING_DIRECTORIES": str(Path(neutral).parent),
            },
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=15,
        )
    if result.returncode:
        raise UnsafeCheckout(f"Repair the unreadable Git configuration {path}.")
    return [name for name in result.stdout.split("\0") if name]


def validate_primary(root: Path) -> Path:
    common = root / ".git"
    if not root.is_absolute() or root.resolve() != root or not common.is_dir():
        raise UnsafeCheckout("Use the physical absolute path to the primary Git checkout.")
    for relative in (
        "",
        "config",
        "config.worktree",
        "HEAD",
        "index",
        "objects",
        "worktrees",
        "refs",
        "refs/heads",
        REF,
    ):
        path = common / relative
        if path.resolve() != path:
            raise UnsafeCheckout("Resolve symlinked Git metadata in the primary checkout.")
    shared = common / "config"
    unsafe = [
        name for name in config_names(shared) if re.match(r"(?:include(?:if)?|filter|url)\.", name)
    ]
    if unsafe:
        raise UnsafeCheckout(
            f"Remove the Git include, filter or URL rewrite {', '.join(unsafe)} from {shared}."
        )
    # extensions.worktreeConfig in the shared config only lets each worktree read
    # its own config.worktree. Linked worktrees keep theirs; Git run against the
    # primary reads only the primary file below, which must stay empty.
    primary_config = common / "config.worktree"
    if os.path.lexists(primary_config):
        if not primary_config.is_file():
            raise UnsafeCheckout(f"Replace {primary_config} with an empty regular file.")
        if names := config_names(primary_config):
            raise UnsafeCheckout(
                f"Move primary per-worktree setting {', '.join(names)} out of {primary_config}."
            )
    origin = git(root, "config", "--local", "--no-includes", "--get-all", "remote.origin.url")
    if origin.stdout.strip() not in {
        "https://github.com/sir-radar/match-forge.git",
        "git@github.com:sir-radar/match-forge.git",
        "ssh://git@github.com/sir-radar/match-forge.git",
    }:
        raise UnsafeCheckout("Configure origin for the MatchForge GitHub repository.")
    actual = git(
        root, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir"
    ).stdout.splitlines()
    if actual != [str(root), str(common)]:
        raise UnsafeCheckout("Point the installer at the primary worktree of the Git common dir.")
    return common


def check_idle(common: Path) -> None:
    metadata = (
        "index.lock",
        "HEAD.lock",
        "packed-refs.lock",
        "config.lock",
        f"{REF}.lock",
        "MERGE_HEAD",
        "CHERRY_PICK_HEAD",
        "REVERT_HEAD",
        "rebase-merge",
        "rebase-apply",
        "sequencer",
        "BISECT_START",
    )
    if any(os.path.lexists(common / item) for item in metadata):
        raise UnsafeCheckout("Wait for Git activity or finish the interrupted Git operation.")


def check_main(root: Path) -> str:
    if git(root, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip() != REF:
        raise UnsafeCheckout("The primary checkout must already be on main.")
    worktrees = git(root, "worktree", "list", "--porcelain", "-z").stdout.split("\0\0")
    main = [entry.split("\0", 1)[0] for entry in worktrees if f"branch {REF}" in entry.split("\0")]
    if main != [f"worktree {root}"]:
        raise UnsafeCheckout("Resolve the duplicate main checkout in Git worktrees.")
    return git(root, "rev-parse", "HEAD").stdout.strip()


def check_clean(root: Path) -> None:
    tracked = git(root, "ls-files", "-v", "-z").stdout.split("\0")
    if any(entry and (entry[0].islower() or entry.startswith("S ")) for entry in tracked):
        raise UnsafeCheckout("Clear assume-unchanged or skip-worktree entries before syncing.")
    if git(
        root, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none"
    ).stdout:
        raise UnsafeCheckout("Preserve and resolve staged, unstaged or untracked primary changes.")


class MainSync:
    def __init__(self, primary: Path, mirror: Path, state: Path, release_state: Path) -> None:
        self.primary = primary
        self.mirror = mirror
        self.status_path = state / "main-sync.json"
        self.pause = state / "main-sync.pause"
        self.lock = release_state.parent / "agent.lock"

    def observe(self, remote: str, *, fetched: bool = True) -> str | None:
        state = read_state(self.status_path)
        if not SHA.fullmatch(remote):
            return None
        if (
            fetched
            and not self.pause.exists()
            and remote == state.get("synced_sha")
            and state.get("outcome") in {"UP_TO_DATE", "FAST_FORWARDED"}
            and self.local_ref() == remote
        ):
            return None
        state.update(
            remote_sha=remote,
            attempted_at=datetime.now(UTC).isoformat(),
            local_sha=None,
            reason=None,
        )
        self.attempt(remote, state, fetched)
        write_state(self.status_path, state)
        return str(state["outcome"])

    def local_ref(self) -> str | None:
        """Read the ref without refreshing the index or touching the worktree."""
        try:
            validate_primary(self.primary)
            return check_main(self.primary)
        except (UnsafeCheckout, OSError, subprocess.SubprocessError):
            return None

    def attempt(self, remote: str, state: dict[str, Any], fetched: bool) -> None:
        try:
            if not fetched:
                state.update(
                    local_sha=self.local_ref(),
                    outcome="RETRY",
                    reason="GitHub main fetch failed. The next reconciliation will retry.",
                )
                return
            state["local_sha"] = self.local_ref()
            if self.pause.exists():
                raise UnsafeCheckout("Sync paused. Resume after primary checkout maintenance.")
            # Equality needs no lock and no mutation: the same read-only checks
            # as the locked path prove the primary checkout is already current.
            if self.current(remote, state):
                outcome = "UP_TO_DATE"
            else:
                with exclusive(self.lock) as acquired:
                    if not acquired:
                        state.update(
                            outcome="RETRY",
                            reason="Release agent holds agent.lock. "
                            "Local main fast-forwards after its cycle.",
                        )
                        return
                    outcome = self.fast_forward(remote, state)
        except UnsafeCheckout as error:
            state.update(outcome="BLOCKED", reason=str(error))
        except (OSError, subprocess.SubprocessError):
            state.update(
                outcome="RETRY", reason="Local Git failed. Check checkout access and locks."
            )
        else:
            state.update(
                outcome=outcome, synced_sha=remote, last_success_at=datetime.now(UTC).isoformat()
            )

    def current(self, remote: str, state: dict[str, Any]) -> bool:
        """Whether a validated, idle and clean primary main already equals remote."""
        common = validate_primary(self.primary)
        state["local_sha"] = head = check_main(self.primary)
        if head != remote:
            return False
        check_idle(common)
        check_clean(self.primary)
        return check_main(self.primary) == remote

    def fast_forward(self, remote: str, state: dict[str, Any]) -> str:
        root = self.primary
        common = validate_primary(root)
        state["local_sha"] = head = check_main(root)
        check_idle(common)
        check_clean(root)
        if head == remote:
            return "UP_TO_DATE"
        # Import only the verified object, from the existing controller mirror.
        # No remote refs, FETCH_HEAD, tags or maintenance are needed here.
        git(self.mirror, "cat-file", "-e", f"{remote}^{{commit}}")
        git(
            root,
            "-c",
            "protocol.file.allow=always",
            "fetch",
            "--no-tags",
            "--no-write-fetch-head",
            "--no-auto-maintenance",
            "--no-recurse-submodules",
            str(self.mirror),
            remote,
        )
        ancestor = git(root, "merge-base", "--is-ancestor", head, remote, check=False)
        if ancestor.returncode == 1:
            raise UnsafeCheckout("Local main has commits outside GitHub main. Review its history.")
        ancestor.check_returncode()
        if check_main(root) != head:
            raise UnsafeCheckout("Main changed during sync. Wait for concurrent Git activity.")
        check_clean(root)
        check_idle(common)
        if self.pause.exists():
            raise UnsafeCheckout("Sync paused. Resume after primary checkout maintenance.")
        result = git(root, "merge", "--ff-only", "--no-overwrite-ignore", remote, check=False)
        if result.returncode:
            state["local_sha"] = check_main(root)
            raise UnsafeCheckout(
                "Git refused the fast-forward. Inspect status, locks and conflicting files."
            )
        state["local_sha"] = check_main(root)
        if state["local_sha"] != remote:
            raise UnsafeCheckout("Local main changed during the fast-forward. Inspect its history.")
        return "FAST_FORWARDED"
