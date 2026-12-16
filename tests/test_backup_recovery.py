import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.backup_recovery import require_restore_storage


def test_restore_rejects_operating_and_original_storage_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    operating = tmp_path / "operating"
    original = tmp_path / "original"
    monkeypatch.setenv("FOOTBALL_DATA_ROOT", str(operating))
    report = {"data_root": str(original)}
    for target, message in ((operating, "operating"), (original, "source")):
        with pytest.raises(ValueError, match=message):
            require_restore_storage(report, tmp_path, target / "restore")
    assert not operating.exists()
    assert not original.exists()


def test_restore_requires_capacity_before_creating_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FOOTBALL_DATA_ROOT", str(tmp_path / "operating"))
    (tmp_path / "database.dump").write_bytes(b"dump")
    report = {"files": {"logical_bytes": 20}, "database_size_bytes": 100}
    destination = tmp_path / "new-parent" / "restore"
    monkeypatch.setattr(
        "scripts.backup_recovery.shutil.disk_usage", lambda _: SimpleNamespace(free=119)
    )
    with pytest.raises(ValueError, match="insufficient storage"):
        require_restore_storage(report, tmp_path, destination)
    assert not destination.parent.exists()
    monkeypatch.setattr(
        "scripts.backup_recovery.shutil.disk_usage", lambda _: SimpleNamespace(free=120)
    )
    require_restore_storage(report, tmp_path, destination)


def test_application_restore_keeps_retained_evidence_and_rejects_links(tmp_path: Path) -> None:
    import io
    import tarfile

    from scripts.backup_recovery import restore_application

    repository = tmp_path / "repository"
    repository.mkdir()
    (repository / "existing").write_bytes(b"original")
    with tarfile.open(tmp_path / "application.tar", "w") as archive:
        for name, payload in (("existing", b"original"), ("scripts/tool", b"code")):
            member = tarfile.TarInfo(name)
            member.size = len(payload)
            archive.addfile(member, io.BytesIO(payload))
    restore_application(tmp_path, repository)
    assert (repository / "scripts/tool").read_bytes() == b"code"
    (repository / "existing").write_bytes(b"retained different evidence")
    relocated = restore_application(tmp_path, repository)
    digest = hashlib.sha256(b"retained different evidence").hexdigest()
    assert relocated == {digest: f".recovered-evidence/{digest}"}
    assert (repository / relocated[digest]).read_bytes() == b"retained different evidence"
    assert (repository / "existing").read_bytes() == b"original"
    with tarfile.open(tmp_path / "application.tar", "w") as archive:
        link = tarfile.TarInfo("escape")
        link.type = tarfile.SYMTYPE
        link.linkname = str(tmp_path.parent)
        archive.addfile(link)
    with pytest.raises(ValueError, match="link"):
        restore_application(tmp_path, repository)
    assert not (repository / "escape").exists()


def test_restored_inventory_finds_relocated_registered_source(tmp_path: Path) -> None:
    """A tracked file changed after a record registered it must not block restore."""
    import io
    import tarfile

    from scripts.backup_recovery import restore_application
    from scripts.recovery_files import FileReference
    from scripts.recovery_scope import inspect_references

    path = "python/module.py"
    repository = tmp_path / "repository"
    (repository / "python").mkdir(parents=True)
    (repository / path).write_bytes(b"registered")
    with tarfile.open(tmp_path / "application.tar", "w") as archive:
        member = tarfile.TarInfo(path)
        member.size = len(b"current")
        archive.addfile(member, io.BytesIO(b"current"))
    relocated = restore_application(tmp_path, repository)
    assert (repository / path).read_bytes() == b"current"
    registered = hashlib.sha256(b"registered").hexdigest()
    ref = FileReference("repository", path, registered)
    roots = {"data": tmp_path / "data", "repository": repository}
    assert inspect_references([ref], roots, {})["unavailable"]
    result = inspect_references([ref], roots, relocated)
    assert result["unavailable"] == []
    assert result["references"][0].size == len(b"registered")


def test_application_cannot_claim_the_relocated_evidence_path(tmp_path: Path) -> None:
    import io
    import tarfile

    from scripts.backup_recovery import restore_application

    with tarfile.open(tmp_path / "application.tar", "w") as archive:
        member = tarfile.TarInfo(".recovered-evidence/x")
        member.size = 1
        archive.addfile(member, io.BytesIO(b"x"))
    with pytest.raises(ValueError, match="relocated evidence"):
        restore_application(tmp_path, tmp_path / "repository")


def test_verify_capture_rejects_corrupted_dump_missing_file_and_incomplete_status(
    tmp_path: Path,
) -> None:
    import json

    from scripts.backup_recovery import verify_capture

    capture = tmp_path / "capture"
    capture.mkdir()
    for name, content in (
        ("database.dump", b"pgdump"),
        ("globals.sql", b"globals"),
        ("application.tar", b"app"),
        (
            "recovery-files.json",
            json.dumps({"status": "COMPLETE", "files": [], "failures": []}).encode(),
        ),
    ):
        (capture / name).write_bytes(content)

    checksums = {
        name: hashlib.sha256((capture / name).read_bytes()).hexdigest()
        for name in ("database.dump", "globals.sql", "application.tar", "recovery-files.json")
    }
    manifest = {"version": 1, "status": "CAPTURED", "checksums": checksums}
    (capture / "recovery.json").write_text(json.dumps(manifest))
    assert verify_capture(capture)["status"] == "CAPTURED"

    # Tampered database.dump must fail checksum verification.
    (capture / "database.dump").write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="checksum verification failed"):
        verify_capture(capture)

    # Incomplete status must be rejected.
    (capture / "recovery.json").write_text(json.dumps({**manifest, "status": "INCOMPLETE"}))
    with pytest.raises(ValueError, match="incomplete or unsupported"):
        verify_capture(capture)

    # Missing required artifact must fail.
    (capture / "recovery.json").write_text(json.dumps(manifest))
    (capture / "database.dump").unlink()
    with pytest.raises(FileNotFoundError):
        verify_capture(capture)
