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
FAKE_UV = """#!/bin/sh
set -eu
case "${1:-}" in
--version) echo "uv 0.9.0" ;;
python)
    if [ "${2:-}" = "find" ]; then
        echo "/usr/bin/python3"
    fi
    ;;
sync)
    if [ -n "${FAKE_UV_LOG:-}" ]; then
        echo "sync $*" >> "$FAKE_UV_LOG"
    fi
    if [ -n "${FAKE_UV_WATCH:-}" ]; then
        # Whether the environment being replaced still exists while uv builds.
        if [ -e "$FAKE_UV_WATCH" ]; then echo present; else echo absent; fi \
            >> "$FAKE_UV_WATCH.during-sync"
    fi
    venv="${UV_PROJECT_ENVIRONMENT:-.venv}"
    mkdir -p "$venv/bin" "$venv/lib/python3.13/site-packages"
    printf 'home = /usr/bin\\ninclude-system-site-packages = false\\nversion = 3.13.14\\n' \\
        > "$venv/pyvenv.cfg"
    printf '#!/bin/sh\\nexit 0\\n' > "$venv/bin/python"
    chmod +x "$venv/bin/python"
    ;;
*)
    sleep 1
    ;;
esac
"""
FAKE_PNPM = """#!/bin/sh
case "$1" in
--version)
    if [ "$(basename "$PWD")" != "web" ]; then
        echo "ERROR This project is configured to use yarn" >&2
        exit 1
    fi
    echo 10.19.0
    ;;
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


def test_python_env_artifact_reused_invalidated_and_recovered(tmp_path: Path, source: Path) -> None:
    (source / "pyproject.toml").write_text('[project]\nname = "mf"\nversion = "0.1.0"\n')
    (source / "uv.lock").write_text("version = 1\n")
    git(source, "add", "pyproject.toml", "uv.lock")
    git(source, "commit", "-q", "-m", "add python lock")
    uv_log = tmp_path / "uv.log"

    first_res = prepare(
        tmp_path,
        source,
        MATCHFORGE_PREPARE_PARALLEL_MIN_MB="0",
        FAKE_UV_LOG=str(uv_log),
    )
    assert first_res.returncode == 0, first_res.stdout + first_res.stderr
    first_commit = git(source, "rev-parse", "HEAD")
    first_rel = tmp_path / "releases" / first_commit
    assert (first_rel / ".venv").is_symlink()
    env_target = (first_rel / ".venv").resolve()
    assert env_target.is_relative_to(tmp_path / "releases/.artifacts/python-env")
    assert (env_target / "lib/python3.13/site-packages/_matchforge_release.pth").is_file()
    assert len(uv_log.read_text().splitlines()) == 1

    # Second release with unchanged uv.lock reuses the shared python-env without uv sync.
    (source / "worker.py").write_text("X = 1\n")
    git(source, "add", "worker.py")
    git(source, "commit", "-q", "-m", "py code")
    second_commit = git(source, "rev-parse", "HEAD")
    second_res = prepare(
        tmp_path,
        source,
        MATCHFORGE_PREPARE_PARALLEL_MIN_MB="0",
        MATCHFORGE_REUSE_RELEASE=str(first_rel),
        MATCHFORGE_AFFECTED_COMPONENTS="python_code",
        FAKE_UV_LOG=str(uv_log),
    )
    assert second_res.returncode == 0, second_res.stdout + second_res.stderr
    second_rel = tmp_path / "releases" / second_commit
    assert (second_rel / ".venv").resolve() == env_target
    assert len(uv_log.read_text().splitlines()) == 1
    reused = dict(
        line.split("\t", 1)
        for line in (second_rel / ".build/reused-artifacts.tsv").read_text().splitlines()
    )
    assert reused["python_env"] == "REUSED"

    # Corrupting python-env artifact forces clean rebuild.
    (env_target / "bin/python").unlink()
    (source / "worker.py").write_text("X = 2\n")
    git(source, "add", "worker.py")
    git(source, "commit", "-q", "-m", "recover corrupt venv")
    recovered_commit = git(source, "rev-parse", "HEAD")
    recovered_res = prepare(
        tmp_path,
        source,
        MATCHFORGE_PREPARE_PARALLEL_MIN_MB="0",
        MATCHFORGE_REUSE_RELEASE=str(second_rel),
        MATCHFORGE_AFFECTED_COMPONENTS="python_code",
        FAKE_UV_LOG=str(uv_log),
    )
    assert recovered_res.returncode == 0, recovered_res.stdout + recovered_res.stderr
    assert ((tmp_path / "releases" / recovered_commit / ".venv").resolve() / "bin/python").is_file()
    assert len(uv_log.read_text().splitlines()) == 2

    # Updating uv.lock invalidates the key and builds a new python-env artifact.
    (source / "uv.lock").write_text("version = 2\n")
    git(source, "add", "uv.lock")
    git(source, "commit", "-q", "-m", "bump uv lock")
    bumped_commit = git(source, "rev-parse", "HEAD")
    bumped_res = prepare(
        tmp_path,
        source,
        MATCHFORGE_PREPARE_PARALLEL_MIN_MB="0",
        MATCHFORGE_REUSE_RELEASE=str(tmp_path / "releases" / recovered_commit),
        MATCHFORGE_AFFECTED_COMPONENTS="python_deps,python_code",
        FAKE_UV_LOG=str(uv_log),
    )
    assert bumped_res.returncode == 0, bumped_res.stdout + bumped_res.stderr
    assert (tmp_path / "releases" / bumped_commit / ".venv").resolve() != env_target
    assert len(uv_log.read_text().splitlines()) == 3


def test_shared_python_env_isolates_per_release_code(tmp_path: Path) -> None:
    import sys

    shared_venv = tmp_path / "artifacts/python-env/key1"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(shared_venv)], check=True)
    site_dir = next(shared_venv.glob("lib/python*/site-packages"))
    pth_line = (
        "import os, pathlib, sys; "
        '_r = os.environ.get("FOOTBALL_PROJECT_ROOT") or os.environ.get("MATCHFORGE_REPO_ROOT") '
        "or str(pathlib.Path(sys.prefix).parent); "
        '_s = os.path.join(_r, "python", "football", "src"); '
        "(sys.path.insert(0, _s) if os.path.isdir(_s) and _s not in sys.path else None); "
        '(sys.path.insert(1, _r) if os.path.isdir(os.path.join(_r, "scripts")) '
        "and _r not in sys.path else None)"
    )
    (site_dir / "_matchforge_release.pth").write_text(pth_line + "\n")

    for name, marker in (("rel_a", "ALPHA"), ("rel_b", "BETA")):
        rel = tmp_path / "releases" / name
        (rel / "python/football/src/football").mkdir(parents=True)
        (rel / "scripts").mkdir(parents=True)
        (rel / "python/football/src/football/__init__.py").write_text(f'MARKER = "{marker}"\n')
        (rel / "scripts/__init__.py").write_text("")
        (rel / "scripts/tag.py").write_text(f'TAG = "{marker}"\n')
        (rel / ".venv").symlink_to(shared_venv)

    for name, marker in (("rel_a", "ALPHA"), ("rel_b", "BETA")):
        py = tmp_path / "releases" / name / ".venv/bin/python"
        out = subprocess.check_output(
            [
                str(py),
                "-c",
                "import football, scripts.tag; print(football.MARKER, scripts.tag.TAG)",
            ],
            cwd=str(tmp_path / "releases" / name),
            text=True,
        ).strip()
        assert out == f"{marker} {marker}"


def test_serial_next_build_stage_timing_excludes_prior_stages(tmp_path: Path, source: Path) -> None:
    # Make go_build sleep 2s while next_build is instant; in SERIAL mode next_build
    # duration must stay < 2s (not include go_build's 2s).
    (source / "Makefile").write_text(MAKEFILE.replace("@sleep 1", "@sleep 2"))
    git(source, "add", "Makefile")
    git(source, "commit", "-q", "-m", "slow go")
    res = prepare(tmp_path, source, MATCHFORGE_PREPARE_PARALLEL_MIN_MB="99999999")
    assert res.returncode == 0, res.stdout + res.stderr
    commit = git(source, "rev-parse", "HEAD")
    timing = stages(tmp_path / "releases" / commit)
    assert timing["go_build"] >= 2
    assert timing["next_build"] < 2


def _python_release(tmp_path: Path, source: Path, **env: str) -> Path:
    result = prepare(tmp_path, source, MATCHFORGE_PREPARE_PARALLEL_MIN_MB="0", **env)
    assert result.returncode == 0, result.stdout + result.stderr
    return tmp_path / "releases" / git(source, "rev-parse", "HEAD")


def _commit(source: Path, text: str) -> None:
    (source / "worker.py").write_text(text)
    git(source, "add", "-A")
    git(source, "commit", "-q", "-m", text)


@pytest.mark.parametrize("affected", ["", "python_deps,python_code"])
def test_a_full_build_reuses_the_live_python_env_of_the_same_key(
    tmp_path: Path, source: Path, affected: str
) -> None:
    """A full build (no reusable release) or a python_deps change that leaves the
    key alone used to delete the shared environment the serving release, its
    operation worker and detached jobs run from, then rebuild it: the worker failed
    with exit 126 (13 December 2026). The verified environment is reused instead."""
    (source / "pyproject.toml").write_text('[project]\nname = "mf"\nversion = "0.1.0"\n')
    (source / "uv.lock").write_text("version = 1\n")
    _commit(source, "X = 0\n")
    uv_log = tmp_path / "uv.log"
    live = (_python_release(tmp_path, source, FAKE_UV_LOG=str(uv_log)) / ".venv").resolve()
    marker = live / "in-use"
    marker.write_text("serving\n")
    _commit(source, "X = 1\n")
    env = {"MATCHFORGE_AFFECTED_COMPONENTS": affected} if affected else {}
    release = _python_release(tmp_path, source, FAKE_UV_LOG=str(uv_log), **env)
    assert (release / ".venv").resolve() == live
    assert marker.read_text() == "serving\n"
    assert len(uv_log.read_text().splitlines()) == 1


def test_a_broken_python_env_stays_until_its_replacement_is_built(
    tmp_path: Path, source: Path
) -> None:
    (source / "pyproject.toml").write_text('[project]\nname = "mf"\nversion = "0.1.0"\n')
    (source / "uv.lock").write_text("version = 1\n")
    _commit(source, "X = 0\n")
    live = (_python_release(tmp_path, source) / ".venv").resolve()
    (live / "bin/python").unlink()
    _commit(source, "X = 1\n")
    release = _python_release(tmp_path, source, FAKE_UV_WATCH=str(live))
    assert (live.parent / f"{live.name}.during-sync").read_text() == "present\n"
    assert (release / ".venv").resolve() == live
    assert (live / "bin/python").is_file()
    assert not list(live.parent.glob(".corrupt.*"))
