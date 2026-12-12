"""Combined coverage evidence: real pytest runs under the host plugin, then combination."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_coverage as cc

MODULE = f"{cc.SOURCE}/m.py"
CODE = "def f(x):\n    if x:\n        return 1\n    return 2\n\n\ndef g():\n    return 3\n"


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout


def write(root: Path, files: dict[str, str | None]) -> dict[str, str]:
    for path, text in files.items():
        target = root / path
        if text is None:
            target.unlink()
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    git(root, "add", "-A")
    git(root, "commit", "-qm", "step", "--allow-empty")
    return cc.blobs(lambda *args: git(root, *args), "HEAD")


def measure(root: Path, job: str, tests: list[str], tree: dict[str, str], when: str) -> str:
    """Run pytest exactly as a local CI job does and store the artifact."""
    cc.prepare(root)
    for stale in (root / cc.DIRECTORY / job).glob(".coverage*"):
        stale.unlink()
    plugin = root / cc.DIRECTORY
    env = {
        **os.environ,
        "COVERAGE_FILE": str(plugin / job / ".coverage"),
        "MF_CI_COVERAGE_RC": str(plugin / "coveragerc"),
        "PYTHONPATH": f"{plugin / 'plugin'}{os.pathsep}{root / 'python/football/src'}",
        "PYTEST_ADDOPTS": f"-p {cc.PLUGIN}",
    }
    (plugin / job).mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *tests],
        cwd=root,
        env=env,
        check=True,
        capture_output=True,
    )
    digest = cc.collect(root, job, tree, when, root / "store")
    assert digest
    return digest


def covered(root: Path, digests: list[str], tree: dict[str, str]) -> dict[str, Any]:
    artifacts = [cc.load(root / "store", digest) for digest in digests]
    arcs, _, notes = cc.combine(artifacts, tree, cc.host_version())
    found = cc.report(root, arcs, tree)
    found["notes"] = notes
    return found


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "ci@example.invalid")
    git(tmp_path, "config", "user.name", "CI")
    (tmp_path / ".gitignore").write_text(".local/\nstore/\n")
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    return tmp_path


def test_test_file_evidence_is_deduplicated_superseded_and_dropped_when_stale(
    repo: Path,
) -> None:
    tree = write(
        repo,
        {
            f"{cc.SOURCE}/__init__.py": "",
            MODULE: CODE,
            f"{cc.SOURCE}/unused.py": "VALUE = 1\n",
            "tests/test_a.py": "from football.m import f\n\ndef test_a():\n    assert f(1) == 1\n",
            "tests/test_b.py": "from football.m import g\n\ndef test_b():\n    assert g() == 3\n",
            cc.SCHEMA + "/1.sql": "select 1;\n",
        },
    )
    full = measure(repo, "python", ["tests"], tree, "2026-12-06T00:00:00+00:00")
    first = covered(repo, [full], tree)
    assert first["files"][MODULE]["missing_lines"] == [4]
    # Never-imported source counts as uncovered, so missing evidence cannot pass.
    assert first["files"][f"{cc.SOURCE}/unused.py"]["executed_lines"] == []
    # Overlapping runs of the same tests count once.
    again = measure(repo, "python", ["tests"], tree, "2026-12-06T00:01:00+00:00")
    assert covered(repo, [full, again], tree)["totals"] == first["totals"]

    # test_b changed: its earlier evidence is stale until it reruns.
    tree = write(
        repo,
        {"tests/test_b.py": "from football.m import f\n\ndef test_b():\n    assert f(0) == 2\n"},
    )
    stale = covered(repo, [full], tree)
    assert stale["files"][MODULE]["missing_lines"] == [4, 8]
    rerun = measure(repo, "python", ["tests/test_b.py"], tree, "2026-12-06T01:00:00+00:00")
    current = covered(repo, [full, rerun], tree)
    assert current["files"][MODULE]["missing_lines"] == [8]  # g lost its test

    # Deleted tests stop counting; changed source drops all earlier execution of it.
    tree = write(repo, {"tests/test_a.py": None})
    assert covered(repo, [full, rerun], tree)["files"][MODULE]["missing_lines"] == [3, 8]
    tree = write(repo, {MODULE: CODE + "\n\ndef h():\n    return 4\n"})
    assert covered(repo, [full, rerun], tree)["files"][MODULE]["executed_lines"] == []


def test_incompatible_missing_or_altered_evidence_never_counts(repo: Path) -> None:
    tree = write(
        repo,
        {
            f"{cc.SOURCE}/__init__.py": "",
            MODULE: CODE,
            "tests/test_a.py": "from football.m import g\n\ndef test_a():\n    assert g() == 3\n",
            "uv.lock": "one\n",
            cc.SCHEMA + "/1.sql": "select 1;\n",
        },
    )
    unit = measure(repo, "python", ["tests"], tree, "2026-12-06T00:00:00+00:00")
    shard = measure(repo, "integration-core", ["tests"], tree, "2026-12-06T00:00:00+00:00")
    artifacts = [cc.load(repo / "store", unit), cc.load(repo / "store", shard)]
    assert cc.combine(artifacts, tree, "0.0")[2] == [
        "python: coverage " + artifacts[0]["coverage"] + " is not 0.0",
        "integration-core: coverage " + artifacts[1]["coverage"] + " is not 0.0",
    ]
    # A schema change retires integration evidence only; a lock change retires both.
    migrated = write(repo, {cc.SCHEMA + "/2.sql": "select 2;\n"})
    arcs, _, notes = cc.combine(artifacts, migrated, cc.host_version())
    assert [note.split(":")[0] for note in notes] == ["integration-core"] and arcs
    locked = write(repo, {"uv.lock": "two\n"})
    arcs, _, notes = cc.combine(artifacts, locked, cc.host_version())
    assert len(notes) == 2 and arcs == {}
    path = repo / "store" / f"{unit}.json.gz"
    path.write_bytes(path.read_bytes() + b"x")
    with pytest.raises(cc.Incompatible, match="altered"):
        cc.load(repo / "store", unit)
    with pytest.raises(cc.Incompatible, match="missing"):
        cc.load(repo / "store", "0" * 64)
    assert not cc.verified(repo / "store", [shard, unit])
    assert cc.verified(repo / "store", [shard])


def test_changed_statements_must_meet_the_floor(repo: Path) -> None:
    write(repo, {MODULE: CODE})
    base = git(repo, "rev-parse", "HEAD").strip()
    write(repo, {MODULE: CODE.replace("return 2", "return 20") + "\ndef h():\n    return 4\n"})
    changed = cc.changed_lines(lambda *args: git(repo, *args), base, "HEAD")
    assert changed == {MODULE: {4, 9, 10, 11}}
    report = {"files": {MODULE: {"executed_lines": [1, 2, 3, 4, 7, 10], "missing_lines": [8, 11]}}}
    assert cc.changed_shortfall(report, changed, 62) is None  # 2 of 3 statements
    report["files"][MODULE]["executed_lines"] = [1, 2, 3, 7]
    report["files"][MODULE]["missing_lines"] = [4, 8, 10, 11]
    problem = cc.changed_shortfall(report, changed, 62)
    assert problem is not None and problem.startswith("0.0% of 3 changed statements")
    assert cc.floor("[tool.coverage.report]\nfail_under = 62\n") == 62


def verdict_runner(root: Path, base: str, head: str, full: bool) -> Any:
    from scripts import pr_local_ci

    state = root / "state"
    state.mkdir(mode=0o700, exist_ok=True)
    (state / "config.json").write_text(
        f'{{"workspace": "{root}", "path": "/usr/bin:/bin", "protected_ports": []}}'
    )
    key = state / "evidence.key"
    if not key.exists():
        key.write_text(os.urandom(32).hex())
        key.chmod(0o600)
    runner = pr_local_ci.Runner(state, root / ".git", base, head, full=full)
    runner.mirror = root / ".git"
    runner.store = root / "store"
    runner.blobs = cc.blobs(lambda *args: git(root, *args), head)
    return runner


def judge(runner: Any, root: Path, measured: dict[str, list[str] | None]) -> dict[str, Any]:
    runner.results = [
        {"name": name, "status": "success", **({} if found is None else {"coverage": found})}
        for name, found in measured.items()
    ]
    jobs = ["python", *(["storage"] if "integration-core" in measured else []), "coverage"]
    plan = {"plan": jobs, "python_tests": "all"}
    runner.coverage_verdict(root, runner.head, plan, root / "state" / "run")
    result: dict[str, Any] = runner.results[-1]
    return result


def test_verdicts_project_onto_the_main_baseline_and_fail_closed(repo: Path) -> None:
    from scripts import pr_local_ci

    tree = write(
        repo,
        {
            "pyproject.toml": "[tool.coverage.report]\nfail_under = 62\n",
            f"{cc.SOURCE}/__init__.py": "",
            MODULE: CODE,
            "tests/test_a.py": "from football.m import f\n\ndef test_a():\n    assert f(1) == 1\n",
            "tests/test_b.py": "from football.m import f, g\n\ndef test_b():\n"
            "    assert f(0) == 2 and g() == 3\n",
        },
    )
    main = git(repo, "rev-parse", "HEAD").strip()
    unit = measure(repo, "python", ["tests/test_a.py"], tree, "2026-12-06T00:00:00+00:00")
    shard = measure(
        repo, "integration-core", ["tests/test_b.py"], tree, "2026-12-06T00:00:01+00:00"
    )
    # A full run needs every measured job's coverage; missing evidence is a failure.
    runner = verdict_runner(repo, main, main, full=True)
    missing = judge(runner, repo, {"python": [unit], "integration-core": None})
    assert missing["failures"] == ["coverage incomplete: integration-core has no coverage evidence"]
    baseline = judge(runner, repo, {"python": [unit], "integration-core": [shard]})
    assert baseline["status"] == "success" and baseline["total"] == 100.0
    record = {
        "version": pr_local_ci.EVIDENCE_VERSION,
        "base": main,
        "head": main,
        "tree": git(repo, "rev-parse", f"{main}^{{tree}}").strip(),
        "status": "success",
        "host": os.uname().nodename,
        "config": pr_local_ci.config_digest(runner.state),
        "finished_at": "2026-12-06T00:00:02+00:00",
        "jobs": [baseline],
    }

    # A pull request without a baseline of main is unverified, never passing.
    write(repo, {MODULE: CODE + "\n\ndef h():\n    return 4\n"})
    head = git(repo, "rev-parse", "HEAD").strip()
    pr = verdict_runner(repo, main, head, full=False)
    unverified = judge(pr, repo, {"python": [], "integration-core": None})
    assert unverified["status"] == "failure"
    assert {
        "coverage incomplete: integration-core has no coverage evidence",
        "coverage incomplete: no coverage baseline of main",
        "coverage incomplete: python has no coverage evidence",
    } <= set(unverified["failures"])
    pr_local_ci.write_evidence(runner.state, record)
    # Only the unit tests reran; the shard's baseline evidence for the changed module is
    # stale, so its branch is no longer credited: a regression, and h() is untested.
    rerun = measure(repo, "python", ["tests/test_a.py"], pr.blobs, "2026-12-06T01:00:00+00:00")
    pr = verdict_runner(repo, main, head, full=False)
    found = judge(pr, repo, {"python": [rerun]})
    assert found["failures"] == [
        "coverage of changed lines below floor",
        "coverage regression against the main baseline",
        "coverage total below floor",
    ]
    # Rerunning the affected shard tests and testing h() restores it.
    write(
        repo,
        {"tests/test_c.py": "from football.m import h\n\ndef test_c():\n    assert h() == 4\n"},
    )
    head = git(repo, "rev-parse", "HEAD").strip()
    pr = verdict_runner(repo, main, head, full=False)
    rerun = measure(
        repo,
        "python",
        ["tests/test_a.py", "tests/test_c.py"],
        pr.blobs,
        "2026-12-06T02:00:00+00:00",
    )
    again = measure(
        repo, "integration-core", ["tests/test_b.py"], pr.blobs, "2026-12-06T02:00:01+00:00"
    )
    found = judge(pr, repo, {"python": [rerun], "integration-core": [again]})
    assert found["status"] == "success" and found["total"] == 100.0, found

    # Once merged, its verdict is main's baseline: the next pull request, which touches
    # no measured code, needs no new full run. Superseded artifacts are not carried.
    assert set(found["coverage"]) == {rerun, again}
    merged = {"base": main, "head": head, "jobs": [found]}
    merged["tree"] = git(repo, "rev-parse", f"{head}^{{tree}}").strip()
    pr_local_ci.write_evidence(runner.state, record | merged)
    write(repo, {"tests/test_d.py": "def test_d():\n    pass\n"})
    later = git(repo, "rev-parse", "HEAD").strip()
    following = verdict_runner(repo, head, later, full=False)
    empty = measure(repo, "python", ["tests/test_d.py"], following.blobs, "2026-12-06T03:00:00")
    assert judge(following, repo, {"python": [empty]})["status"] == "success"
