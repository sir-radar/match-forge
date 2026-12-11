"""Integration preflight (#910): a selection that launches the API or a browser does
not start without a current API binary and Playwright."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "integration-preflight.sh"


def _run(root: Path, *tests: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SCRIPT), *tests],
        cwd=root,
        env={**os.environ, "FOOTBALL_PROJECT_ROOT": str(root)},
        capture_output=True,
        text=True,
        check=False,
    )


def _project(root: Path) -> None:
    (root / "go").mkdir()
    (root / "go" / "main.go").write_text("package main\n")
    (root / "tests").mkdir()
    (root / "tests" / "test_api.py").write_text('binary = ".local/bin/football-api"\n')
    (root / "tests" / "test_page.py").write_text('cmd = ["pnpm", "exec", "playwright"]\n')
    (root / "tests" / "test_plain.py").write_text("x = 1\n")


def _binary(root: Path, *, older_than_sources: bool = False) -> None:
    binary = root / ".local" / "bin" / "football-api"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    source = root / "go" / "main.go"
    stamp = source.stat().st_mtime
    os.utime(binary, (stamp - 60, stamp - 60) if older_than_sources else (stamp + 60, stamp + 60))


def test_plain_selection_needs_nothing(tmp_path: Path) -> None:
    _project(tmp_path)
    assert _run(tmp_path, "tests/test_plain.py").returncode == 0


def test_api_selection_refuses_a_missing_or_stale_binary(tmp_path: Path) -> None:
    _project(tmp_path)
    missing = _run(tmp_path, "tests/test_plain.py", "tests/test_api.py")
    assert missing.returncode == 8 and "make build" in missing.stderr
    _binary(tmp_path, older_than_sources=True)
    stale = _run(tmp_path, "tests/test_api.py")
    assert stale.returncode == 8 and "older than go/main.go" in stale.stderr
    os.utime(tmp_path / ".local/bin/football-api")
    assert _run(tmp_path, "tests/test_api.py").returncode == 0


def test_browser_selection_needs_playwright(tmp_path: Path) -> None:
    _project(tmp_path)
    _binary(tmp_path)
    refused = _run(tmp_path, "tests/test_page.py")
    assert refused.returncode == 8 and "playwright" in refused.stderr
    tool = tmp_path / "web" / "node_modules" / ".bin" / "playwright"
    tool.parent.mkdir(parents=True)
    tool.write_text("#!/bin/sh\n")
    tool.chmod(0o755)
    assert _run(tmp_path, "tests/test_page.py").returncode == 0


def test_an_unregistered_integration_test_is_refused(tmp_path: Path) -> None:
    _project(tmp_path)
    (tmp_path / "tests" / "integration").mkdir()
    (tmp_path / "tests" / "integration" / "test_new.py").write_text("x = 1\n")
    (tmp_path / "scripts").mkdir()
    manifest = tmp_path / "scripts" / "storage-integration-tests.txt"
    manifest.write_text("")
    refused = _run(tmp_path, "tests/test_plain.py")
    assert refused.returncode == 8 and "tests/integration/test_new.py" in refused.stderr
    manifest.write_text("feature tests/integration/test_new.py\n")
    assert _run(tmp_path, "tests/test_plain.py").returncode == 0


def test_storage_group_is_accepted_and_selected_by_storage_shard(tmp_path: Path) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    runner = scripts / "storage-integration.sh"
    shutil.copyfile(SCRIPT.with_name("storage-integration.sh"), runner)
    runner.chmod(0o755)
    (scripts / "toolchain.sh").write_text(":\n")
    preflight = scripts / "integration-preflight.sh"
    preflight.write_text(
        '#!/bin/sh\nprintf \'%s\\n\' "$@" > "$FOOTBALL_PROJECT_ROOT/preflight-args"\n'
    )
    preflight.chmod(0o755)
    manifest = scripts / "storage-integration-tests.txt"
    test_file = "tests/integration/test_migration_example.py"
    manifest.write_text(f"storage {test_file}\n")

    result = subprocess.run(
        [str(runner)],
        cwd=tmp_path,
        env={
            **os.environ,
            "FOOTBALL_PROJECT_ROOT": str(tmp_path),
            "INTEGRATION_SHARD": "storage",
            "INTEGRATION_TESTS": test_file,
        },
        capture_output=True,
        text=True,
        check=False,
    )

    assert "Unknown integration test group" not in result.stderr
    assert "Missing .env" in result.stderr
    assert (tmp_path / "preflight-args").read_text().strip() == test_file
