import json
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import manual_backup


def test_unexpected_failure_keeps_public_message_and_logs_private_cause(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(_args: Any) -> dict[str, Any]:
        raise ValueError("unavailable dependencies changed; inspect a fresh recovery inventory")

    monkeypatch.setattr(manual_backup, "cli_action", fail)
    monkeypatch.setattr(sys, "argv", ["manual_backup", "preview"])
    manual_backup.main()
    output = capsys.readouterr()
    public = json.loads(output.out)
    assert public["state"] == "SNAPSHOT_FAILED"
    assert "unavailable dependencies" not in output.out
    diagnostic = json.loads(output.err)
    assert diagnostic == {
        "status": "RECOVERY_DIAGNOSTIC",
        "private_failure_type": "ValueError",
        "private_failure_detail": (
            "unavailable dependencies changed; inspect a fresh recovery inventory"
        ),
    }


def test_cleanup_refuses_locked_active_job_and_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl
    from unittest.mock import MagicMock

    from scripts.backup_destination import BackupError

    staging = tmp_path / "staging"
    job_id = "b12dbabe-595e-4ad2-a53b-fc4466bea610"
    job_dir = staging / job_id / "payload"
    job_dir.mkdir(parents=True)
    (job_dir / "database.dump").write_bytes(b"dump")
    monkeypatch.setattr(manual_backup, "STAGING", staging)
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")

    fake_conn = MagicMock()
    fake_conn.__enter__.return_value = fake_conn
    fake_conn.execute.return_value.fetchone.return_value = ({},)
    monkeypatch.setattr(manual_backup.psycopg, "connect", lambda *_a, **_kw: fake_conn)

    # While an active process holds the lock, cleanup must refuse.
    with (staging / f"{job_id}.lock").open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BackupError, match="still releasing"):
            manual_backup.clean_up(job_id)
        assert (job_dir / "database.dump").exists()

    # Once released, cleanup removes the payload and repeated calls are idempotent.
    assert manual_backup.clean_up(job_id)["state"] == "CLEANED"
    assert not (staging / job_id).exists()
    assert manual_backup.clean_up(job_id)["state"] == "CLEANED"
