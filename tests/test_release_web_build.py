"""The persistent Next.js release build directory (issue #465).

A fake ``pnpm`` stands in for Next.js: it writes the BUILD_ID it was given,
adds to a webpack cache and logs whether that cache existed, so these tests
check what the script controls: exact-commit sources, cache invalidation,
retry from a cold cache, and what reaches the release.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/release_web_build.sh"

FAKE_PNPM = """#!/bin/sh
set -eu
case "$1" in
--version) echo 10.19.0 ;;
install)
    mkdir -p node_modules
    touch node_modules/.modules.yaml
    echo install >> "$FAKE_LOG"
    ;;
build)
    if [ -d .next/cache/webpack ]; then echo "build warm" >> "$FAKE_LOG"
    else echo "build cold" >> "$FAKE_LOG"; fi
    if [ -n "${FAIL_WARM:-}" ] && [ -d .next/cache/webpack ]; then exit 1; fi
    if [ -n "${FAIL_ALWAYS:-}" ]; then exit 1; fi
    test ! -e .next/cache/fetch-cache
    mkdir -p .next/cache/webpack .next/cache/swc .next/server
    echo "$NEXT_PUBLIC_MATCHFORGE_BUILD_SHA" > .next/BUILD_ID
    echo "$NEXT_PUBLIC_MATCHFORGE_BUILD_SHA" > .next/server/page.js
    cat components/page.tsx >> .next/server/page.js
    keys=.next/cache/.previewinfo
    test -e "$keys" || echo "key $NEXT_PUBLIC_MATCHFORGE_BUILD_SHA" > "$keys"
    echo data > .next/cache/fetch-cache
    date >> .next/cache/webpack/pack
    ;;
esac
"""


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


class Setup:
    def __init__(self, tmp_path: Path) -> None:
        self.source = tmp_path / "source"
        self.build = tmp_path / "cache/web-build"
        self.log = tmp_path / "fake.log"
        self.status = tmp_path / "status"
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (bin_dir / "pnpm").write_text(FAKE_PNPM)
        (bin_dir / "node").write_text("#!/bin/sh\necho v24.0.0\n")
        for tool in ("pnpm", "node"):
            (bin_dir / tool).chmod(0o755)
        self.env = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "FAKE_LOG": str(self.log),
            "MATCHFORGE_WEB_BUILD_STATUS": str(self.status),
        }
        web = self.source / "web"
        (web / "components").mkdir(parents=True)
        git(self.source.parent, "init", "-q", str(self.source))
        git(self.source, "config", "user.email", "test@example.invalid")
        git(self.source, "config", "user.name", "test")
        for name, text in {
            "package.json": "{}\n",
            "pnpm-lock.yaml": "lockfileVersion: 9\n",
            "tsconfig.json": "{}\n",
            "next.config.ts": "export default {};\n",
            "components/page.tsx": "one\n",
        }.items():
            (web / name).write_text(text)
        (self.source / "README.md").write_text("root\n")
        (self.source / "go").mkdir()
        (self.source / "go/main.go").write_text("package main\n")

    def commit(self, files: dict[str, str] | None = None) -> str:
        for name, text in (files or {}).items():
            (self.source / name).write_text(text)
        git(self.source, "add", "-A")
        git(self.source, "commit", "-q", "--allow-empty", "-m", "change")
        return git(self.source, "rev-parse", "HEAD")

    def run(self, commit: str, target: Path, **env: str) -> subprocess.CompletedProcess[str]:
        self.log.write_text("")
        return subprocess.run(
            [str(SCRIPT), commit, str(self.source), str(self.build), str(target)],
            env={**self.env, **env},
            capture_output=True,
            text=True,
            check=False,
        )

    def builds(self) -> list[str]:
        return [line for line in self.log.read_text().splitlines() if line.startswith("build")]


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    if shutil.which("rsync") is None:
        pytest.skip("rsync is required by the release web build")
    return Setup(tmp_path)


def test_cold_then_warm_build_compiles_each_exact_commit(setup: Setup, tmp_path: Path) -> None:
    first = setup.commit()
    result = setup.run(first, tmp_path / "r1/web")
    assert result.returncode == 0, result.stderr
    assert setup.status.read_text() == "COLD\n"
    assert setup.builds() == ["build cold"]
    release = tmp_path / "r1/web/.next"
    assert (release / "BUILD_ID").read_text() == f"{first}\n"
    # Compiler caches stay in the build directory; build keys go with the release.
    assert not (release / "cache/webpack").exists() and not (release / "cache/swc").exists()
    assert not (release / "cache/matchforge-cache-key").exists()
    assert not (release / "cache/matchforge-pnpm-lock-hash").exists()
    assert (release / "cache/.previewinfo").exists()
    assert "install" in setup.log.read_text().splitlines()
    # Only web/ (and top-level files) are checked out to build.
    assert not (setup.build / "go").exists()

    second = setup.commit({"web/components/page.tsx": "two\n"})
    result = setup.run(second, tmp_path / "r2/web")
    assert result.returncode == 0, result.stderr
    assert setup.status.read_text() == "WARM\n"
    assert setup.builds() == ["build warm"]
    # Warm build with unchanged lockfile skips redundant pnpm install.
    assert "install" not in setup.log.read_text().splitlines()
    page = (tmp_path / "r2/web/.next/server/page.js").read_text()
    assert page == f"{second}\ntwo\n"
    # The earlier release is untouched; fetched data never carries across releases.
    assert (tmp_path / "r1/web/.next/BUILD_ID").read_text() == f"{first}\n"
    assert (setup.build / "web/.next/cache/fetch-cache").read_text() == "data\n"
    # Next.js keeps its preview and server-action keys with its cache.
    assert (tmp_path / "r2/web/.next/cache/.previewinfo").read_text() == f"key {first}\n"
    assert (setup.build / "web/.next/cache/webpack/pack").read_text().count("\n") == 2


def test_local_changes_in_the_build_directory_never_reach_a_release(
    setup: Setup, tmp_path: Path
) -> None:
    commit = setup.commit()
    assert setup.run(commit, tmp_path / "r1/web").returncode == 0
    (setup.build / "web/components/page.tsx").write_text("tampered\n")
    (setup.build / "web/components/extra.tsx").write_text("stray\n")
    assert setup.run(commit, tmp_path / "r2/web").returncode == 0
    assert (tmp_path / "r2/web/.next/server/page.js").read_text() == f"{commit}\none\n"
    assert not (setup.build / "web/components/extra.tsx").exists()


@pytest.mark.parametrize(
    ("change", "env"),
    [
        ({"web/pnpm-lock.yaml": "lockfileVersion: 9\n# upgraded\n"}, {}),
        ({"web/next.config.ts": "export default { reactStrictMode: true };\n"}, {}),
        ({"web/package.json": '{"name": "web"}\n'}, {}),
        ({}, {"MATCHFORGE_BUILD_FINGERPRINT": "changed"}),
    ],
)
def test_dependency_config_or_build_variable_change_starts_cold(
    setup: Setup, tmp_path: Path, change: dict[str, str], env: dict[str, str]
) -> None:
    assert setup.run(setup.commit(), tmp_path / "r1/web").returncode == 0
    second = setup.commit(change)
    result = setup.run(second, tmp_path / "r2/web", **env)
    assert result.returncode == 0, result.stderr
    assert setup.status.read_text() == "COLD\n"
    assert setup.builds() == ["build cold"]
    assert (setup.build / "web/.next/cache/webpack/pack").read_text().count("\n") == 1


def test_failed_warm_build_is_retried_once_from_an_empty_cache(
    setup: Setup, tmp_path: Path
) -> None:
    assert setup.run(setup.commit(), tmp_path / "r1/web").returncode == 0
    second = setup.commit({"web/components/page.tsx": "two\n"})
    result = setup.run(second, tmp_path / "r2/web", FAIL_WARM="1")
    assert result.returncode == 0, result.stderr
    assert setup.builds() == ["build warm", "build cold"]
    assert setup.status.read_text() == "RESET\n"
    assert (tmp_path / "r2/web/.next/BUILD_ID").read_text() == f"{second}\n"


def test_broken_commit_fails_without_touching_the_release(setup: Setup, tmp_path: Path) -> None:
    assert setup.run(setup.commit(), tmp_path / "r1/web").returncode == 0
    second = setup.commit({"web/components/page.tsx": "broken\n"})
    setup.status.unlink()
    result = setup.run(second, tmp_path / "r2/web", FAIL_ALWAYS="1")
    assert result.returncode != 0
    assert setup.builds() == ["build warm", "build cold"]
    assert not (tmp_path / "r2").exists()
    assert not setup.status.exists()
    # A cold failure is not retried.
    result = setup.run(second, tmp_path / "r2/web", FAIL_ALWAYS="1")
    assert result.returncode != 0 and setup.builds() == ["build cold"]
