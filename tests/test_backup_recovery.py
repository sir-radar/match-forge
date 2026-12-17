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


def test_dump_compression_mode_validates_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.backup_recovery import DEFAULT_DUMP_COMPRESS, dump_compression_mode

    monkeypatch.delenv("MATCHFORGE_BACKUP_DUMP_COMPRESS", raising=False)
    assert dump_compression_mode() == DEFAULT_DUMP_COMPRESS
    monkeypatch.setenv("MATCHFORGE_BACKUP_DUMP_COMPRESS", "lz4")
    assert dump_compression_mode() == "lz4"
    monkeypatch.setenv("MATCHFORGE_BACKUP_DUMP_COMPRESS", "invalid-codec")
    with pytest.raises(ValueError, match="unsupported backup dump compression"):
        dump_compression_mode()


def test_estimate_database_dump_bytes_accounts_for_bytea_toast_and_compression() -> None:
    from unittest.mock import MagicMock

    from scripts.backup_recovery import estimate_database_dump_bytes

    conn = MagicMock()
    conn.execute.side_effect = [
        MagicMock(fetchone=lambda: (10_000_000_000,)),  # 10 GB physical db
        MagicMock(
            fetchall=lambda: [
                (1_000_000_000, 8_000_000_000, True),  # 1 GB heap + 8 GB bytea TOAST
                (500_000_000, 0, False),
            ]
        ),
    ]
    uncompressed = estimate_database_dump_bytes(conn, "0")
    assert uncompressed["estimated_bytes"] > 50_000_000_000

    conn.execute.side_effect = [
        MagicMock(fetchone=lambda: (10_000_000_000,)),
        MagicMock(
            fetchall=lambda: [
                (1_000_000_000, 8_000_000_000, True),
                (500_000_000, 0, False),
            ]
        ),
    ]
    zstd = estimate_database_dump_bytes(conn, "zstd:1")
    assert zstd["low_bytes"] < zstd["estimated_bytes"] < zstd["high_bytes"]
    assert zstd["estimated_bytes"] < uncompressed["estimated_bytes"] * 0.25


def test_pipeline_capture_removes_partial_payload_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.backup_destination import BackupConfig
    from scripts.backup_job import LocalJob
    from scripts.backup_pipeline import Pipeline

    job = LocalJob(tmp_path / "job")
    job.root.mkdir(parents=True)
    config = BackupConfig(tmp_path / "drive", "uuid", "repo", str(tmp_path / "pw"), "")
    pipeline = Pipeline(
        config, job, "FULL_RECOVERY", None, tmp_path / "data", {"capture_bytes": 100}
    )

    def fail_capture(*_args: object, **_kwargs: object) -> dict[str, object]:
        pipeline.payload.mkdir(parents=True, exist_ok=True)
        (pipeline.payload / "database.dump").write_bytes(b"partial-81gb")
        raise ValueError("unavailable dependencies changed")

    monkeypatch.setattr("scripts.backup_pipeline.capture_recovery", fail_capture)
    with pytest.raises(ValueError, match="unavailable dependencies"):
        pipeline.capture()
    assert not pipeline.payload.exists()


def test_capture_statement_timeout_and_connection_lost_classification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg

    from scripts.backup_pipeline import connection_lost
    from scripts.backup_recovery import (
        DEFAULT_CAPTURE_STATEMENT_TIMEOUT_MS,
        capture_statement_timeout_ms,
    )

    monkeypatch.delenv("MATCHFORGE_BACKUP_CAPTURE_STATEMENT_TIMEOUT_MS", raising=False)
    assert capture_statement_timeout_ms() == DEFAULT_CAPTURE_STATEMENT_TIMEOUT_MS
    monkeypatch.setenv("MATCHFORGE_BACKUP_CAPTURE_STATEMENT_TIMEOUT_MS", "2400000")
    assert capture_statement_timeout_ms() == 2_400_000
    monkeypatch.setenv("MATCHFORGE_BACKUP_CAPTURE_STATEMENT_TIMEOUT_MS", "1000")
    with pytest.raises(ValueError, match="60000"):
        capture_statement_timeout_ms()

    class _OpError(psycopg.OperationalError):
        def __init__(self, code: str) -> None:
            self._code = code

        @property
        def sqlstate(self) -> str:
            return self._code

    assert connection_lost(_OpError("57014")) is False
    assert connection_lost(_OpError("57P01")) is True
    assert connection_lost(_OpError("08006")) is True


def test_globals_sql_for_bootstrap_role_skips_only_bootstrap_create(tmp_path: Path) -> None:
    from scripts.backup_recovery import _globals_sql_for_bootstrap_role

    globals_sql = tmp_path / "globals.sql"
    globals_sql.write_text(
        "CREATE ROLE football;\n"
        "ALTER ROLE football WITH SUPERUSER;\n"
        "CREATE ROLE matchforge_owner;\n"
        "GRANT matchforge_owner TO football WITH INHERIT TRUE GRANTED BY football;\n"
    )
    rendered = _globals_sql_for_bootstrap_role(globals_sql, "football").decode("utf-8")
    assert "CREATE ROLE football;" not in rendered
    assert "-- bootstrap superuser already exists: football" in rendered
    assert "ALTER ROLE football WITH SUPERUSER;" in rendered
    assert "CREATE ROLE matchforge_owner;" in rendered
    assert "GRANT matchforge_owner TO football WITH INHERIT TRUE GRANTED BY football;" in rendered


def test_restore_container_connect_kwargs_uses_tcp_on_darwin_and_socket_otherwise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.backup_recovery import _restore_container_connect_kwargs

    sock = _restore_container_connect_kwargs("c1", "/tmp/sock", "football", "football", False)
    assert sock["host"] == "/tmp/sock"
    assert "port" not in sock
    assert sock["user"] == "football"
    assert "statement_timeout=" in sock["options"]

    monkeypatch.setattr(
        "scripts.backup_recovery.subprocess.check_output",
        lambda *_args, **_kwargs: "127.0.0.1:54321\n",
    )
    tcp = _restore_container_connect_kwargs("c1", "/tmp/sock", "football", "football", True)
    assert tcp["host"] == "127.0.0.1"
    assert tcp["port"] == 54321
    assert tcp["user"] == "football"
    assert "statement_timeout=" in tcp["options"]
