"""Progress arithmetic, S3 settings and the upload relay, without a database."""

from __future__ import annotations

import os
import socket
import threading
from pathlib import Path

import pytest

from scripts.backup_destination import (
    BackupConfig,
    BackupError,
    ObjectStore,
    credential_environment,
    restic_failure,
    secure_endpoint,
)
from scripts.backup_job import STAGES, RateMeter, overall_progress, remove_staged
from scripts.backup_transfer import UploadMeter


def test_overall_progress_rises_through_the_stages_and_never_reaches_the_end() -> None:
    figures = [overall_progress(stage, part) for stage in STAGES for part in (None, 0.5, 1.0)]
    assert figures == sorted(figures)
    assert figures[0] == 0
    assert figures[-1] < 1
    assert sum(STAGES.values()) == pytest.approx(1)
    assert overall_progress("UPLOADING", 7.0) == overall_progress("VERIFYING", 0.0)


def test_rate_needs_a_window_and_forgets_a_restarted_count() -> None:
    meter = RateMeter()
    meter.add(0, 0)
    meter.add(2, 200)
    assert meter.per_second() is None
    meter.add(10, 1000)
    assert meter.per_second() == 100
    meter.add(100, 1000)
    meter.add(140, 1000)
    assert meter.per_second() == 0, "a stalled upload shows no speed"
    meter.add(141, 10)
    assert meter.per_second() is None


@pytest.mark.parametrize(
    ("endpoint", "accepted"),
    [
        ("https://s3.eu-west-1.amazonaws.com", True),
        ("http://127.0.0.1:9000", True),
        ("http://192.168.1.20:9000", True),
        ("http://nas.local:9000", True),
        ("http://s3.example.com", False),
        ("http://8.8.8.8", False),
        ("https://key:secret@s3.example.com", False),
        ("https://s3.example.com/bucket", False),
        ("https://s3.example.com:port", False),
        ("s3.example.com", False),
        ("", False),
    ],
)
def test_object_store_endpoint_must_be_encrypted_or_private(endpoint: str, accepted: bool) -> None:
    assert secure_endpoint(endpoint) is accepted


def object_store_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, keys: str) -> None:
    secrets = {"password": "recovery", "keys": keys}
    for name, content in secrets.items():
        (tmp_path / name).write_text(content)
        (tmp_path / name).chmod(0o600)
    for name, value in {
        "ENABLED": "true",
        "DESTINATION": "S3",
        "RECOVERY_KEY_RETAINED": "true",
        "PASSWORD_FILE": str(tmp_path / "password"),
        "KEYCHAIN_SERVICE": "",
        "S3_ENDPOINT": "https://s3.example.com/",
        "S3_BUCKET": "backups",
        "S3_PREFIX": "/matchforge/",
        "S3_REGION": "eu-west-1",
        "S3_CREDENTIALS_FILE": str(tmp_path / "keys"),
        "S3_REPOSITORY_ID": "a" * 64,
    }.items():
        monkeypatch.setenv("MATCHFORGE_BACKUP_" + name, value)


def test_object_store_credentials_reach_restic_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    object_store_settings(
        monkeypatch, tmp_path, "AWS_ACCESS_KEY_ID=id-1\nAWS_SECRET_ACCESS_KEY=secret-1\n"
    )
    monkeypatch.setenv("AWS_PROFILE", "somebody-else")
    config = BackupConfig.selected()
    assert config.store is not None
    assert config.store.url == "s3:https://s3.example.com/backups/matchforge"
    environment = credential_environment(config)
    assert environment["AWS_SECRET_ACCESS_KEY"] == "secret-1"
    assert environment["AWS_DEFAULT_REGION"] == "eu-west-1"
    assert "AWS_PROFILE" not in environment
    described = str(config.describe())
    assert not {"id-1", "secret-1", str(tmp_path)} & set(described.split("'"))
    assert "secret-1" not in repr(config)

    (tmp_path / "keys").chmod(0o640)
    with pytest.raises(BackupError) as readable:
        credential_environment(config)
    assert readable.value.code == "CREDENTIALS"
    (tmp_path / "keys").chmod(0o600)
    (tmp_path / "keys").write_text("AWS_ACCESS_KEY_ID=id-1\nLD_PRELOAD=x\n")
    with pytest.raises(BackupError):
        credential_environment(config)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("S3_BUCKET", "../other"),
        ("S3_PREFIX", "a b"),
        ("S3_REPOSITORY_ID", ""),
        ("DESTINATION", "FTP"),
    ],
)
def test_incomplete_object_store_settings_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    object_store_settings(monkeypatch, tmp_path, "")
    monkeypatch.setenv("MATCHFORGE_BACKUP_" + name, value)
    with pytest.raises(BackupError) as refused:
        BackupConfig.selected()
    assert refused.value.code == "UNCONFIGURED"


def test_the_drive_stays_the_default_and_the_release_agents_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    object_store_settings(monkeypatch, tmp_path, "")
    for name, value in {"MOUNT": "/drive", "VOLUME_UUID": "v", "REPOSITORY_ID": "r"}.items():
        monkeypatch.setenv("MATCHFORGE_BACKUP_" + name, value)
    assert BackupConfig.load().kind == "DRIVE"
    assert BackupConfig.selected().kind == "S3"
    monkeypatch.delenv("MATCHFORGE_BACKUP_DESTINATION")
    assert BackupConfig.selected() == BackupConfig.load()


@pytest.mark.parametrize(
    ("stderr", "code"),
    [
        ("Fatal: wrong password or no key found", "CREDENTIALS"),
        ("Fatal: unable to open config file: Stat: Access Denied.", "STORAGE_ACCESS_DENIED"),
        ("Fatal: The specified bucket does not exist", "BUCKET_MISSING"),
        ("dial tcp: lookup s3.example.com: no such host", "STORAGE_UNREACHABLE"),
        ("write /data/x: no space left on device", "LOW_SPACE"),
        ("unable to create lock in backend: repository is already locked", "REPOSITORY_LOCKED"),
        ("pack 1234 contains errors", "VERIFICATION_FAILED"),
        ("write /Volumes/Drive/data: input/output error", "DISCONNECTED"),
        ("open /Volumes/Drive/data: device not configured", "DISCONNECTED"),
        ("write /Volumes/Drive/data: read-only file system", "READ_ONLY"),
        ("open /Volumes/Drive/data: permission denied", "PERMISSION_DENIED"),
    ],
)
def test_restic_failures_name_the_cause(stderr: str, code: str) -> None:
    assert restic_failure(stderr, 1).code == code


def test_stage_finished_event_records_duration_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock

    from scripts.backup_job import JobControl

    events: list[tuple[str, dict[str, object]]] = []
    fake_conn = MagicMock()
    fake_conn.__enter__.return_value = fake_conn
    fake_conn.execute.return_value.fetchone.return_value = (
        "10000000-0000-4000-8000-000000000001",
        {},
        0.0,
        0,
    )
    fake_conn.execute.return_value.rowcount = 1
    monkeypatch.setattr(JobControl, "connect", lambda _self: fake_conn)

    control = JobControl("postgresql://unused", "run-1", staging=tmp_path)
    monkeypatch.setattr(
        control,
        "event",
        lambda kind, **detail: events.append((kind, detail)),
    )
    monkeypatch.setattr(control, "_write", lambda: None)
    control.stage("CAPTURING", "Copying snapshot")
    finished = [detail for kind, detail in events if kind == "STAGE_FINISHED"]
    assert len(finished) == 1
    assert finished[0]["stage"] == "PREPARING"
    assert isinstance(finished[0]["duration_seconds"], float)


def test_upload_relay_counts_bytes_and_only_reaches_its_endpoint() -> None:
    received = bytearray()
    with socket.create_server(("127.0.0.1", 0)) as upstream:

        def serve() -> None:
            connection, _ = upstream.accept()
            with connection:
                while data := connection.recv(65536):
                    received.extend(data)
                connection.sendall(b"stored")

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        port = upstream.getsockname()[1]
        with UploadMeter(f"https://127.0.0.1:{port}").running() as meter:
            relay = ("127.0.0.1", meter.server_address[1])
            with socket.create_connection(relay) as client:
                client.sendall(b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
                assert b"403" in client.recv(100)
            payload = os.urandom(300_000)
            with socket.create_connection(relay) as client:
                client.sendall(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
                assert b"200" in client.recv(100)
                client.sendall(payload)
                client.shutdown(socket.SHUT_WR)
                assert client.recv(100) == b"stored"
            assert meter.sent == len(payload)
        thread.join(5)
    assert bytes(received) == payload


def test_staged_files_are_never_removed_through_a_link(tmp_path: Path) -> None:
    kept = tmp_path / "kept"
    kept.mkdir()
    (tmp_path / "job").symlink_to(kept)
    with pytest.raises(BackupError):
        remove_staged(tmp_path / "job")
    assert kept.is_dir()


def test_object_store_settings_never_show_the_credentials_path() -> None:
    store = ObjectStore("https://s3.example.com", "b", "", "", "/private/keys")
    assert "/private/keys" not in str(BackupConfig(Path(), "", "r", "", "", store).describe())


def test_estimated_progress_expands_total_and_clears_99_cap_when_dump_exceeds_estimate() -> None:
    import threading

    from scripts.backup_job import JobControl

    control = object.__new__(JobControl)
    control._mutex = threading.RLock()
    control._values = JobControl._blank("CAPTURING", "Dumping database snapshot", None)
    control._upload_base = 0
    control._rate, control._pace = RateMeter(), RateMeter()
    control._changed = False

    control.measure(900, 1000, estimated=True)
    assert control._values["stage_progress"] == pytest.approx(0.9)
    assert control._values["total"] == 1000

    control.measure(1500, 1000, estimated=True)
    assert control._values["processed"] == 1500
    assert control._values["total"] == 1500
    assert control._values["stage_progress"] is None
    assert control._values["remaining"] is None
