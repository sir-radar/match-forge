from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import threading
from contextlib import nullcontext
from dataclasses import asdict
from datetime import datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.request import Request

import pytest

from scripts import pr_ci_settings as settings
from scripts import pr_ci_window, pr_local_ci
from scripts.pr_assessment import Blocked
from scripts.pr_ci_window import (
    ISSUE_393,
    LocalVerification,
    Nonblocking,
    Verification,
    Window,
)
from scripts.pr_ci_window import ISSUE_393_START as START
from scripts.pr_ci_window import ISSUE_393_UNTIL as END
from scripts.pr_controller import Candidate, Controller, required_rules
from scripts.pr_policy import GitTree
from scripts.release_agent import Agent, ci_policy, ci_source

ACTIVE = START + timedelta(days=1)
HOSTED = settings.HOSTED
FOLLOW_UP = {"context": "MatchForge Follow-Up Gate", "integration_id": 12}
INDEPENDENT = {"context": "MatchForge Owner Authorization", "integration_id": 13}


def git(directory: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(directory), *args], text=True).strip()


def commit(directory: Path) -> str:
    git(directory, "add", ".")
    git(directory, "commit", "--quiet", "-m", "fixture")
    return git(directory, "rev-parse", "HEAD")


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str, str]:
    monkeypatch.delenv("GITHUB_SHA", raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "--quiet", "--initial-branch", "main")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.test")
    (repo / "docs").mkdir()
    (repo / "docs/README.md").write_text("# Docs\n\n[Guide](guide.md)\n")
    (repo / "docs/guide.md").write_text("# Guide\n")
    base = commit(repo)
    git(repo, "switch", "--quiet", "-c", "canary")
    (repo / "docs/guide.md").write_text("# Guide\n\nDelivery verification.\n")
    operations = repo / "infrastructure/release/operations"
    operations.mkdir(parents=True)
    (operations / "ci-window-canary.json").write_text(
        '{"version":1,"classification":"NONE","operations":[]}\n'
    )
    return repo, base, commit(repo)


def window(directory: Path, **kwargs: Any) -> LocalVerification:
    directory.mkdir(mode=0o700)
    record = Window(START, END, "Actions quota exhausted", ISSUE_393).record()
    (directory / "active").write_text(json.dumps(record))
    (directory / "active").chmod(0o600)
    sources = {"clock": lambda: ACTIVE, "remote_clock": lambda: ACTIVE} | kwargs
    return LocalVerification(directory, **sources)


class Launches:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> Any:
        self.calls.append(argv)
        return subprocess.Popen(["true"])


def evidence(state: Path, base: str, tree: str, status: str = "success", **extra: Any) -> None:
    pr_local_ci.write_evidence(
        state,
        {
            "version": pr_local_ci.EVIDENCE_VERSION,
            "base": base,
            "tree": tree,
            "head": "h",
            "status": status,
            "plan": ["python"],
            "jobs": [{"name": "python", "status": status}],
            "runner": "r" * 64,
            "finished_at": ACTIVE.isoformat(),
            "log": "/log",
        }
        | extra,
    )


def test_signed_evidence_for_exact_merge_tree_gates_and_starts_runner(
    tmp_path: Path, repository: tuple[Path, str, str]
) -> None:
    repo, base, head = repository
    launches = Launches()
    verifier = window(tmp_path / "state", launch=launches)
    (verifier.directory / "evidence.key").write_text(os.urandom(32).hex())
    (verifier.directory / "evidence.key").chmod(0o600)
    tree = GitTree(repo / ".git")
    merged = git(repo, "rev-parse", "HEAD^{tree}")
    with pytest.raises(Blocked, match="CI_WAITING"):
        verifier.verify(tree, base, head)
    assert launches.calls[0][-2:] == [base, head]
    evidence(verifier.directory, base, merged, "failure")
    with pytest.raises(Blocked, match="CI_FAILED: local python failed"):
        verifier.verify(tree, base, head)
    evidence(verifier.directory, base, merged)
    result = verifier.verify(tree, base, head)
    assert (result.base, result.sha, result.tree, result.plan) == (base, head, merged, ("python",))
    path = verifier.directory / "evidence" / f"{base}-{merged}.json"
    record = json.loads(path.read_text())
    record["status"] = "success"
    record["tree"] = "0" * 40
    path.write_text(json.dumps(record))
    with pytest.raises(Blocked, match="LOCAL_CI_BLOCKED"):
        verifier.verify(tree, base, head)
    evidence(verifier.directory, base, merged, finished_at=(START - timedelta(1)).isoformat())
    with pytest.raises(Blocked, match="CI_WAITING"):
        verifier.verify(tree, base, head)
    evidence(verifier.directory, base, merged, "error", detail="docker down")
    with pytest.raises(Blocked, match="LOCAL_CI_ERROR: docker down"):
        verifier.verify(tree, base, head)
    verifier.clock = lambda: END
    with pytest.raises(Blocked, match="LOCAL_CI_UNAVAILABLE"):
        verifier.verify(tree, base, head)


def test_runner_plan_maps_selected_jobs_and_sandbox_denies_secrets(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "config.json").write_text(
        json.dumps(
            {"workspace": str(tmp_path), "path": "/usr/bin:/bin", "protected_ports": [55433]}
        )
    )
    runner = pr_local_ci.Runner(state, tmp_path, "a" * 40, "b" * 40)
    plan = {
        "plan": ["browser", "frontend", "go", "python", "storage-recovery"],
        "numerical": "false",
        "integration": "true",
        "go_checks": "false",
    }
    python, native, serial = runner.jobs(plan)
    assert [name for name, _ in python] == ["baseline", "python"]
    assert [name for name, _ in native] == ["go", "integration-recovery"]
    assert [name for name, _ in serial] == ["frontend", "browser"]
    assert "make lint-migrations" in dict(native)["go"]
    # Shards share the checkout's Compose stack; removing the checkout removes it.
    assert not any("down" in command for command in dict(native)["integration-recovery"])
    live = runner.jobs(plan | {"plan": [*plan["plan"], "live", "storage"]})
    assert [name for name, _ in live[1]] == ["go", "integration-core", "integration-recovery"]
    assert [name for name, _ in live[2]] == ["frontend", "browser", "integration-live"]
    # Focused verification passes ci_selection's affected integration tests to each shard.
    focused = runner.jobs(plan | {"integration_tests": "tests/integration/test_a.py"})
    assert dict(focused[1])["integration-recovery"][-1] == (
        "INTEGRATION_TESTS='tests/integration/test_a.py' "
        "INTEGRATION_SHARD=recovery make integration-check"
    )
    with pytest.raises(ValueError):
        runner.jobs(plan | {"integration_tests": "x;rm"})
    # The policy job's suites are not run a second time by the unit job.
    both = plan | {"plan": [*plan["plan"], "policy"], "python_tests": "all"}
    assert "--ignore=tests/test_pr_delivery.py" in dict(runner.jobs(both)[0])["python"][-1]
    listed = both | {"python_tests": "tests/test_pr_delivery.py tests/test_x.py"}
    assert dict(runner.jobs(listed)[0])["python"][-1].endswith("'not numerical' tests/test_x.py")
    assert "--ignore" not in dict(runner.jobs(plan | {"python_tests": "all"})[0])["python"][-1]
    profile = runner.profile(tmp_path / "work")
    assert '(deny network-outbound (remote ip "localhost:55433"))' in profile
    assert str(state.resolve()) in profile and "Keychains" in profile
    assert "(deny network-outbound)" in profile
    browser = runner.profile(tmp_path / "work", internet=True)
    assert "(deny network-outbound)" not in browser
    assert '(deny network-outbound (remote ip "localhost:55433"))' in browser
    assert "com.apple.SecurityServer" in browser


def test_concurrent_jobs_get_separate_temporary_directories(tmp_path: Path) -> None:
    # pytest keeps three pytest-<n> trees per TMPDIR: a shared one let a shard
    # delete the files of a job still running.
    state = tmp_path / "state"
    state.mkdir()
    (state / "config.json").write_text(
        json.dumps({"workspace": str(tmp_path), "path": "/usr/bin:/bin", "protected_ports": []})
    )
    runner = pr_local_ci.Runner(state, tmp_path, "a" * 40, "b" * 40)
    seen: list[Path] = []

    def shell(work: Path, command: str, **options: object) -> None:
        tmp = cast(Path, options["tmp"])
        assert tmp.is_dir() and runner.environment(tmp)["TMPDIR"] == str(tmp)
        seen.append(tmp)

    runner.shell = shell  # type: ignore[method-assign]
    (state / "runs").mkdir()
    for name in ("python", "integration-core"):
        runner.job(tmp_path, name, ["true"], state / "runs" / "key")
    assert len(set(seen)) == 2 and not any(path.exists() for path in seen)


def test_integration_shards_run_concurrently_except_the_server_wide_core_shard(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state"
    (state / "runs").mkdir(parents=True)
    (state / "config.json").write_text(
        json.dumps({"workspace": str(tmp_path), "path": "/usr/bin:/bin", "protected_ports": []})
    )
    runner = pr_local_ci.Runner(state, tmp_path, "a" * 40, "b" * 40)
    started: list[str] = []
    shells: list[str] = []
    together = threading.Barrier(2, timeout=10)  # breaks if the shards ran one by one

    def job(work: Path, name: str, commands: list[str], log: Path) -> None:
        started.append(name)
        if name in ("integration-identity", "integration-recovery"):
            together.wait()

    runner.job = job  # type: ignore[method-assign]
    runner.shell = lambda work, command, **options: shells.append(command)  # type: ignore[method-assign]
    lane = [
        (name, ["true"])
        for name in (
            "go",
            "rust",
            "integration-recovery",
            "integration-core",
            "integration-identity",
        )
    ]
    runner.run_lane(tmp_path, lane, state / "runs" / "key")
    # Core sizes every database on the server, so it runs before its siblings start.
    assert started[:3] == ["go", "rust", "integration-core"] and len(started) == 5
    assert shells == ["./scripts/compose.sh up -d --wait"]
    _, shards = pr_local_ci.split_shards(lane)
    assert [name for name, _ in shards] == [
        "integration-identity",
        "integration-core",
        "integration-recovery",
    ]


def reuse_runner(tmp_path: Path) -> pr_local_ci.Runner:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    (state / "config.json").write_text(
        json.dumps({"workspace": str(tmp_path), "path": "/usr/bin:/bin", "protected_ports": []})
    )
    (state / "evidence.key").write_text(os.urandom(32).hex())
    (state / "evidence.key").chmod(0o600)
    return pr_local_ci.Runner(state, tmp_path, "a" * 40, "b" * 40)


def earlier_run(local: pr_local_ci.Runner, tree: str, jobs: dict[str, str], **extra: Any) -> None:
    pr_local_ci.write_evidence(
        local.state,
        {
            "version": pr_local_ci.EVIDENCE_VERSION,
            "base": "c" * 40,
            "tree": tree,
            "head": "d" * 40,
            "commit": "e" * 40,
            "status": "success",
            "plan": sorted(jobs),
            "flags": ["integration"],
            "jobs": [{"name": name, "status": status} for name, status in jobs.items()],
            "runner": pr_local_ci.runner_digest(),
            "config": pr_local_ci.config_digest(local.state),
            "host": os.uname().nodename,
        }
        | extra,
    )


def test_reuses_only_unaffected_successful_jobs_with_their_producers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = reuse_runner(tmp_path)
    jobs = {
        "python": "success",
        "rust": "success",
        "go": "success",
        "integration-core": "success",
        "integration-identity": "failure",
        "baseline": "success",
    }
    earlier_run(runner, "1" * 40, jobs)
    earlier_run(runner, "2" * 40, {"rust": "success"}, runner="0" * 64)  # other runner
    earlier_run(runner, "3" * 40, {"go": "success"}, flags=[])  # missing go's integration flag
    earlier_run(runner, "4" * 40, {"rust": "success"}, host="elsewhere")
    monkeypatch.setattr(runner, "delta_plan", lambda *_: {"plan": ["python"]})
    plan = {
        "plan": ["go", "python", "rust", "storage", "storage-identity"],
        "numerical": "false",
        "integration": "true",
        "go_checks": "false",
    }
    runner.reuse(tmp_path, "f" * 40, plan)
    # Python changed; the identity shard failed before; baseline always runs. The Go
    # build stays because the identity shard runs and needs its binary.
    assert runner.reused == {
        "rust": f"{'c' * 40}-{'1' * 40}",
        "integration-core": f"{'c' * 40}-{'1' * 40}",
    }
    runner.job(tmp_path, "rust", ["false"], tmp_path / "run")
    assert runner.results[-1]["status"] == "reused"


def test_per_job_flag_reuse_does_not_invalidate_unrelated_subsystems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = reuse_runner(tmp_path)
    # Earlier run had no flags at all, yet rust and frontend have no flag-gated commands.
    earlier_run(
        runner,
        "1" * 40,
        {"rust": "success", "frontend": "success", "python": "success", "go": "success"},
        flags=[],
    )
    monkeypatch.setattr(runner, "delta_plan", lambda *_: {"plan": []})
    plan = {
        "plan": ["rust", "frontend", "python", "go", "storage"],
        "numerical": "true",
        "integration": "true",
        "go_checks": "true",
        "go_database": "true",
    }
    runner.reuse(tmp_path, "f" * 40, plan)
    key = f"{'c' * 40}-{'1' * 40}"
    assert runner.reused == {"rust": key, "frontend": key}
    assert "python" not in runner.reused and "go" not in runner.reused


def test_focused_shard_results_stand_only_for_the_tests_they_ran(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = reuse_runner(tmp_path)
    focus = "tests/integration/test_a.py tests/integration/test_b.py"
    earlier_run(
        runner, "1" * 40, {"go": "success", "integration-core": "success"}, integration_tests=focus
    )
    monkeypatch.setattr(runner, "delta_plan", lambda *_: {"plan": []})
    plan = {
        "plan": ["go", "storage"],
        "numerical": "false",
        "integration": "true",
        "go_checks": "false",
    }
    runner.reuse(tmp_path, "f" * 40, plan | {"integration_tests": "tests/integration/test_a.py"})
    assert "integration-core" in runner.reused
    runner.reused.clear()
    runner.reuse(tmp_path, "f" * 40, plan)  # the whole shard: a focused run cannot stand in
    assert "integration-core" not in runner.reused


def test_each_shard_runs_its_own_focus_and_the_core_shard_its_go_suites(
    tmp_path: Path,
) -> None:
    runner = reuse_runner(tmp_path)
    plan = {
        "plan": ["go", "storage", "storage-identity", "storage-recovery"],
        "numerical": "false",
        "integration": "true",
        "go_checks": "false",
        "go_database": "true",
        "integration_tests": "all",
        "integration_focus": json.dumps(
            {
                "storage": "tests/integration/test_a.py",
                "storage-identity": "all",
                "storage-recovery": "none",
            }
        ),
    }
    native = dict(runner.jobs(plan)[1])
    assert native["integration-core"][-1] == (
        "INTEGRATION_TESTS='tests/integration/test_a.py' GO_DATABASE_TESTS=1 "
        "INTEGRATION_SHARD=core make integration-check"
    )
    # A shard another change widens runs in full without widening the others.
    assert native["integration-identity"][-1] == "INTEGRATION_SHARD=identity make integration-check"
    assert native["integration-recovery"][-1].startswith("INTEGRATION_TESTS='none' ")
    text = pr_local_ci.describe(plan | {"reason": "component-selection", "wide_reasons": ["x: y"]})
    assert "integration-core: 1 file(s) + Go database suites" in text
    assert "integration-identity: all" in text and "    x: y" in text


def test_a_later_change_reruns_only_the_tests_it_can_affect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = reuse_runner(tmp_path)
    earlier_run(
        runner,
        "1" * 40,
        {"go": "success", "python": "success", "integration-core": "success"},
        python_tests="all",
        integration_tests="all",
    )
    monkeypatch.setattr(
        runner,
        "delta_plan",
        lambda *_: {
            "plan": ["go", "python", "storage"],
            "python_tests": "tests/test_x.py",
            "integration_focus": json.dumps({"storage": "tests/integration/test_b.py"}),
        },
    )
    plan = {
        "plan": ["go", "python", "storage"],
        "numerical": "false",
        "integration": "true",
        "go_checks": "false",
        "python_tests": "all",
        "integration_focus": json.dumps(
            {"storage": "tests/integration/test_a.py tests/integration/test_b.py"}
        ),
    }
    runner.reuse(tmp_path, "f" * 40, plan)
    key = f"{'c' * 40}-{'1' * 40}"
    assert runner.partial == {
        "python": (key, "tests/test_x.py"),
        "integration-core": (key, "tests/integration/test_b.py"),
    }
    python, native, _serial = runner.jobs(plan)
    assert "pytest -q -m 'not numerical' tests/test_x.py" in dict(python)["python"][-1]
    assert dict(native)["integration-core"][-1].startswith(
        "INTEGRATION_TESTS='tests/integration/test_b.py' "
    )
    # A shard the later change leaves alone is reused whole.
    runner = pr_local_ci.Runner(runner.state, tmp_path, "a" * 40, "b" * 40)
    monkeypatch.setattr(
        runner,
        "delta_plan",
        lambda *_: {"plan": ["go", "storage"], "integration_focus": '{"storage":"none"}'},
    )
    runner.reuse(tmp_path, "f" * 40, plan)
    assert "integration-core" in runner.reused
    assert pr_local_ci.narrowed("all", "tests/a.py") == "tests/a.py"
    assert pr_local_ci.narrowed("tests/a.py tests/b.py", "tests/b.py tests/c.py") == "tests/b.py"
    assert pr_local_ci.narrowed("tests/a.py", "all") == "tests/a.py"


def test_tampered_or_unclassifiable_evidence_is_never_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = reuse_runner(tmp_path)
    earlier_run(runner, "1" * 40, {"rust": "success"})
    path = runner.state / "evidence" / f"{'c' * 40}-{'1' * 40}.json"
    record = json.loads(path.read_text())
    record["jobs"].append({"name": "python", "status": "success"})
    path.write_text(json.dumps(record))
    plan = {"plan": ["python", "rust"], "numerical": "false", "integration": "false"}
    runner.reuse(tmp_path, "f" * 40, plan | {"go_checks": "false"})
    assert runner.reused == {}
    earlier_run(runner, "2" * 40, {"rust": "success"})

    def unavailable(*_: Any) -> set[str]:
        raise subprocess.CalledProcessError(1, "git")

    monkeypatch.setattr(runner, "delta_plan", unavailable)
    runner.reuse(tmp_path, "f" * 40, plan | {"go_checks": "false"})
    assert runner.reused == {}


def test_reuse_searches_every_record_and_rejects_stale_or_incompatible_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = reuse_runner(tmp_path)
    # The same head's earlier run is older than many unrelated newer runs.
    earlier_run(runner, "1" * 40, {"rust": "success", "python": "success"}, head="b" * 40)
    oldest = runner.state / "evidence" / f"{'c' * 40}-{'1' * 40}.json"
    os.utime(oldest, (1, 1))
    for index in range(15):
        earlier_run(runner, f"{index + 2:040x}", {"go": "failure"})
    earlier_run(runner, "a" * 40, {"frontend": "success"}, status="error")  # interrupted
    earlier_run(runner, "9" * 40, {"frontend": "success"}, status="unknown")  # unclassifiable
    earlier_run(runner, "b" * 40, {"frontend": "success"}, config="0" * 64)  # other tools
    compared: list[str] = []

    def delta(_work: Path, _commit: str, earlier: str) -> dict[str, Any]:
        compared.append(earlier)
        return {"plan": []}

    monkeypatch.setattr(runner, "delta_plan", delta)
    plan = {
        "plan": ["frontend", "python", "rust"],
        "numerical": "false",
        "integration": "false",
        "go_checks": "false",
        "python_tests": "tests/test_a.py",
    }
    runner.reuse(tmp_path, "f" * 40, plan)
    # An interrupted run's finished jobs count; its overall status never does.
    assert runner.reused == {
        "rust": f"{'c' * 40}-{'1' * 40}",
        "python": f"{'c' * 40}-{'1' * 40}",
        "frontend": f"{'c' * 40}-{'a' * 40}",
    }
    assert compared[0] == "e" * 40  # the same head is compared first
    # A Python result that ran fewer tests than this run needs does not count.
    runner.reused.clear()
    earlier = runner.state / "evidence" / f"{'c' * 40}-{'1' * 40}.json"
    earlier.unlink()
    earlier_run(runner, "1" * 40, {"python": "success"}, python_tests="tests/test_b.py")
    runner.reuse(tmp_path, "f" * 40, plan)
    assert "python" not in runner.reused
    assert pr_local_ci.python_tests_cover("all", "tests/test_a.py")
    assert pr_local_ci.python_tests_cover("tests/test_a.py tests/test_b.py", "tests/test_a.py")
    assert not pr_local_ci.python_tests_cover("tests/test_a.py", "all")
    assert pr_local_ci.python_tests_cover("none", "none")


def test_interrupted_run_resumes_from_its_signed_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = reuse_runner(tmp_path)
    runner.base, runner.tree = "c" * 40, "1" * 40
    runner.checkpoint = {
        "version": pr_local_ci.EVIDENCE_VERSION,
        "base": runner.base,
        "tree": runner.tree,
        "head": "d" * 40,
        "commit": "e" * 40,
        "plan": ["go", "python", "rust"],
        "flags": [],
        "runner": pr_local_ci.runner_digest(),
        "config": pr_local_ci.config_digest(runner.state),
        "host": os.uname().nodename,
    }
    runner.record("rust", "success", 1.0)
    runner.record("go", "reused", 0.0, f"{'c' * 40}-{'7' * 40}")
    runner.record("python", "failure", 1.0, "exit 1", ["tests/test_x.py::test_y"])
    # The process dies here: a signed checkpoint survives and is never a pass.
    saved = pr_local_ci.read_evidence(runner.state, runner.base, runner.tree)
    assert saved and saved["status"] == "running" and len(saved["jobs"]) == 3
    resumed = pr_local_ci.Runner(runner.state, tmp_path, runner.base, "d" * 40)
    resumed.tree = runner.tree

    def unexpected(*_: Any) -> dict[str, Any]:
        raise AssertionError("the same merge needs no delta classification")

    monkeypatch.setattr(resumed, "delta_plan", unexpected)
    plan = {"plan": ["go", "python", "rust"], "numerical": "false", "integration": "false"}
    resumed.reuse(tmp_path, "e" * 40, plan | {"go_checks": "false"})
    # Finished successes resume; a reused job keeps its original evidence; a failure reruns.
    assert resumed.reused == {
        "rust": f"{'c' * 40}-{'1' * 40}",
        "go": f"{'c' * 40}-{'7' * 40}",
    }
    # An interrupted baseline is never combined with a targeted reproduction.
    assert pr_local_ci.merged_baseline(saved, {"status": "success", "jobs": []}) == {
        "status": "success",
        "jobs": [],
    }


def test_earlier_pushes_and_merged_children_rank_before_unrelated_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = reuse_runner(tmp_path)
    earlier_run(runner, "1" * 40, {"rust": "success"}, head="1" * 40, commit="1" * 40)
    earlier_run(runner, "2" * 40, {"rust": "success"}, head="2" * 40, commit="2" * 40)
    os.utime(runner.state / "evidence" / f"{'c' * 40}-{'2' * 40}.json", (1, 1))
    # Head 2 is a child PR merged into this integration branch; head 1 is unrelated.
    monkeypatch.setattr(runner, "descends_from", lambda head: head == "2" * 40)
    ranked = [record["head"] for _b, _t, record in runner.reuse_candidates(set())]
    assert ranked == ["2" * 40, "1" * 40]


def test_targeted_python_tests_and_reproduction_plan(tmp_path: Path) -> None:
    runner = reuse_runner(tmp_path)
    plan = {
        "plan": ["python"],
        "numerical": "false",
        "integration": "false",
        "go_checks": "false",
    }
    targeted = runner.jobs(plan | {"python_tests": "tests/test_a.py tests/test_b.py"})
    commands = dict(targeted[0])["python"]
    assert commands[-1].endswith("pytest -q -m 'not numerical' tests/test_a.py tests/test_b.py")
    assert not any("test-coverage" in command for command in commands)
    many = " ".join(f"tests/test_{n}.py" for n in range(pr_local_ci.PARALLEL_FROM))
    wide = dict(runner.jobs(plan | {"python_tests": many})[0])["python"][-1]
    assert "host_resources.py gate --label test-python" in wide
    assert wide.endswith(f"pytest -q -n auto -m 'not numerical' {many}")
    assert dict(runner.jobs(plan | {"python_tests": "none"})[0])["python"][-1] == (
        "make build-python"
    )
    assert "test-coverage" in dict(runner.jobs(plan)[0])["python"][-1]
    runner.only = frozenset({"integration-identity", "browser"})
    full = sorted(pr_local_ci.SHARDS) + ["browser", "frontend", "go", "policy", "python", "rust"]
    assert runner.reproduction_plan(full) == ["browser", "frontend", "go", "storage-identity"]
    runner.only = frozenset({"nonexistent"})
    with pytest.raises(ValueError, match="Not in the full plan"):
        runner.reproduction_plan(full)


def test_targeted_baseline_adds_verdicts_to_the_same_runner_baseline() -> None:
    same = {"runner": "r", "config": "c", "host": "h"}
    existing = {
        **same,
        "status": "failure",
        "mac": "x",
        "jobs": [
            {"name": "go", "status": "failure", "failures": ["a"]},
            {"name": "rust", "status": "success"},
        ],
    }
    record = {
        **same,
        "status": "success",
        "only": ["python"],
        "jobs": [{"name": "python", "status": "success"}],
    }
    merged = pr_local_ci.merged_baseline(existing, record)
    assert [job["name"] for job in merged["jobs"]] == ["go", "rust", "python"]
    assert merged["status"] == "failure" and "only" not in merged and "mac" not in merged
    # A rerun replaces only its own job; another runner's verdicts are never combined.
    fixed = pr_local_ci.merged_baseline(
        existing, record | {"jobs": [{"name": "go", "status": "success"}], "only": ["go"]}
    )
    assert fixed["status"] == "success"
    assert pr_local_ci.merged_baseline(existing, record | {"runner": "other"})["jobs"] == [
        {"name": "python", "status": "success"}
    ]


def test_delta_plan_classifies_the_change_between_merge_trees(tmp_path: Path) -> None:
    runner = reuse_runner(tmp_path)
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", repo], check=True)
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "T")):
        git(repo, "config", key, value)
    (repo / "rust/simulation/src").mkdir(parents=True)
    (repo / "rust/simulation/src/lib.rs").write_text("// one\n")
    (repo / "README.md").write_text("# Test\n")
    earlier = commit(repo)
    (repo / "rust/simulation/src/lib.rs").write_text("// two\n")
    (repo / "README.md").write_text("# Changed\n")
    later = commit(repo)
    assert runner.delta_plan(repo, later, earlier)["plan"] == ["rust"]


def test_github_time_uses_the_quota_free_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    def fetch(request: Request, *, timeout: int) -> Any:
        assert request.get_method() == "GET"
        assert request.full_url == "https://api.github.com/rate_limit?matchforge_time=57"
        assert request.get_header("Cache-control") == "no-cache"
        assert not request.has_header("Authorization")
        return nullcontext(
            SimpleNamespace(
                geturl=lambda: request.full_url,
                headers={
                    "Date": format_datetime(ACTIVE, usegmt=True),
                    "X-RateLimit-Remaining": "0",
                },
            )
        )

    monkeypatch.setattr(pr_ci_window.time, "time_ns", lambda: 57)
    monkeypatch.setattr(pr_ci_window, "urlopen", fetch)
    assert pr_ci_window.github_time() == ACTIVE


def test_window_expiry_clock_rollback_outage_and_insecure_activation(tmp_path: Path) -> None:
    now: datetime = ACTIVE
    remote: datetime | None = ACTIVE

    def server() -> Any:
        if remote is None:
            raise OSError("offline")
        return remote

    verifier = window(tmp_path / "state", clock=lambda: now, remote_clock=server)
    assert verifier.authorized_time() == ACTIVE
    for point in (START - timedelta(seconds=1), END, ACTIVE - timedelta(hours=1)):
        now = point
        assert verifier.authorized_time() is None
    now, remote = ACTIVE, END
    verifier.sample = None
    assert verifier.authorized_time() is None
    remote, verifier.sample = None, None
    assert verifier.authorized_time() is None
    remote = ACTIVE
    assert verifier.authorized_time() == ACTIVE
    marker = verifier.directory / "active"
    marker.chmod(0o644)
    assert verifier.authorized_time() is None
    marker.chmod(0o600)
    marker.write_text("malformed")
    assert verifier.authorized_time() is None
    marker.unlink()
    assert verifier.authorized_time() is None


def status(checks: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "type": "required_status_checks",
        "parameters": {
            "strict_required_status_checks_policy": True,
            "required_status_checks": checks,
        },
    }


class Rules:
    def __init__(self, checks: list[dict[str, Any]]) -> None:
        self.checks = checks

    def get(self, path: str) -> Any:
        assert path == "/rules/branches/main"
        return [{"type": kind} for kind in ("deletion", "non_fast_forward", "update")] + [
            {
                "type": "pull_request",
                "parameters": {
                    "allowed_merge_methods": ["merge"],
                    "required_approving_review_count": 0,
                },
            },
            status(self.checks),
        ]


def test_rules_only_relax_hosted_requirement_and_preserve_both_apps() -> None:
    assert not required_rules(Rules([HOSTED, FOLLOW_UP, INDEPENDENT]), 12, 13, allow_local=True)  # type: ignore[arg-type]
    assert required_rules(Rules([FOLLOW_UP, INDEPENDENT]), 12, 13, allow_local=True)  # type: ignore[arg-type]
    for checks, allowed in (
        ([FOLLOW_UP, INDEPENDENT], False),
        ([FOLLOW_UP], True),
        ([FOLLOW_UP, INDEPENDENT, {"context": "Deterministic checks", "integration_id": 99}], True),
    ):
        with pytest.raises(Blocked, match="RULESET_NOT_ACTIVE"):
            required_rules(Rules(checks), 12, 13, allow_local=allowed)  # type: ignore[arg-type]


def test_merge_rechecks_expiry_after_publishing(monkeypatch: pytest.MonkeyPatch) -> None:
    controller = object.__new__(Controller)
    controller.local_ci = None
    candidate = Candidate(
        1,
        "head",
        "base",
        "base",
        1,
        Verification("base", "head", "tree", "v", ACTIVE.isoformat()),
        "ROUTINE",
    )
    published = []
    monkeypatch.setattr(controller, "refresh", lambda *_: None)
    monkeypatch.setattr(controller, "pass_gate", lambda *_: pytest.fail("green gate after expiry"))
    monkeypatch.setattr(controller, "publish_gate", lambda *args: published.append(args))
    with pytest.raises(Blocked, match="LOCAL_CI_EXPIRED"):
        controller.merge(candidate)
    assert published == [("head", "LOCAL_CI_EXPIRED: wait for the restored hosted checks")]


def test_releases_are_authorized_by_the_verified_merge_without_ci(
    repository: tuple[Path, str, str],
) -> None:
    """Issue #448: a manual merge authorizes release; no CI result is read or claimed."""
    repo, base, head = repository
    git(repo, "switch", "--quiet", "main")
    git(repo, "merge", "--quiet", "--no-ff", "canary")
    merge = git(repo, "rev-parse", "HEAD")
    pull: dict[str, Any] | None = {"number": 7, "head_sha": head, "merged_at": END.isoformat()}
    agent = object.__new__(Agent)
    agent.git = type("Mirror", (), {"mirror": repo / ".git"})()
    agent.github = type(
        "GitHub",
        (),
        {
            "pull_request": lambda self, sha: pull,
            "checks": lambda self, sha: pytest.fail("CI must not gate a merged release"),
        },
    )()
    record: dict[str, Any] = {"sha": merge}
    result = agent.merge_authorized_release(record)
    assert result.status == "SUCCESS" and result.local and result.run_id is None
    assert (result.local.base, result.local.sha) == (base, merge)
    assert result.local.tree == git(repo, "rev-parse", "HEAD^{tree}")
    assert "no test result is claimed" in result.detail and "PR #7" in result.detail
    assert record["merge_pr_verified"] is True
    stored = {"ci_workflow": {"local": asdict(result.local)}}
    assert ci_source(stored) == "owner_manual_merge"
    assert ci_policy(stored)["ci_policy"].startswith("OWNER_MANUAL_MERGE ")
    # A PR whose head is not the merge's second parent is not this merge.
    pull = {"number": 7, "head_sha": merge, "merged_at": END.isoformat()}
    assert agent.merge_authorized_release({"sha": merge}).status == "PENDING"
    pull = None
    assert agent.merge_authorized_release({"sha": merge}).status == "PENDING"


def test_restores_rule_before_actions_and_retries_after_outage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    window(state)
    actions = {"enabled": True, "allowed_actions": "all", "sha_pinning_required": False}
    original = {
        "repository": "sir-radar/match-forge",
        "actions": actions,
        "workflow_permissions": {},
        "workflows": {},
    }
    (state / "before.json").write_text(json.dumps(original))
    (state / "before.json").chmod(0o600)
    (state / "restore-required.json").write_text(json.dumps({"restore_after": END.isoformat()}))
    updates: list[str] = []
    enabled = False
    unavailable = True

    def api(path: str) -> Any:
        return (
            {"enabled": False}
            if path == settings.ACTIONS and not enabled
            else actions
            if path == settings.ACTIONS
            else {}
        )

    def set_actions(method: str, path: str, body: dict[str, Any]) -> None:
        nonlocal enabled
        assert updates[-1] == "rule" and not (state / "active").exists()
        if unavailable:
            raise RuntimeError("GitHub outage")
        enabled = True
        updates.append("actions")

    monkeypatch.setattr(settings, "utcnow", lambda: END)
    monkeypatch.setattr(settings, "github_time", lambda: END)
    monkeypatch.setattr(settings, "switch_rule", lambda *args, **kwargs: updates.append("rule"))
    monkeypatch.setattr(settings, "github", api)
    monkeypatch.setattr(settings, "update", set_actions)
    monkeypatch.setattr(settings, "workflow_states", dict)
    monkeypatch.setattr(settings, "verify_rules", lambda *args, **kwargs: None)
    monkeypatch.setattr(settings, "probe_allowance", lambda *args: updates.append("probe"))
    with pytest.raises(RuntimeError, match="outage"):
        settings.restore(state)
    assert (state / "restore-required.json").exists()
    unavailable = False
    settings.restore(state)
    assert updates == ["rule", "rule", "actions", "probe"]
    assert (state / "restored.json").is_file()
    assert not (state / "restore-required.json").exists()


def test_ruleset_delta_only_removes_source_bound_hosted_check() -> None:
    rule = {
        "rules": [{"type": "deletion"}, status([HOSTED, FOLLOW_UP, INDEPENDENT])],
        "bypass_actors": [],
    }
    expected = copy.deepcopy(rule)
    expected["rules"][1]["parameters"]["required_status_checks"].pop(0)
    assert settings.without_hosted(rule) == expected
    assert rule["rules"][1]["parameters"]["required_status_checks"][0] == HOSTED
    with pytest.raises(ValueError, match="original source"):
        settings.without_hosted(expected)


def test_launchd_runs_and_retries_independently(tmp_path: Path) -> None:
    job = settings.launch_job(tmp_path, tmp_path / "trusted", Path(sys.executable))
    assert job["RunAtLoad"] and job["StartInterval"] == 300
    assert job["ProgramArguments"][-1] == "restore"
    assert job["WorkingDirectory"] == str(tmp_path / "trusted")


def test_controller_uses_local_evidence_only_after_github_drops_hosted_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts import pr_controller

    controller = object.__new__(Controller)
    controller.local_mode = None
    controller.read = object()  # type: ignore[assignment]
    controller.tree = GitTree(tmp_path)
    controller.local_ci = window(tmp_path / "state")
    verified = Verification("base", "head", "tree", "v", ACTIVE.isoformat())
    monkeypatch.setattr(controller.local_ci, "verify", lambda *args: verified)
    monkeypatch.setattr(pr_controller, "deterministic_ci", lambda *args: (7, 1))
    monkeypatch.setattr(controller, "verify_rules", lambda: True)
    assert controller.verification({}, "base", "head") is verified
    controller.local_mode = False
    assert controller.verification({}, "base", "head") == (7, 1)


def test_allowance_probe_turns_actions_off_until_hosted_runner_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    now = END
    runs: list[dict[str, Any]] = [{"id": 5}]
    calls: list[tuple[str, str]] = []
    refused = {"id": 9, "runner_name": "", "steps": []}
    started = {"id": 10, "runner_name": "GitHub Actions 1", "steps": [{"name": "true"}]}
    job = refused

    def api(path: str) -> Any:
        if path.endswith("/runs?event=workflow_dispatch&per_page=1"):
            return {"workflow_runs": runs[-1:]}
        if path.endswith("/jobs"):
            return {"jobs": [job]}
        if path.endswith("/annotations"):
            return (
                [{"message": "The job was not started because ... spending limit"}]
                if job is refused
                else []
            )
        return runs[-1]

    monkeypatch.setattr(settings, "utcnow", lambda: now)
    monkeypatch.setattr(settings, "github", api)
    monkeypatch.setattr(settings, "update", lambda method, path, body: calls.append((method, path)))
    with pytest.raises(ValueError, match="ALLOWANCE_PROBE_PENDING: dispatched"):
        settings.probe_allowance(state)
    assert calls[-1][1].endswith("pr-delivery-events.yml/dispatches")
    runs.append({"id": 6, "status": "completed", "conclusion": "failure"})
    with pytest.raises(ValueError, match="ALLOWANCE_NOT_RESET"):
        settings.probe_allowance(state)
    assert calls[-1] == ("PUT", settings.ACTIONS)
    with pytest.raises(ValueError, match="waiting before the next hosted probe"):
        settings.probe_allowance(state)
    now = END + timedelta(hours=2)
    with pytest.raises(ValueError, match="dispatched"):
        settings.probe_allowance(state)
    runs.append({"id": 7, "status": "completed", "conclusion": "success"})
    job = started
    settings.probe_allowance(state)
    assert json.loads((state / "probe.json").read_text())["result"] == "started"
    settings.probe_allowance(state)  # Idempotent once proven.


def owner_signer(tmp_path: Path) -> tuple[Path, Any]:
    key = tmp_path / "owner"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)

    def sign(message: str) -> str:
        path = tmp_path / "message.txt"
        path.write_text(message)
        (tmp_path / "message.txt.sig").unlink(missing_ok=True)  # ssh-keygen keeps an old one.
        subprocess.run(
            ["ssh-keygen", "-Y", "sign", "-n", "matchforge-delivery", "-f", str(key), str(path)],
            check=True,
            capture_output=True,
        )
        return (tmp_path / "message.txt.sig").read_text().strip()

    return key.with_suffix(".pub"), sign


def test_future_windows_need_owner_signature_reason_and_14_day_bound(tmp_path: Path) -> None:
    public, sign = owner_signer(tmp_path)
    start = END + timedelta(days=30)
    window = Window(start, start + timedelta(hours=24), "GitHub Actions quota unavailable", "")
    with pytest.raises(ValueError, match="owner's signature"):
        window.validate(public)
    signed = Window(window.start, window.until, window.reason, sign(window.message()))
    signed.validate(public)
    with pytest.raises(ValueError, match="owner's signature"):
        Window(start, signed.until, "another reason", signed.approval).validate(public)
    with pytest.raises(ValueError, match="at most 14 days"):
        Window(start, start + timedelta(days=15), "x", signed.approval).validate(public)
    with pytest.raises(ValueError, match="only the November window"):
        Window(start, start + timedelta(days=1), "x", ISSUE_393).validate(public)
    Window(START + timedelta(hours=4), END, "quota", ISSUE_393).validate(None)


def test_off_request_bounds_and_asks_for_signature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    public, _ = owner_signer(tmp_path)
    (state / "config.json").write_text(json.dumps({"owner_key": str(public)}))
    monkeypatch.setattr(settings, "utcnow", lambda: ACTIVE)
    window = settings.requested_window(state, "2026-12-01T00:00:00Z", None, "quota", None)
    assert (window.until, window.approval) == (END, ISSUE_393)
    later = END + timedelta(days=40)
    monkeypatch.setattr(settings, "utcnow", lambda: later)
    with pytest.raises(ValueError, match="OWNER_SIGNATURE_REQUIRED"):
        settings.requested_window(state, None, 24, "GitHub Actions quota unavailable", None)
    assert "github-ci-off" in (state / "github-ci-off-request.txt").read_text()
    with pytest.raises(ValueError, match="at most 14 days"):
        settings.requested_window(state, None, 24 * 15, "x", None)
    with pytest.raises(ValueError, match="REASON"):
        settings.requested_window(state, None, 1, " ", None)
    with pytest.raises(ValueError, match="exactly one"):
        settings.requested_window(state, "2026-12-01T00:00:00Z", 1, "x", None)


@pytest.mark.parametrize(
    ("active", "actions", "hosted", "expected"),
    [
        (False, True, True, "HOSTED_CI_ON"),
        (True, False, False, "LOCAL_CI_ONLY_UNTIL"),
        (True, True, False, "DRIFT_DETECTED"),
        (False, False, False, "DRIFT_DETECTED"),
    ],
)
def test_status_names_each_mode_and_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    active: bool,
    actions: bool,
    hosted: bool,
    expected: str,
) -> None:
    state = tmp_path / "state"
    if active:
        window(state)
    else:
        state.mkdir(mode=0o700)
    checks = [HOSTED, FOLLOW_UP] if hosted else [FOLLOW_UP]
    effective = [
        {"type": "required_status_checks", "parameters": {"required_status_checks": checks}}
    ]
    monkeypatch.setattr(settings, "utcnow", lambda: ACTIVE)
    monkeypatch.setattr(
        settings,
        "github",
        lambda path: {"enabled": actions} if path == settings.ACTIONS else effective,
    )
    assert settings.classify(state)[0].startswith(expected)


def test_expired_window_reports_pending_restore_or_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    window(state)
    (state / "restore-required.json").write_text(json.dumps({"restore_after": END.isoformat()}))
    monkeypatch.setattr(settings, "utcnow", lambda: END)
    assert settings.classify(state)[0] == "EXPIRED_RESTORE_PENDING"
    (state / "restore-failure.json").write_text("{}")
    assert settings.classify(state)[0] == "ERROR_FAIL_CLOSED"
    (state / "active").write_text("{}")
    assert settings.classify(state)[0] == "ERROR_FAIL_CLOSED"


def nonblocking(state: Path, public: Path, sign: Any, **changes: Any) -> Nonblocking:
    (state / "config.json").write_text(json.dumps({"owner_key": str(public)}))
    policy = Nonblocking(END, "Issue #410 owner direction", "")
    policy = Nonblocking(policy.until, policy.reason, sign(policy.message()))
    record = policy.record() | changes
    (state / "nonblocking").write_text(json.dumps(record))
    (state / "nonblocking").chmod(0o600)
    return policy


def test_nonblocking_needs_its_own_signature_and_never_passes_deadline(tmp_path: Path) -> None:
    public, sign = owner_signer(tmp_path)
    window_record = Window(START, END, "quota", ISSUE_393)
    policy = Nonblocking(END, "Issue #410", "")
    with pytest.raises(ValueError, match="owner's signature"):
        policy.validate(public, window_record)
    # A LOCAL_CI_ONLY window signature cannot be replayed as CI_NONBLOCKING.
    replay = sign(Window(START, END, "Issue #410", "").message())
    with pytest.raises(ValueError, match="owner's signature"):
        Nonblocking(END, "Issue #410", replay).validate(public, window_record)
    signed = Nonblocking(END, "Issue #410", sign(policy.message()))
    signed.validate(public, window_record)
    with pytest.raises(ValueError, match="owner's signature"):
        Nonblocking(END, "other reason", signed.signature).validate(public, window_record)
    late = Nonblocking(END + timedelta(hours=1), "Issue #410", "")
    with pytest.raises(ValueError, match="2026-12-01"):
        Nonblocking(late.until, late.reason, sign(late.message())).validate(public, window_record)
    short = Window(START, END - timedelta(days=1), "quota", ISSUE_393)
    with pytest.raises(ValueError, match="outlast"):
        signed.validate(public, short)


def test_nonblocking_skips_runner_and_states_policy_without_claiming_tests(
    tmp_path: Path, repository: tuple[Path, str, str]
) -> None:
    repo, base, head = repository
    public, sign = owner_signer(tmp_path)
    launches = Launches()
    local = window(tmp_path / "state", launch=launches)
    policy = nonblocking(local.directory, public, sign)
    result = local.verify(GitTree(repo / ".git"), base, head)
    assert launches.calls == []
    assert result.policy == policy.reference and result.verifier == "CI_NONBLOCKING"
    assert result.summary.startswith("CI policy: not required during authorized window")
    assert "no test result is claimed" in result.summary and "passed" not in result.summary
    # Stable across cycles, so the controller's refresh comparison holds.
    assert local.verify(GitTree(repo / ".git"), base, head) == result
    assert local.nonblocking_active(policy.reference)
    assert not local.nonblocking_active("CI_NONBLOCKING other")


def test_nonblocking_fails_closed_to_local_ci(
    tmp_path: Path, repository: tuple[Path, str, str]
) -> None:
    repo, base, head = repository
    public, sign = owner_signer(tmp_path)
    launches = Launches()
    local = window(tmp_path / "state", launch=launches)
    nonblocking(local.directory, public, sign, reason="tampered")
    with pytest.raises(Blocked, match="CI_WAITING"):
        local.verify(GitTree(repo / ".git"), base, head)
    assert len(launches.calls) == 1 and not local.nonblocking_active()
    # Near the deadline on either clock the exemption ends before the window.
    late = END - timedelta(seconds=10)
    expiring = window(tmp_path / "late", clock=lambda: late, remote_clock=lambda: late)
    nonblocking(expiring.directory, public, sign)
    assert not expiring.nonblocking_active()


def test_nonblocking_off_revokes_signature_and_restore_expires_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    public, sign = owner_signer(tmp_path)
    local = window(tmp_path / "state")
    policy = nonblocking(local.directory, public, sign)
    assert local.nonblocking_active()
    record = (local.directory / "nonblocking").read_text()
    settings.nonblocking_off(local.directory)
    assert not local.nonblocking_active()
    (local.directory / "nonblocking").write_text(record)  # Replay the same signature.
    (local.directory / "nonblocking").chmod(0o600)
    assert not local.nonblocking_active()
    signature = tmp_path / "replay.sig"
    signature.write_text(policy.signature)
    monkeypatch.setattr(settings, "utcnow", lambda: ACTIVE)
    with pytest.raises(ValueError, match="OWNER_SIGNATURE_REQUIRED"):
        settings.requested_nonblocking(local.directory, None, policy.reason, signature)
    monkeypatch.setattr(settings, "utcnow", lambda: END)
    settings.expire_nonblocking(local.directory, early=False)
    assert not (local.directory / "nonblocking").exists()


def test_merge_and_cutover_recheck_nonblocking_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    controller = object.__new__(Controller)
    controller.local_ci = type(
        "Local",
        (),
        {"authorized_time": lambda self: ACTIVE, "nonblocking_active": lambda *a: False},
    )()
    verification = Verification("base", "head", "tree", "CI_NONBLOCKING", END.isoformat(), (), "p")
    candidate = Candidate(1, "head", "base", "base", 1, verification, "ROUTINE")
    monkeypatch.setattr(controller, "refresh", lambda *_: None)
    monkeypatch.setattr(controller, "pass_gate", lambda *_: pytest.fail("green gate after end"))
    monkeypatch.setattr(controller, "publish_gate", lambda *args: None)
    with pytest.raises(Blocked, match="CI_NONBLOCKING_ENDED"):
        controller.merge(candidate)
    record = {"ci_workflow": {"local": {"policy": "p", "checked_at": "t", "tree": "x"}}}
    assert ci_source(record) == "nonblocking_owner_window"
    assert ci_policy(record) == {"ci_policy": "p", "ci_policy_until": "t", "tree": "x"}


def test_failed_job_signs_its_failures_and_other_jobs_still_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = reuse_runner(tmp_path)
    output = (
        "FAILED tests/test_a.py::test_x - AssertionError\n"
        "go/api/x.go:80:1: complexity is 12 (cyclop)\n"
        "--- FAIL: TestQueue (0.1s)\nnoise\n"
        "2026/12/05 11:19:13 goose run: ERROR 2026_live.sql: failed to run SQL migration\n"
        "    [desktop] › e2e/live.spec.ts:71:7 › records requests \n"
    )

    def shell(work: Path, command: str, *, log: Any = None, **_: Any) -> None:
        if command == "fail":
            log.write(output)
            raise pr_local_ci.JobFailed("exit 1")

    monkeypatch.setattr(runner, "shell", shell)
    runner.job(tmp_path, "policy", ["fail"], tmp_path / "run")
    runner.job(tmp_path, "python", ["ok"], tmp_path / "run")
    assert [(r["name"], r["status"]) for r in runner.results] == [
        ("policy", "failure"),
        ("python", "success"),  # a failure no longer leaves later jobs unverified
    ]
    assert runner.results[0]["failures"] == [
        "go test TestQueue",
        "go/api/x.go: complexity is 12 (cyclop)",
        "migration 2026_live.sql",
        "playwright [desktop] e2e/live.spec.ts › records requests",
        "tests/test_a.py::test_x",
    ]


def test_a_test_job_that_never_reported_is_a_setup_failure() -> None:
    from scripts import pr_local_ci

    ran = "....F\nFAILED tests/a.py::t - x\n1 failed, 4 passed, 2 skipped in 9.81s\n"
    assert pr_local_ci.setup_failures("integration-core", ran) == []
    assert pr_local_ci.setup_failures("python", "== 3 passed in 1.20s ==") == []
    for log in (
        "goose run: ERROR 1_a.sql: failed",
        "Integration shard is empty: core",
        "no tests ran in 0.01s",
        "failed to create network: all predefined address pools have been fully subnetted",
    ):
        assert pr_local_ci.setup_failures("integration-core", log) == [
            "setup integration-core: tests did not run"
        ]
    assert pr_local_ci.setup_failures("go", "--- FAIL: TestX") == []


def test_nightly_regression_runs_once_per_main_commit_in_quiet_hours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[list[str]] = []

    class Finished:
        def poll(self) -> int:
            return 0

    def launch(argv: list[str]) -> Finished:
        started.append(argv)
        return Finished()

    local = window(tmp_path / "state", launch=launch)
    main = "a" * 40
    monkeypatch.setattr(pr_ci_window, "NIGHT_HOURS", range(0))
    assert not local.nightly(tmp_path, main)  # outside quiet hours
    monkeypatch.setattr(pr_ci_window, "NIGHT_HOURS", range(24))
    assert local.nightly(tmp_path, main)
    assert started[-1][-4:] == ["nightly", "--source", str(tmp_path), main]
    summary = {"main": main, "status": "failure", "finished_at": ACTIVE.isoformat()}
    (tmp_path / "state" / pr_local_ci.NIGHTLY).write_text(json.dumps(summary))
    assert not local.nightly(tmp_path, main)  # a failure stands until main changes
    assert local.nightly(tmp_path, "b" * 40)
    assert len(started) == 2


def test_nightly_regression_is_reported_to_every_agent(tmp_path: Path) -> None:
    from scripts.agent_tasks import nightly_regression

    assert nightly_regression(tmp_path) == []
    report = {
        "main": "a" * 40,
        "status": "failure",
        "finished_at": "2026-12-06T03:00:00+00:00",
        "log": "/state/runs/x",
        "failed": [{"job": "integration-core", "failures": ["tests/integration/test_a.py::t"]}],
    }
    (tmp_path / pr_local_ci.NIGHTLY).write_text(json.dumps(report))
    lines = nightly_regression(tmp_path)
    assert lines[0].startswith("NIGHTLY REGRESSION FAILURE on main aaaaaaaaaaaa")
    assert "integration-core: tests/integration/test_a.py::t" in lines[1]
    (tmp_path / pr_local_ci.NIGHTLY).write_text(json.dumps(report | {"status": "success"}))
    assert nightly_regression(tmp_path) == []


def test_nightly_records_mains_full_baseline_and_its_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    record = {
        "status": "failure",
        "tree": "t" * 40,
        "finished_at": "2026-12-06T03:00:00+00:00",
        "log": "/state/runs/x",
        "jobs": [
            {"name": "python", "status": "success"},
            {"name": "integration-core", "status": "failure", "failures": ["test_a"]},
        ],
    }

    def verify(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append((args, kwargs))
        return record

    monkeypatch.setattr(pr_local_ci, "verify", verify)
    summary = pr_local_ci.nightly(tmp_path, tmp_path, "a" * 40)
    assert calls == [((tmp_path, tmp_path, "a" * 40, "a" * 40), {"full": True})]
    assert summary is not None and summary["failed"] == [
        {"job": "integration-core", "failures": ["test_a"]}
    ]
    assert json.loads((tmp_path / pr_local_ci.NIGHTLY).read_text()) == summary


def test_cleanup_removes_only_stacks_left_by_killed_verification_runs(tmp_path: Path) -> None:
    work = tmp_path / "work"
    (work / "abc123").mkdir(parents=True)
    calls = tmp_path / "calls"
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = ps ]; then\n'
        f"  printf 'mf-wt-abc-1\\t{work}/abc123\\n'\n"
        f"  printf 'mf-wt-gone-2\\t{work}/gone\\n'\n"
        f"  printf 'mf-wt-dev-3\\t{tmp_path}/worktrees/dev\\n'\n"
        "  printf 'football-forecasting\\t/srv/operating\\n'\n"
        f'else echo "$@" >> {calls}; fi\n'
    )
    docker.chmod(0o755)
    assert pr_local_ci.reap_stacks(work, docker=str(docker)) == [
        "stack:mf-wt-abc-1",
        "stack:mf-wt-gone-2",
    ]
    assert calls.read_text().splitlines() == [
        "compose --project-name mf-wt-abc-1 down --volumes --remove-orphans",
        "compose --project-name mf-wt-gone-2 down --volumes --remove-orphans",
    ]
    # Active worktrees are never torn down while their verification run is running.
    calls.write_text("")
    assert pr_local_ci.reap_stacks(work, docker=str(docker), active={"abc123"}) == [
        "stack:mf-wt-gone-2"
    ]
    assert pr_local_ci.reap_stacks(work, docker=str(tmp_path / "missing")) == []


def test_dependencies_skip_unaffected_environments(tmp_path: Path) -> None:
    runner = reuse_runner(tmp_path)
    (runner.state / "runs").mkdir()
    ran: list[str] = []
    runner.shell = lambda _w, cmd, **_kw: ran.append(cmd)  # type: ignore[method-assign]
    log = runner.state / "runs" / "key"

    # Documentation-only: zero environment setup commands run.
    runner.dependencies(tmp_path, {"plan": []}, log)
    assert ran == [] and runner.results[-1]["status"] == "not_applicable"

    # Frontend-only, Go-only, Rust-only: none run uv sync --locked.
    for plan_jobs, expected_cmd in [
        (["frontend"], "cd web && pnpm install --frozen-lockfile --prefer-offline"),
        (["go"], "(cd go/api && go mod download)"),
        (["rust"], "cargo fetch --locked"),
    ]:
        ran.clear()
        runner.dependencies(tmp_path, {"plan": plan_jobs}, log)
        assert ran == [expected_cmd]


def test_full_regression_resumes_only_interrupted_exact_tree_and_runs_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = reuse_runner(tmp_path)
    assert runner.environment()["TMPDIR"] == str(runner.run_tmp)
    full_runner = pr_local_ci.Runner(runner.state, tmp_path, "a" * 40, "b" * 40, full=True)
    assert full_runner.environment()["MATCHFORGE_HEAVY_LOW_PRIORITY"] == "1"

    # Unrelated finished evidence must never satisfy a --full run.
    earlier_run(runner, "1" * 40, {"rust": "success", "frontend": "success"})
    monkeypatch.setattr(full_runner, "delta_plan", lambda *_: {"plan": []})
    full_runner.tree = "2" * 40
    # Interrupted running checkpoint of exact (base, tree) resumes finished jobs.
    pr_local_ci.write_evidence(
        full_runner.state,
        {
            "version": pr_local_ci.EVIDENCE_VERSION,
            "base": "a" * 40,
            "tree": "2" * 40,
            "head": "b" * 40,
            "commit": "e" * 40,
            "status": "running",
            "plan": ["rust", "frontend"],
            "flags": [],
            "jobs": [{"name": "rust", "status": "success"}],
            "runner": pr_local_ci.runner_digest(),
            "config": pr_local_ci.config_digest(full_runner.state),
            "host": os.uname().nodename,
        },
    )
    existing = pr_local_ci.read_evidence(full_runner.state, "a" * 40, "2" * 40)
    assert existing and existing["status"] == "running"
    full_runner.resume(pr_local_ci.key_for("a" * 40, "2" * 40), existing, {"rust", "frontend"})
    assert full_runner.reused == {"rust": f"{'a' * 40}-{'2' * 40}"}


def test_concurrent_verify_and_clean_do_not_serialize_or_delete_active_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", repo], check=True)
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "T")):
        git(repo, "config", key, value)
    (repo / "README.md").write_text("# Base\n")
    base = commit(repo)
    (repo / "README.md").write_text("# One\n")
    head1 = commit(repo)
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", base], check=True)
    (repo / "README.md").write_text("# Two\n")
    head2 = commit(repo)

    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    (state / "config.json").write_text(
        json.dumps({"workspace": str(tmp_path), "path": os.environ["PATH"], "protected_ports": []})
    )
    (state / "evidence.key").write_text(os.urandom(32).hex())
    (state / "evidence.key").chmod(0o600)
    (state / "locks").mkdir(mode=0o700)

    barrier = threading.Barrier(2, timeout=10)

    def concurrent_run(self: pr_local_ci.Runner) -> dict[str, Any]:
        self.prepare_mirror()
        barrier.wait()  # deadlocks if a global lock serializes verify()
        return {
            "version": pr_local_ci.EVIDENCE_VERSION,
            "base": self.base,
            "tree": pr_local_ci.merge_tree(self.mirror, self.base, self.head),
            "head": self.head,
            "status": "success",
            "plan": [],
            "jobs": [],
        }

    monkeypatch.setattr(pr_local_ci.Runner, "run", concurrent_run)
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(pr_local_ci.verify, state, repo / ".git", base, head1)
        f2 = pool.submit(pr_local_ci.verify, state, repo / ".git", base, head2)
        r1, r2 = f1.result(), f2.result()
    assert r1 and r1["status"] == "success" and r2 and r2["status"] == "success"

    # Active worktrees and their run-tmp directories survive clean(state), and
    # legacy work/tmp directories are left alone while runner.lock is held.
    active_work = state / "checkouts" / "active-99999"
    stale_work = state / "checkouts" / "stale-11111"
    active_tmp = state / "run-tmp" / "run-99999"
    stale_tmp = state / "run-tmp" / "run-11111"
    legacy_work = state / "work" / "legacy-22222"
    legacy_tmp = state / "tmp" / "legacy-tmp-22222"
    for d in (active_work, stale_work, active_tmp, stale_tmp, legacy_work, legacy_tmp):
        d.mkdir(parents=True)
        os.utime(d, (1, 1))
    lock_handle = pr_local_ci.locked(state / "locks" / "work-active-99999.lock", wait=False)
    legacy_lock = pr_local_ci.locked(state / "locks" / "runner.lock", wait=False)
    assert lock_handle is not None and legacy_lock is not None
    try:
        removed = pr_local_ci.clean(state)
    finally:
        lock_handle.close()
        legacy_lock.close()
    assert active_work.exists() and active_tmp.exists()
    assert legacy_work.exists() and legacy_tmp.exists()
    assert not stale_work.exists() and not stale_tmp.exists()
    assert set(removed) >= {"stale-11111", "run-11111"}
    # Once runner.lock is released, aged legacy directories are cleaned.
    removed_after = pr_local_ci.clean(state)
    assert not legacy_work.exists() and not legacy_tmp.exists()
    assert set(removed_after) >= {"legacy-22222", "legacy-tmp-22222"}


def test_policy_job_uses_xdist_gate_and_failure_signatures_normalize_coverage(
    tmp_path: Path,
) -> None:
    runner = reuse_runner(tmp_path)
    python_lane = dict(
        runner.jobs(
            {"plan": ["policy"], "numerical": "false", "integration": "false", "go_checks": "false"}
        )[0]
    )
    assert "host_resources.py gate --label test-policy" in python_lane["policy"][-1]
    assert "pytest -q -n auto" in python_lane["policy"][-1]

    signatures = pr_local_ci.failure_signatures(
        "/Users/radar/Developer/match-forge/.local/ci-window/checkouts/4808f433d864-37074/"
        ".venv/lib/python3.13/site-packages/coverage/control.py:967: CoverageWarning: No data\n"
        "Coverage failure: total of 61 is less than fail-under=62\n"
    )
    assert signatures == [
        ".venv/lib/python3.13/site-packages/coverage/control.py: CoverageWarning: No data",
        "Coverage failure: total of 61 is less than fail-under=62",
    ]


# -- targeted CI (#1252) ----------------------------------------------------------


def targeted_plan(**extra: Any) -> dict[str, Any]:
    paths = [
        {"status": "M", "path": "scripts/agent_tasks.py"},
        {"status": "A", "path": "tests/test_agent_tasks.py"},
        {"status": "D", "path": "scripts/gone.py"},
        {"status": "M", "path": "go/api/internal/storage/a.go"},
        {"status": "M", "path": "scripts/run.sh"},
    ]
    return {
        "plan": ["go", "python", "storage"],
        "numerical": "false",
        "integration": "false",
        "go_checks": "true",
        "python_tests": "tests/test_agent_tasks.py",
        "integration_tests": "tests/integration/test_a.py",
        "wide_reasons": [],
        "paths": paths,
    } | extra


def test_targeted_runs_check_only_changed_files_and_selected_tests(tmp_path: Path) -> None:
    runner = reuse_runner(tmp_path)
    python, native, _ = runner.jobs(targeted_plan(), targeted=True)
    baseline, unit = dict(python)["baseline"], dict(python)["python"]
    assert baseline == ["python3 scripts/check_docs.py", "shellcheck scripts/run.sh"]
    assert "ruff format --check scripts/agent_tasks.py tests/test_agent_tasks.py" in unit[1]
    assert unit[3].endswith("mypy scripts/agent_tasks.py")  # deleted files are not checked
    assert unit[-1].endswith("pytest -q tests/test_agent_tasks.py")
    assert not any("make format-check-python" in c or "make lint-python" in c for c in unit)
    go = dict(native)["go"]
    assert go[-1].endswith("go test ./internal/storage") and "./..." not in " ".join(go)
    # The focused integration list is the same one the full plan runs.
    assert dict(native)["integration-core"][-1].startswith(
        "INTEGRATION_TESTS='tests/integration/test_a.py' "
    )
    # The full plan is untouched by the targeted mode.
    assert (
        "make format-check-python lint-python project-status-check"
        in dict(runner.jobs(targeted_plan())[0])["python"]
    )


def test_a_selection_the_classifier_cannot_narrow_is_ineligible(tmp_path: Path) -> None:
    assert pr_local_ci.targeted_blockers(targeted_plan()) == []
    wide = targeted_plan(wide_reasons=["scripts/release_agent.py: release-preflight"])
    assert pr_local_ci.targeted_blockers(wide) == ["scripts/release_agent.py: release-preflight"]
    assert pr_local_ci.targeted_blockers(targeted_plan(python_tests="all")) == [
        "python: every unit test is selected"
    ]
    assert pr_local_ci.targeted_blockers(targeted_plan(integration_tests="all")) == [
        "integration-core: every test is selected"
    ]
    frontend = targeted_plan(plan=["frontend", "python"])
    assert pr_local_ci.targeted_blockers(frontend) == ["frontend: no file-level selection"]
    runner = reuse_runner(tmp_path)
    runner.targeted = True
    record: dict[str, Any] = {}
    with pytest.raises(pr_local_ci._Ineligible):
        runner.gate(tmp_path, "c" * 40, "t" * 40, wide, record)
    assert record["status"] == "ineligible" and runner.results == []  # nothing ran
    with pytest.raises(ValueError):  # a changed-file list never carries shell syntax
        pr_local_ci.changed_files(
            targeted_plan(paths=[{"status": "M", "path": "x;rm.py"}]), (".py",), ("",)
        )


def test_targeted_and_full_evidence_never_stand_in_for_each_other(tmp_path: Path) -> None:
    runner = reuse_runner(tmp_path)
    earlier_run(runner, "f" * 40, {"python": "success"})
    earlier_run(runner, "f" * 40, {"python": "success"}, mode="targeted", full_ci="NOT_RUN")
    full = pr_local_ci.read_evidence(runner.state, "c" * 40, "f" * 40)
    targeted = pr_local_ci.read_evidence(runner.state, "c" * 40, "f" * 40, targeted=True)
    assert full is not None and "mode" not in full
    assert targeted is not None and targeted["full_ci"] == "NOT_RUN"
    assert (runner.state / "evidence-targeted").is_dir()
    # A targeted record moved into the full-CI directory is rejected, not trusted.
    (runner.state / "evidence" / f"{'c' * 40}-{'f' * 40}.json").write_bytes(
        (runner.state / "evidence-targeted" / f"{'c' * 40}-{'f' * 40}.json").read_bytes()
    )
    with pytest.raises(ValueError, match="wrong pathway"):
        pr_local_ci.read_evidence(runner.state, "c" * 40, "f" * 40)
    # Full-CI reuse never adopts a targeted run, even one placed among full runs.
    assert runner.reuse_candidates() == []
    with pytest.raises(ValueError, match="never a baseline"):
        pr_local_ci.verify(runner.state, tmp_path, "a" * 40, "a" * 40, full=True, targeted=True)
