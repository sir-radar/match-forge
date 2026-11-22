"""Exercise primary-checkout sync with real, disposable Git repositories."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import pr_main_sync
from scripts.pr_controller import Candidate, Controller
from scripts.pr_main_sync import MainSync, git
from scripts.pr_policy import GitTree
from scripts.pr_service_state import exclusive, read_state


def commit(repo: Path, name: str) -> str:
    (repo / name).write_text(f"{name}\n")
    git(repo, "add", name)
    git(
        repo,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        name,
    )
    return git(repo, "rev-parse", "HEAD").stdout.strip()


@pytest.fixture
def repos(tmp_path: Path) -> tuple[MainSync, Path, str]:
    root = tmp_path.resolve()
    remote, mirror, primary, state, release = [
        root / name for name in ("remote", "mirror", "primary", "delivery", "release")
    ]
    git(root, "init", "-b", "main", str(remote))
    base = commit(remote, "initial")
    git(root, "clone", "--bare", str(remote), str(mirror))
    git(root, "clone", str(remote), str(primary))
    git(primary, "remote", "set-url", "origin", "https://github.com/sir-radar/match-forge.git")
    state.mkdir()
    release.mkdir()
    release_state = release / "state.json"
    release_state.write_text('{"running":"keep this release"}')
    return MainSync(primary, mirror, state, release_state), remote, base


def fetch(sync: MainSync, remote: Path) -> None:
    git(sync.mirror, "fetch", str(remote), "refs/heads/main")


def test_coalesces_external_commits_and_replays_after_restart(
    repos: tuple[MainSync, Path, str],
) -> None:
    sync, remote, base = repos
    task = sync.primary.parent / "task"
    git(sync.primary, "worktree", "add", "--detach", str(task))
    intermediate = commit(remote, "first")
    latest = commit(remote, "second")
    fetch(sync, remote)
    assert sync.observe(latest) == "FAST_FORWARDED"
    assert git(sync.primary, "rev-parse", "HEAD").stdout.strip() == latest
    assert git(task, "rev-parse", "HEAD").stdout.strip() == base
    assert (task / "first").exists() is False
    status = read_state(sync.status_path)
    assert status["synced_sha"] == latest != intermediate
    assert status["last_success_at"]
    assert not (sync.primary / ".git/FETCH_HEAD").exists()
    release_state = sync.lock.parent / "state.json"
    assert release_state.read_text() == '{"running":"keep this release"}'
    assert (
        MainSync(sync.primary, sync.mirror, sync.status_path.parent, release_state).observe(latest)
        is None
    )
    assert read_state(sync.status_path) == status


def test_already_equal_and_retry_after_offline(repos: tuple[MainSync, Path, str]) -> None:
    sync, remote, base = repos
    assert sync.observe(base) == "UP_TO_DATE"
    latest = commit(remote, "next")
    assert sync.observe(latest, fetched=False) == "RETRY"
    assert read_state(sync.status_path)["local_sha"] == base
    assert read_state(sync.status_path)["remote_sha"] == latest
    fetch(sync, remote)
    assert sync.observe(latest) == "FAST_FORWARDED"


@pytest.mark.parametrize(
    "guard",
    [
        "unstaged",
        "staged",
        "untracked",
        "ignored",
        "hidden",
        "diverged",
        "detached",
        "duplicate",
    ],
)
def test_unsafe_checkouts_keep_local_work(repos: tuple[MainSync, Path, str], guard: str) -> None:
    sync, remote, base = repos
    primary = sync.primary
    latest = commit(remote, "next")
    fetch(sync, remote)
    content: Path | None = None
    if guard in {"unstaged", "staged", "hidden"}:
        content = primary / "initial"
        if guard == "hidden":
            git(primary, "update-index", "--assume-unchanged", "initial")
        content.write_text("my local work")
        if guard == "staged":
            git(primary, "add", "initial")
    elif guard in {"untracked", "ignored"}:
        content = primary / "next"
        content.write_text("my local work")
        if guard == "ignored":
            (primary / ".git/info/exclude").write_text("next\n")
    elif guard == "diverged":
        base = commit(primary, "local")
    elif guard == "detached":
        git(primary, "switch", "--detach")
    elif guard == "duplicate":
        git(primary, "worktree", "add", "--force", str(primary.parent / "other"), "main")
    assert sync.observe(latest) == "BLOCKED"
    assert git(primary, "rev-parse", "HEAD").stdout.strip() == base
    assert read_state(sync.status_path)["reason"]
    if content:
        assert content.read_text() == "my local work"


def test_symlinked_primary_is_blocked(repos: tuple[MainSync, Path, str]) -> None:
    sync, _, base = repos
    alias = sync.primary.parent / "alias"
    alias.symlink_to(sync.primary, target_is_directory=True)
    sync.primary = alias
    assert sync.observe(base) == "BLOCKED"
    assert "physical absolute path" in read_state(sync.status_path)["reason"]


def test_operator_pause_is_limited_to_sync(repos: tuple[MainSync, Path, str]) -> None:
    sync, _, base = repos
    sync.pause.touch()
    assert sync.observe(base) == "BLOCKED"
    sync.pause.unlink()
    assert sync.observe(base) == "UP_TO_DATE"


def test_release_lock_and_git_contention_retry_without_interrupting_deployment(
    repos: tuple[MainSync, Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sync, remote, base = repos
    next_sha = commit(remote, "next")
    fetch(sync, remote)
    with exclusive(sync.lock) as release_runs:
        assert release_runs
        assert sync.observe(next_sha) == "RETRY"
        status = read_state(sync.status_path)
        assert "Release agent holds agent.lock" in status["reason"]
        assert status["local_sha"] == base and status.get("synced_sha") is None

    def race(root: Path, *args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        result = git(root, *args, **kwargs)
        if "fetch" in args:
            (root / ".git/index.lock").touch()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(pr_main_sync, "git", race)
        assert sync.observe(next_sha) == "BLOCKED"
        assert "Git activity" in read_state(sync.status_path)["reason"]
    assert git(sync.primary, "rev-parse", "HEAD").stdout.strip() == base
    (sync.primary / ".git/index.lock").unlink()
    assert sync.observe(next_sha) == "FAST_FORWARDED"


def test_equal_heads_are_up_to_date_while_the_release_agent_holds_its_lock(
    repos: tuple[MainSync, Path, str],
) -> None:
    """Issue #437: a held agent.lock never turns an already-current main into BLOCKED."""
    sync, _, base = repos
    before = (sync.primary / ".git/index").read_bytes()
    with exclusive(sync.lock) as release_runs:
        assert release_runs
        assert sync.observe(base) == "UP_TO_DATE"
        status = read_state(sync.status_path)
        assert (status["local_sha"], status["synced_sha"]) == (base, base)
        assert status["reason"] is None and status["last_success_at"]
        # Already recorded and still equal: no new attempt while the lock is held.
        assert sync.observe(base) is None
    assert (sync.primary / ".git/index").read_bytes() == before
    assert git(sync.primary, "rev-parse", "HEAD").stdout.strip() == base


@pytest.mark.parametrize("guard", ["dirty", "git-activity", "detached"])
def test_equal_heads_still_need_a_safe_checkout_under_the_release_lock(
    repos: tuple[MainSync, Path, str], guard: str
) -> None:
    sync, _, base = repos
    if guard == "dirty":
        (sync.primary / "initial").write_text("my local work")
    elif guard == "git-activity":
        (sync.primary / ".git/index.lock").touch()
    else:
        git(sync.primary, "switch", "--detach")
    with exclusive(sync.lock) as release_runs:
        assert release_runs
        assert sync.observe(base) == "BLOCKED"
    assert "agent.lock" not in read_state(sync.status_path)["reason"]
    if guard == "dirty":
        assert (sync.primary / "initial").read_text() == "my local work"


def test_concurrent_main_update_during_the_equality_check_is_not_up_to_date(
    repos: tuple[MainSync, Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sync, _, base = repos
    calls = {"main": 0}
    original = pr_main_sync.check_main

    def moving(root: Path) -> str:
        calls["main"] += 1
        if calls["main"] == 3:  # the re-read after idle/clean checks
            commit(root, "concurrent")
        return original(root)

    monkeypatch.setattr(pr_main_sync, "check_main", moving)
    with exclusive(sync.lock) as release_runs:
        assert release_runs
        assert sync.observe(base) == "RETRY"
    assert read_state(sync.status_path).get("synced_sha") is None


class GitHub:
    def __init__(self, remote: Path) -> None:
        self.remote = remote
        self.fetches = 0
        self.offline = False

    def get(self, path: str) -> dict[str, Any]:
        assert path == "/git/ref/heads/main"
        return {"object": {"sha": git(self.remote, "rev-parse", "HEAD").stdout.strip()}}

    def pages(self, path: str, **query: str) -> list[dict[str, Any]]:
        return []

    def git_fetch(self, mirror: Path, ref: str, *, timeout: int = 120) -> None:
        self.fetches += 1
        if self.offline:
            raise subprocess.TimeoutExpired("git fetch", timeout)
        git(mirror, "fetch", str(self.remote), ref)

    def write(self, method: str, path: str, body: dict[str, str]) -> dict[str, Any]:
        assert (method, path, body["merge_method"]) == ("PUT", "/pulls/12/merge", "merge")
        return {"merged": True, "sha": commit(self.remote, "merge-12")}


def test_controller_observes_external_head_and_attempts_its_own_merge_immediately(
    repos: tuple[MainSync, Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sync, remote, base = repos
    github = GitHub(remote)
    controller = Controller(
        github,
        github,
        None,
        None,
        GitTree(sync.mirror),
        None,
        lambda: False,
        observe_main=lambda sha, fetched: sync.observe(sha, fetched=fetched),
    )  # type: ignore[arg-type]
    latest = commit(remote, "external")
    github.offline = True
    with pytest.raises(subprocess.TimeoutExpired):
        controller.cycle()
    assert read_state(sync.status_path)["outcome"] == "RETRY"
    github.offline = False
    controller.cycle()
    assert read_state(sync.status_path)["local_sha"] == latest
    assert github.fetches == 2  # Existing reconciliation fetch only.

    monkeypatch.setattr(controller, "refresh", lambda candidate: None)
    monkeypatch.setattr(controller, "pass_gate", lambda candidate: None)
    candidate = Candidate(
        number=12,
        head=base,
        base=latest,
        branch_base=latest,
        assessment_id=1,
        ci=(1, 1),
        risk="ROUTINE",
    )
    result = controller.merge(candidate)
    assert result.startswith("Merged PR #12")
    assert (
        read_state(sync.status_path)["local_sha"] == git(remote, "rev-parse", "HEAD").stdout.strip()
    )
    assert github.fetches == 3


def enable_worktree_config(sync: MainSync) -> dict[Path, bytes]:
    """Reproduce Issue #420: the extension is shared, configs live in linked worktrees."""
    primary = sync.primary
    git(primary, "config", "--local", "extensions.worktreeConfig", "true")
    configs = {}
    for name in ("football-simutation1", "determined-hugle-9bbe2f"):
        linked = primary.parent / name
        git(primary, "worktree", "add", "--detach", str(linked))
        git(linked, "config", "--worktree", "user.name", f"{name} operator")
        configs[primary / f".git/worktrees/{name}/config.worktree"] = b""
    for path in configs:
        configs[path] = path.read_bytes()
    assert not (primary / ".git/config.worktree").exists()
    return configs


def test_shared_worktree_config_extension_with_linked_configs_syncs(
    repos: tuple[MainSync, Path, str],
) -> None:
    sync, remote, _ = repos
    configs = enable_worktree_config(sync)
    latest = commit(remote, "next")
    fetch(sync, remote)
    assert pr_main_sync.validate_primary(sync.primary) == sync.primary / ".git"
    assert sync.observe(latest) == "FAST_FORWARDED"
    (sync.primary / ".git/config.worktree").write_text("# no primary settings\n")
    later = commit(remote, "later")
    fetch(sync, remote)
    assert sync.observe(later) == "FAST_FORWARDED"
    for path, raw in configs.items():
        assert path.read_bytes() == raw
        linked = sync.primary.parent / path.parent.name
        name = git(linked, "config", "user.name").stdout.strip()
        assert name == f"{path.parent.name} operator"


@pytest.mark.parametrize(
    ("setup", "named"),
    [
        (["include.path", "/tmp/evil"], "include.path"),
        (["includeIf.gitdir:/.path", "/tmp/evil"], "includeif.gitdir:/.path"),
        (["filter.lfs.clean", "evil %f"], "filter.lfs.clean"),
        (["url.https://evil.invalid/.insteadOf", "https://github.com/"], "insteadof"),
    ],
)
def test_shared_includes_filters_and_rewrites_stay_blocked(
    repos: tuple[MainSync, Path, str], setup: list[str], named: str
) -> None:
    sync, remote, base = repos
    enable_worktree_config(sync)
    git(sync.primary, "config", "--local", *setup)
    latest = commit(remote, "next")
    fetch(sync, remote)
    assert sync.observe(latest) == "BLOCKED"
    reason = read_state(sync.status_path)["reason"]
    assert named in reason and str(sync.primary / ".git/config") in reason
    assert git(sync.primary, "rev-parse", "HEAD").stdout.strip() == base


@pytest.mark.parametrize(
    ("content", "named"),
    [
        ("[core]\n\tworktree = /tmp/elsewhere\n", "core.worktree"),
        ("[core]\n\thooksPath = /tmp/hooks\n", "core.hookspath"),
        ('[filter "x"]\n\tclean = evil\n', "filter.x.clean"),
        ("[include]\n\tpath = /tmp/evil\n", "include.path"),
        ('[url "https://evil.invalid/"]\n\tinsteadOf = https://github.com/\n', "insteadof"),
        ("[broken\n", "unreadable"),
        (None, "empty regular file"),
    ],
)
def test_active_primary_worktree_config_stays_blocked(
    repos: tuple[MainSync, Path, str], content: str | None, named: str
) -> None:
    sync, remote, base = repos
    configs = enable_worktree_config(sync)
    latest = commit(remote, "next")
    fetch(sync, remote)
    primary_config = sync.primary / ".git/config.worktree"
    if content is None:
        primary_config.mkdir()
    else:
        primary_config.write_text(content)
    assert sync.observe(latest) == "BLOCKED"
    reason = read_state(sync.status_path)["reason"]
    assert named in reason and str(primary_config) in reason
    assert (sync.primary / ".git/refs/heads/main").read_text().strip() == base
    assert all(path.read_bytes() == raw for path, raw in configs.items())


def test_symlinked_primary_worktree_config_is_blocked(repos: tuple[MainSync, Path, str]) -> None:
    sync, _, base = repos
    enable_worktree_config(sync)
    target = sync.primary.parent / "outside.config"
    target.write_text("")
    (sync.primary / ".git/config.worktree").symlink_to(target)
    assert sync.observe(base) == "BLOCKED"
    assert "symlinked Git metadata" in read_state(sync.status_path)["reason"]


def run_installer(
    sync: MainSync, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> str:
    """Drive the real installer CLI up to its first post-validation prerequisite."""
    from scripts import install_pr_delivery

    argv = ["install_pr_delivery", "--state", str(sync.status_path.parent)]
    argv += ["--release-state", str(sync.lock.parent / "state.json")]
    argv += ["--python", "/usr/bin/python3", "--primary", str(sync.primary)]
    argv += ["--ci-window", str(sync.primary.parent / "ci-window")]
    monkeypatch.setattr("sys.argv", argv)
    with pytest.raises(SystemExit) as exit_info:
        install_pr_delivery.main()
    assert exit_info.value.code == 1
    return capsys.readouterr().err


def test_installer_accepts_shared_worktree_config_extension(
    repos: tuple[MainSync, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sync, _, _ = repos
    configs = enable_worktree_config(sync)
    error = run_installer(sync, monkeypatch, capsys)
    # Validation passed; the disposable state lacks the App key, so nothing installs.
    assert error == "Install failed: Finish the repository-scoped App installation first\n"
    assert all(path.read_bytes() == raw for path, raw in configs.items())


def test_installer_rejects_active_primary_worktree_config(
    repos: tuple[MainSync, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sync, _, _ = repos
    enable_worktree_config(sync)
    primary_config = sync.primary / ".git/config.worktree"
    git(sync.primary, "config", "--worktree", "url.https://evil.invalid/.insteadOf", "x")
    error = run_installer(sync, monkeypatch, capsys)
    assert error.startswith("Install failed: Move primary per-worktree setting url.")
    assert str(primary_config) in error
