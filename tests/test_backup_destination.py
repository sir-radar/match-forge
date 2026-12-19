import json
import os
import pwd
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import backup_destination
from scripts.backup_destination import (
    BackupConfig,
    BackupError,
    Restic,
    credential_environment,
    discover_external_drives,
    require_capacity,
    revalidate_destination,
    validate_volume,
)
from scripts.recovery_files import RecoveryReferenceError


def config(tmp_path: Path) -> BackupConfig:
    return BackupConfig(tmp_path, "enrolled-uuid", "repository-id", "", "")


def test_disconnected_internal_substituted_readonly_and_unknown_volumes(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    good = {
        "MountPoint": str(tmp_path),
        "Internal": False,
        "VolumeUUID": cfg.volume_uuid,
        "WritableVolume": True,
        "FilesystemType": "apfs",
    }
    validate_volume(good, cfg, True)
    for changes, mounted, code in [
        ({}, False, "DISCONNECTED"),
        ({"Internal": True}, True, "WRONG_DRIVE"),
        ({"VolumeUUID": "substituted"}, True, "WRONG_DRIVE"),
        ({"WritableVolume": False}, True, "READ_ONLY"),
        ({"FilesystemType": ""}, True, "FILESYSTEM_UNKNOWN"),
    ]:
        with pytest.raises(BackupError) as error:
            validate_volume({**good, **changes}, cfg, mounted)
        assert error.value.code == code
    assert list(tmp_path.iterdir()) == []


def test_credentials_require_owner_only_file_and_ignore_restic_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    password = tmp_path / "password"
    password.write_text("independent-recovery-password")
    cfg = BackupConfig(tmp_path, "uuid", "repo", str(password), "")
    password.chmod(0o644)
    with pytest.raises(BackupError, match="owner-only"):
        credential_environment(cfg)
    password.chmod(0o600)
    monkeypatch.setenv("RESTIC_REPOSITORY", "wrong-destination")
    monkeypatch.setenv("RESTIC_PASSWORD_COMMAND", "unsafe-command")
    env = credential_environment(cfg)
    assert env["RESTIC_PASSWORD_FILE"] == str(password)
    assert 2 <= int(env["GOMAXPROCS"]) <= 8
    monkeypatch.setenv("MATCHFORGE_BACKUP_GOMAXPROCS", "4")
    assert credential_environment(cfg)["GOMAXPROCS"] == "4"
    assert "RESTIC_REPOSITORY" not in env
    assert "RESTIC_PASSWORD_COMMAND" not in env
    password.unlink()
    password.symlink_to(tmp_path / "missing")
    with pytest.raises(BackupError):
        credential_environment(cfg)


def test_disabled_activation_and_capacity_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MATCHFORGE_BACKUP_ENABLED", raising=False)
    with pytest.raises(BackupError) as error:
        BackupConfig.load()
    assert error.value.code == "DISABLED"
    assert require_capacity(300, 100, 1000) is False
    assert require_capacity(299, 100, 1000) is True
    with pytest.raises(BackupError, match="1 more bytes"):
        require_capacity(99, 100, 1000)
    assert os.environ.get("MATCHFORGE_BACKUP_ENABLED") is None


def test_keychain_password_command_uses_current_user_without_exporting_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    command = [
        "/usr/bin/security",
        "find-generic-password",
        "-a",
        pwd.getpwuid(os.getuid()).pw_name,
        "-s",
        "matchforge-restic-ntc",
        "-w",
    ]
    result = subprocess.CompletedProcess(command, 0, b"never-display-this-key\n", b"")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: result)
    monkeypatch.setenv("RESTIC_PASSWORD", "inherited-password")
    environment = credential_environment(
        BackupConfig(tmp_path, "uuid", "repo", "", "matchforge-restic-ntc")
    )
    assert shlex.split(environment["RESTIC_PASSWORD_COMMAND"]) == command
    assert "RESTIC_PASSWORD" not in environment
    assert "never-display-this-key" not in repr(environment)
    assert capsys.readouterr() == ("", "")
    result.stdout = b""
    with pytest.raises(BackupError, match="Unlock"):
        credential_environment(BackupConfig(tmp_path, "uuid", "repo", "", "matchforge-restic-ntc"))


def test_changed_filesystem_cannot_receive_repository_writes(tmp_path: Path) -> None:
    with pytest.raises(BackupError) as error:
        Restic(tmp_path, {}, device_id=-1).run("init")
    assert error.value.code == "WRONG_DRIVE"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("incomplete", [False, True])
def test_enrollment_checks_complete_scope_and_capacity_before_creating_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, incomplete: bool
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "enroll",
            "--mount",
            str(tmp_path),
            "--volume-uuid",
            "test-volume",
            "--keychain-service",
            "test-service",
            "--recovery-key-retained",
        ],
    )
    monkeypatch.setattr(
        backup_destination,
        "inspect_volume",
        lambda _: {
            "device_id": tmp_path.stat().st_dev,
            "free_bytes": 10,
            "capacity_bytes": 100,
        },
    )
    monkeypatch.setattr(backup_destination, "credential_environment", lambda _: {})
    monkeypatch.setattr(Restic, "require_version", lambda _: None)

    def estimate(_: Path, recovery_plan: dict[str, object] | None = None) -> dict[str, int]:
        assert recovery_plan is None
        if incomplete:
            raise RecoveryReferenceError("unresolved original dependency")
        return {"estimated_staging_bytes": 20}

    monkeypatch.setattr(backup_destination, "recovery_estimate", estimate)
    with pytest.raises((BackupError, RecoveryReferenceError), match="Insufficient|unresolved"):
        backup_destination.main()
    assert list(tmp_path.iterdir()) == []


def test_failed_restic_command_records_private_cause(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    binary = tmp_path / "restic"
    binary.write_text(
        "#!/bin/sh\necho 'unable to create lock: repository is already locked' >&2\nexit 1\n"
    )
    binary.chmod(0o700)
    runner = Restic(tmp_path, {}, device_id=None)
    runner.binary = str(binary)
    with pytest.raises(BackupError) as error:
        runner.run("backup", "--json")
    assert error.value.code == "REPOSITORY_LOCKED"
    diagnostic = json.loads(capsys.readouterr().err)
    assert diagnostic["status"] == "RECOVERY_DIAGNOSTIC"
    assert diagnostic["private_restic_command"] == "backup"
    assert diagnostic["private_restic_exit_code"] == 1
    assert "already locked" in diagnostic["private_restic_stderr"]


def test_discover_external_drives_and_revalidate_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import plistlib

    list_plist = plistlib.dumps(
        {
            "AllDisksAndPartitions": [
                {
                    "DeviceIdentifier": "disk4",
                    "APFSVolumes": [{"DeviceIdentifier": "disk4s1", "MountPoint": str(tmp_path)}],
                }
            ]
        }
    )
    info_plist = plistlib.dumps(
        {
            "MountPoint": str(tmp_path),
            "Internal": False,
            "VolumeName": "MatchForge SSD",
            "VolumeUUID": "ext-uuid-1",
            "FilesystemType": "apfs",
            "Encryption": True,
            "WritableVolume": True,
            "BusProtocol": "USB",
        }
    )

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        assert "timeout" not in kwargs
        if cmd[:3] == ["diskutil", "list", "-plist"]:
            return subprocess.CompletedProcess(cmd, 0, list_plist, b"")
        return subprocess.CompletedProcess(cmd, 0, info_plist, b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert Restic.identity_timeout is None
    drives = discover_external_drives("ext-uuid-1")
    assert len(drives) == 1
    assert drives[0]["volume_name"] == "MatchForge SSD"
    assert drives[0]["mount_point"] == str(tmp_path)
    assert drives[0]["repository_path"] == str(tmp_path / "MatchForgeBackup")
    assert drives[0]["enrolled"] is True
    assert drives[0]["storage"] == "EXTERNAL"

    cfg = BackupConfig(tmp_path, "ext-uuid-1", "repo-1", "", "")
    described = cfg.describe(drives[0])
    assert described["volume_name"] == "MatchForge SSD"
    assert described["repository_path"] == str(tmp_path / "MatchForgeBackup")

    # Unmounted directory at mount point must fail closed as DISCONNECTED, never fall back.
    monkeypatch.setattr(os.path, "ismount", lambda _p: False)
    with pytest.raises(BackupError) as disconnected:
        revalidate_destination(cfg, None)
    assert disconnected.value.code == "DISCONNECTED"

    # Device ID mismatch must fail closed as WRONG_DRIVE.
    monkeypatch.setattr(os.path, "ismount", lambda _p: True)
    with pytest.raises(BackupError) as swapped:
        revalidate_destination(cfg, -1)
    assert swapped.value.code == "WRONG_DRIVE"
