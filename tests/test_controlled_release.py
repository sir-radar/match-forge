import json
import subprocess
from pathlib import Path

import pytest

from scripts.recovery_scope import EMPTY_SHA256, load_plan

ROOT = Path(__file__).resolve().parents[1]


VALID = {
    "operation": "DEPLOY_APPLICATION",
    "candidate_sha": "a" * 40,
    "authorized_by": "MERGE_TO_MAIN",
    "ci": "SUCCESS",
    "reference": "https://github.com/example/repo/pull/1",
    "release_id": "r20261117T100000-aaaaaaaa",
}


@pytest.mark.parametrize(
    ("change", "permissions"),
    [
        ({"candidate_sha": "b" * 40}, 0o600),
        ({"operation": "ACTIVATE_PITR"}, 0o600),
        ({"authorized_by": "OWNER_APPROVAL"}, 0o600),
        ({"ci": "PENDING"}, 0o600),
        ({"release_id": " "}, 0o600),
        ({}, 0o644),
    ],
)
def test_release_rejects_invalid_authorization_before_sourcing_runtime(
    tmp_path: Path, change: dict[str, str], permissions: int
) -> None:
    release = tmp_path / ("a" * 40)
    (release / ".build").mkdir(parents=True)
    runtime = tmp_path / "runtime.env"
    runtime.write_text("echo runtime-file-was-sourced\n")
    runtime.chmod(0o600)
    authorization = release / ".build/authorization.json"
    authorization.write_text(json.dumps(VALID | change))
    authorization.chmod(permissions)

    result = subprocess.run(
        [str(ROOT / "scripts/start_release.sh"), "api", release, runtime],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert result.stderr.startswith("Cannot start release:")
    assert result.stdout == ""


def test_valid_merge_authorization_passes_to_release_verification(tmp_path: Path) -> None:
    release = tmp_path / ("a" * 40)
    (release / ".build").mkdir(parents=True)
    runtime = tmp_path / "runtime.env"
    runtime.write_text("")
    runtime.chmod(0o600)
    authorization = release / ".build/authorization.json"
    authorization.write_text(json.dumps(VALID))
    authorization.chmod(0o600)

    result = subprocess.run(
        [str(ROOT / "scripts/start_release.sh"), "api", release, runtime],
        capture_output=True,
        text=True,
        check=False,
    )

    # Authorization passed; the unprepared directory then fails Git verification.
    assert result.returncode != 0
    assert "Cannot start release" not in result.stderr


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


def test_start_release_rejects_modified_tracked_file(tmp_path: Path) -> None:
    release = tmp_path / "repo"
    release.mkdir()
    subprocess.run(["git", "init", "-q", str(release)], check=True)
    subprocess.run(["git", "-C", str(release), "config", "user.email", "t@e.invalid"], check=True)
    subprocess.run(["git", "-C", str(release), "config", "user.name", "t"], check=True)
    (release / "tracked.txt").write_text("clean\n")
    subprocess.run(["git", "-C", str(release), "add", "tracked.txt"], check=True)
    subprocess.run(["git", "-C", str(release), "commit", "-q", "-m", "init"], check=True)
    commit = subprocess.check_output(
        ["git", "-C", str(release), "rev-parse", "HEAD"], text=True
    ).strip()
    release_dir = tmp_path / commit
    release.rename(release_dir)

    (release_dir / ".build").mkdir()
    runtime = tmp_path / "runtime.env"
    runtime.write_text("")
    runtime.chmod(0o600)
    authorization = release_dir / ".build/authorization.json"
    authorization.write_text(json.dumps(VALID | {"candidate_sha": commit}))
    authorization.chmod(0o600)

    # Mutate a tracked file after commit.
    (release_dir / "tracked.txt").write_text("tampered\n")

    result = subprocess.run(
        [str(ROOT / "scripts/start_release.sh"), "api", release_dir, runtime],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
