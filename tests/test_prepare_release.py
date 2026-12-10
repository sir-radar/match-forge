"""prepare_release.sh stage scheduling with a fake toolchain (#465).

The real script runs against a tiny repository whose Makefile, ``uv``, ``pnpm``
and ``node`` are stand-ins, so these tests check what the script controls:
parallel or serial stages by available memory, a failing stage failing the
build, and exact-commit artifacts, without a real Go or Next.js build.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

MAKEFILE = """\
build-go:
\t@test -z "$(FAIL_GO)"
\t@sleep 1
\t@mkdir -p .local/bin
\t@echo $(CODE_COMMIT_SHA) > .local/bin/football-api
\t@echo storage > .local/bin/matchforge-storage
web-install:
\t@mkdir -p web/node_modules
"""
FAKE_UV = "#!/bin/sh\nsleep 1\n"
FAKE_PNPM = """#!/bin/sh
case "$1" in
--version) echo 10.19.0 ;;
build) mkdir -p .next/cache/webpack && echo "$NEXT_PUBLIC_MATCHFORGE_BUILD_SHA" > .next/BUILD_ID ;;
esac
"""


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def source(tmp_path: Path) -> Path:
    if shutil.which("rsync") is None:
        pytest.skip("rsync is required by the release web build")
    repo = tmp_path / "source"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts/toolchain.sh").write_text("")
    (repo / "Makefile").write_text(MAKEFILE)
    web = repo / "web"
    web.mkdir()
    for name in ("package.json", "pnpm-lock.yaml", "tsconfig.json", "next.config.ts"):
        (web / name).write_text("{}\n")
    (web / ".gitignore").write_text("node_modules\n.next\n")
    git(tmp_path, "init", "-q", str(repo))
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "test")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    return repo


def prepare(tmp_path: Path, source: Path, **env: str) -> subprocess.CompletedProcess[str]:
    commit = git(source, "rev-parse", "HEAD")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, text in {"uv": FAKE_UV, "pnpm": FAKE_PNPM, "node": "#!/bin/sh\necho v24\n"}.items():
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    releases, workspace, tools = tmp_path / "releases", tmp_path / "workspace", tmp_path / "tools"
    for directory in (releases, workspace / ".local", tools):
        directory.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [str(ROOT / "scripts/prepare_release.sh"), commit, str(releases), str(workspace)],
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "MATCHFORGE_RELEASE_SOURCE": str(source),
            "MATCHFORGE_RELEASE_TOOLS": str(tools),
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )


def stages(release: Path) -> dict[str, int]:
    lines = (release / ".build/preparation.tsv").read_text().splitlines()
    return {name: int(seconds) for name, seconds in (line.split("\t") for line in lines)}


@pytest.mark.parametrize(("minimum", "mode"), [("0", "PARALLEL"), ("99999999", "SERIAL")])
def test_stages_run_in_parallel_unless_memory_is_short(
    tmp_path: Path, source: Path, minimum: str, mode: str
) -> None:
    result = prepare(tmp_path, source, MATCHFORGE_PREPARE_PARALLEL_MIN_MB=minimum)
    assert result.returncode == 0, result.stdout + result.stderr
    commit = git(source, "rev-parse", "HEAD")
    release = tmp_path / "releases" / commit
    assert (release / ".build/preparation-mode").read_text().split()[0] == mode
    assert (release / ".build/bin/football-api").read_text() == f"{commit}\n"
    assert (release / "web/.next/BUILD_ID").read_text() == f"{commit}\n"
    assert (release / ".build/web-build-cache").read_text() == "COLD\n"
    assert (
        subprocess.run(
            ["shasum", "-a", "256", "-c", ".build/sha256"], cwd=release, capture_output=True
        ).returncode
        == 0
    )
    timing = stages(release)
    assert {"python_environment", "go_build", "web_runtime_dependencies", "next_build"} <= set(
        timing
    )
    # Every stage's output reaches the build log, including the background ones.
    assert f"Preparation stages: {mode}" in result.stdout


def test_a_failed_background_stage_fails_the_build(tmp_path: Path, source: Path) -> None:
    result = prepare(tmp_path, source, MATCHFORGE_PREPARE_PARALLEL_MIN_MB="0", FAIL_GO="1")
    assert result.returncode != 0
    commit = git(source, "rev-parse", "HEAD")
    assert not (tmp_path / "releases" / commit / ".build/sha256").exists()


def test_incremental_prepare_reuses_unaffected_go_and_web_artifacts(
    tmp_path: Path, source: Path
) -> None:
    first_result = prepare(tmp_path, source, MATCHFORGE_PREPARE_PARALLEL_MIN_MB="0")
    assert first_result.returncode == 0, first_result.stdout + first_result.stderr
    first_commit = git(source, "rev-parse", "HEAD")
    first_release = tmp_path / "releases" / first_commit

    (source / "README.md").write_text("docs change\n")
    git(source, "add", "README.md")
    git(source, "commit", "-q", "-m", "docs")
    second_commit = git(source, "rev-parse", "HEAD")

    second_result = prepare(
        tmp_path,
        source,
        MATCHFORGE_PREPARE_PARALLEL_MIN_MB="0",
        MATCHFORGE_REUSE_RELEASE=str(first_release),
        MATCHFORGE_AFFECTED_COMPONENTS="none",
        FAIL_GO="1",
    )
    assert second_result.returncode == 0, second_result.stdout + second_result.stderr
    second_release = tmp_path / "releases" / second_commit
    assert (second_release / ".build/web-build-cache").read_text() == "REUSED\n"
    assert (second_release / ".build/reused-web-sha").read_text().strip() == first_commit
    assert (second_release / ".build/reused-go-sha").read_text().strip() == first_commit
    reused = dict(
        line.split("\t", 1)
        for line in (second_release / ".build/reused-artifacts.tsv").read_text().splitlines()
    )
    assert reused["go_bins"] == "REUSED"
    assert reused["web_build"] == "REUSED"
    assert reused["web_deps"] == "REUSED"
    assert (
        subprocess.run(
            ["shasum", "-a", "256", "-c", ".build/sha256"], cwd=second_release, capture_output=True
        ).returncode
        == 0
    )


def test_incremental_prepare_symlinks_web_artifacts_and_stays_parallel_under_low_memory(
    tmp_path: Path, source: Path
) -> None:
    first_result = prepare(tmp_path, source, MATCHFORGE_PREPARE_PARALLEL_MIN_MB="0")
    assert first_result.returncode == 0, first_result.stdout + first_result.stderr
    first_commit = git(source, "rev-parse", "HEAD")
    first_release = tmp_path / "releases" / first_commit
    artifacts_root = tmp_path / "releases" / ".artifacts"
    assert (first_release / "web/node_modules").is_symlink()
    assert (first_release / "web/.next").is_symlink()
    assert (first_release / "web/node_modules").resolve().is_relative_to(artifacts_root)
    assert (first_release / "web/.next").resolve().is_relative_to(artifacts_root)

    (source / "worker.py").write_text("VALUE = 1\n")
    git(source, "add", "worker.py")
    git(source, "commit", "-q", "-m", "python only")
    second_commit = git(source, "rev-parse", "HEAD")

    second_result = prepare(
        tmp_path,
        source,
        MATCHFORGE_PREPARE_PARALLEL_MIN_MB="99999999",
        MATCHFORGE_REUSE_RELEASE=str(first_release),
        MATCHFORGE_AFFECTED_COMPONENTS="python_code",
        FAIL_GO="1",
    )
    assert second_result.returncode == 0, second_result.stdout + second_result.stderr
    second_release = tmp_path / "releases" / second_commit
    assert (second_release / ".build/preparation-mode").read_text().split()[0] == "PARALLEL"
    assert (second_release / "web/node_modules").is_symlink()
    assert (second_release / "web/.next").is_symlink()
    assert (second_release / "web/node_modules").resolve() == (
        first_release / "web/node_modules"
    ).resolve()
    assert (second_release / "web/.next").resolve() == (first_release / "web/.next").resolve()
    reused = dict(
        line.split("\t", 1)
        for line in (second_release / ".build/reused-artifacts.tsv").read_text().splitlines()
    )
    assert reused == {
        "python_env": "REUSED",
        "go_bins": "REUSED",
        "web_deps": "REUSED",
        "web_build": "REUSED",
    }
    assert (
        subprocess.run(
            ["shasum", "-a", "256", "-c", ".build/sha256"], cwd=second_release, capture_output=True
        ).returncode
        == 0
    )


def test_shared_checkout_and_live_stage_logging(tmp_path: Path, source: Path) -> None:
    result = prepare(tmp_path, source, MATCHFORGE_PREPARE_PARALLEL_MIN_MB="0")
    assert result.returncode == 0, result.stdout + result.stderr
    commit = git(source, "rev-parse", "HEAD")
    release = tmp_path / "releases" / commit

    assert (release / ".git/objects/info/alternates").is_file()
    assert git(release, "rev-parse", "HEAD") == commit
    assert git(release, "status", "--porcelain") == ""

    for expected in (
        "stage=checkout status=FINISHED",
        "stage=python_environment status=STARTED",
        "stage=python_environment status=FINISHED",
        "stage=go_build status=STARTED",
        "stage=go_build status=FINISHED",
        "stage=next_build status=STARTED",
        "stage=next_build status=FINISHED",
    ):
        assert expected in result.stdout

    # Failing stage emits a live FAILED event with exit code.
    (source / "README.md").write_text("fail stage\n")
    git(source, "add", "README.md")
    git(source, "commit", "-q", "-m", "fail stage")
    failed = prepare(tmp_path, source, MATCHFORGE_PREPARE_PARALLEL_MIN_MB="0", FAIL_GO="1")
    assert failed.returncode != 0
    assert "stage=go_build status=FAILED exit=" in failed.stdout


def test_memory_mode_allows_parallel_go_when_web_is_reused(tmp_path: Path, source: Path) -> None:
    first_result = prepare(tmp_path, source, MATCHFORGE_PREPARE_PARALLEL_MIN_MB="0")
    assert first_result.returncode == 0, first_result.stdout + first_result.stderr
    first_release = tmp_path / "releases" / git(source, "rev-parse", "HEAD")

    (source / "main.go").write_text("package main\n")
    git(source, "add", "main.go")
    git(source, "commit", "-q", "-m", "go change")
    go_commit = git(source, "rev-parse", "HEAD")

    # High web threshold (99999999) does not force SERIAL for go-only when light threshold is met.
    parallel_go = prepare(
        tmp_path,
        source,
        MATCHFORGE_PREPARE_PARALLEL_MIN_MB="99999999",
        MATCHFORGE_PREPARE_LIGHT_PARALLEL_MIN_MB="0",
        MATCHFORGE_REUSE_RELEASE=str(first_release),
        MATCHFORGE_AFFECTED_COMPONENTS="go",
    )
    assert parallel_go.returncode == 0, parallel_go.stdout + parallel_go.stderr
    assert (tmp_path / "releases" / go_commit / ".build/preparation-mode").read_text().split()[
        0
    ] == "PARALLEL"

    # Memory safeguard still forces SERIAL for go-only if below light threshold.
    (source / "main.go").write_text("package main\n// v2\n")
    git(source, "add", "main.go")
    git(source, "commit", "-q", "-m", "go change 2")
    serial_go_commit = git(source, "rev-parse", "HEAD")
    serial_go = prepare(
        tmp_path,
        source,
        MATCHFORGE_PREPARE_PARALLEL_MIN_MB="99999999",
        MATCHFORGE_PREPARE_LIGHT_PARALLEL_MIN_MB="99999999",
        MATCHFORGE_REUSE_RELEASE=str(first_release),
        MATCHFORGE_AFFECTED_COMPONENTS="go",
    )
    assert serial_go.returncode == 0, serial_go.stdout + serial_go.stderr
    assert (
        tmp_path / "releases" / serial_go_commit / ".build/preparation-mode"
    ).read_text().split()[0] == "SERIAL"


def test_artifact_integrity_fingerprint_and_corruption_rejection(
    tmp_path: Path, source: Path
) -> None:
    first_result = prepare(
        tmp_path,
        source,
        MATCHFORGE_PREPARE_PARALLEL_MIN_MB="0",
        MATCHFORGE_BUILD_FINGERPRINT="fp-v1",
    )
    assert first_result.returncode == 0, first_result.stdout + first_result.stderr
    first_commit = git(source, "rev-parse", "HEAD")
    first_release = tmp_path / "releases" / first_commit
    first_web_target = (first_release / "web/.next").resolve()

    # Different build fingerprint must not reuse the incompatible web-build artifact.
    (source / "worker.py").write_text("VALUE = 2\n")
    git(source, "add", "worker.py")
    git(source, "commit", "-q", "-m", "fp change")
    fp_commit = git(source, "rev-parse", "HEAD")
    fp_result = prepare(
        tmp_path,
        source,
        MATCHFORGE_PREPARE_PARALLEL_MIN_MB="0",
        MATCHFORGE_BUILD_FINGERPRINT="fp-v2",
        MATCHFORGE_REUSE_RELEASE=str(first_release),
        MATCHFORGE_AFFECTED_COMPONENTS="python_code",
    )
    assert fp_result.returncode == 0, fp_result.stdout + fp_result.stderr
    fp_release = tmp_path / "releases" / fp_commit
    assert (fp_release / "web/.next").resolve() != first_web_target
    assert (fp_release / "web/.next/BUILD_ID").read_text() == f"{fp_commit}\n"

    # Corrupting metadata on a shared artifact forces clean rebuild instead of reusing it.
    (first_web_target / ".matchforge-artifact.meta").write_text("version=1\ncomplete=0\n")
    (source / "worker.py").write_text("VALUE = 3\n")
    git(source, "add", "worker.py")
    git(source, "commit", "-q", "-m", "corrupt check")
    rebuilt_commit = git(source, "rev-parse", "HEAD")
    rebuilt_result = prepare(
        tmp_path,
        source,
        MATCHFORGE_PREPARE_PARALLEL_MIN_MB="0",
        MATCHFORGE_BUILD_FINGERPRINT="fp-v1",
        MATCHFORGE_REUSE_RELEASE=str(first_release),
        MATCHFORGE_AFFECTED_COMPONENTS="python_code",
    )
    assert rebuilt_result.returncode == 0, rebuilt_result.stdout + rebuilt_result.stderr
    rebuilt_release = tmp_path / "releases" / rebuilt_commit
    assert (rebuilt_release / "web/.next/BUILD_ID").read_text() == f"{rebuilt_commit}\n"
    assert "status=REUSE_REJECTED" in rebuilt_result.stdout


def test_interrupted_staging_and_concurrent_prepare_do_not_corrupt_artifacts(
    tmp_path: Path, source: Path
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    first_result = prepare(tmp_path, source, MATCHFORGE_PREPARE_PARALLEL_MIN_MB="0")
    assert first_result.returncode == 0, first_result.stdout + first_result.stderr
    first_commit = git(source, "rev-parse", "HEAD")
    first_release = tmp_path / "releases" / first_commit

    # Leave an abandoned staging directory in .artifacts before concurrent prepares.
    stale_staging = tmp_path / "releases/.artifacts/web-deps/.staging.999999.abandoned"
    stale_staging.mkdir(parents=True)
    (stale_staging / "partial").write_text("incomplete")

    (source / "a.py").write_text("A = 1\n")
    git(source, "add", "a.py")
    git(source, "commit", "-q", "-m", "commit a")
    commit_a = git(source, "rev-parse", "HEAD")

    (source / "b.py").write_text("B = 1\n")
    git(source, "add", "b.py")
    git(source, "commit", "-q", "-m", "commit b")
    commit_b = git(source, "rev-parse", "HEAD")

    def run_commit(target_commit: str) -> subprocess.CompletedProcess[str]:
        bin_dir = tmp_path / "bin"
        return subprocess.run(
            [
                str(ROOT / "scripts/prepare_release.sh"),
                target_commit,
                str(tmp_path / "releases"),
                str(tmp_path / "workspace"),
            ],
            env={
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "HOME": str(tmp_path),
                "MATCHFORGE_RELEASE_SOURCE": str(source),
                "MATCHFORGE_RELEASE_TOOLS": str(tmp_path / "tools"),
                "MATCHFORGE_PREPARE_PARALLEL_MIN_MB": "0",
                "MATCHFORGE_REUSE_RELEASE": str(first_release),
                "MATCHFORGE_AFFECTED_COMPONENTS": "python_code",
            },
            capture_output=True,
            text=True,
            check=False,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        res_a, res_b = list(pool.map(run_commit, (commit_a, commit_b)))

    assert res_a.returncode == 0, res_a.stdout + res_a.stderr
    assert res_b.returncode == 0, res_b.stdout + res_b.stderr
    rel_a = tmp_path / "releases" / commit_a
    rel_b = tmp_path / "releases" / commit_b
    assert (rel_a / "web/node_modules").resolve() == (rel_b / "web/node_modules").resolve()
    assert ((rel_a / "web/node_modules").resolve() / ".matchforge-artifact.meta").is_file()
