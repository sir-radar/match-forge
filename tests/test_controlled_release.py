import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts.recovery_scope import EMPTY_SHA256, load_plan

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("operation", "candidate", "expires_in", "permissions"),
    [
        ("DEPLOY_APPLICATION", "b" * 40, 600, 0o600),
        ("ACTIVATE_PITR", "a" * 40, 600, 0o600),
        ("DEPLOY_APPLICATION", "a" * 40, -600, 0o600),
        ("DEPLOY_APPLICATION", "a" * 40, 600, 0o644),
    ],
)
def test_release_rejects_invalid_approval_before_sourcing_runtime(
    tmp_path: Path, operation: str, candidate: str, expires_in: int, permissions: int
) -> None:
    release = tmp_path / ("a" * 40)
    release.mkdir()
    runtime = tmp_path / "runtime.env"
    runtime.write_text("echo runtime-file-was-sourced\n")
    runtime.chmod(0o600)
    approval = tmp_path / "approval.json"
    approval.write_text(
        json.dumps(
            {
                "operation": operation,
                "candidate_sha": candidate,
                "reference": "disposable test decision",
                "expires_at": (datetime.now(UTC) + timedelta(seconds=expires_in)).isoformat(),
            }
        )
    )
    approval.chmod(permissions)

    result = subprocess.run(
        [str(ROOT / "scripts/start_release.sh"), "api", release, runtime, approval],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert result.stderr.startswith("Cannot start release:")
    assert result.stdout == ""


def test_release_backup_uses_protected_runtime_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, release = tmp_path / "workspace", tmp_path / "release"
    private_path = Path(".local/recovery-inventory.json")
    (source / ".local").mkdir(parents=True)
    (source / private_path).write_text(
        json.dumps(
            {
                "scope": "RECOVERABLE_ONLY",
                "unavailable": [],
                "unavailable_sha256": EMPTY_SHA256,
                "locations": {},
            }
        )
    )
    release.mkdir()
    (release / ".local").symlink_to(source / ".local", target_is_directory=True)
    monkeypatch.chdir(release)
    monkeypatch.setenv("MATCHFORGE_RUNTIME_WORKSPACE", str(source))

    assert load_plan(private_path) == load_plan(source / private_path)
    (source / ".local/alias.json").symlink_to(source / private_path)
    with pytest.raises(ValueError, match="symlink recovery dependency"):
        load_plan(Path(".local/alias.json"))


def test_prepare_release_requires_existing_workspace_state(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    releases = tmp_path / "releases"
    releases.mkdir()

    result = subprocess.run(
        [str(ROOT / "scripts/prepare_release.sh"), "a" * 40, releases, workspace],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert "Runtime workspace must have a real .local directory." in result.stderr
    assert list(releases.iterdir()) == []
