from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from scripts import nightly_regression as nightly

MAIN = "a" * 40


def owner(tmp_path: Path) -> tuple[Path, Path]:
    """A CI state directory whose config names a fresh owner SSH key."""
    key = tmp_path / "owner"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    state = tmp_path / "ci-window"
    state.mkdir(mode=0o700)
    (state / "config.json").write_text(json.dumps({"owner_key": f"{key}.pub"}))
    return state, key


def sign(key: Path, message: Path) -> Path:
    subprocess.run(
        [
            "ssh-keygen",
            "-q",
            "-Y",
            "sign",
            "-n",
            "matchforge-delivery",
            "-f",
            str(key),
            str(message),
        ],
        check=True,
        capture_output=True,
    )
    return Path(f"{message}.sig")


def night(hour: int = 2) -> datetime:
    return datetime.now().astimezone().replace(hour=hour, minute=0, second=0, microsecond=0)


def test_standing_authorization_needs_the_owner_and_holds_until_revoked(tmp_path: Path) -> None:
    state, key = owner(tmp_path)
    assert nightly.due(state, MAIN, night()) == "not authorized"
    with pytest.raises(ValueError, match="OWNER_SIGNATURE_REQUIRED"):
        nightly.authorize(state, "Full regression of main every night", None)
    signature = sign(key, state / nightly.REQUEST)
    nightly.authorize(state, "Full regression of main every night", signature)
    assert (state / nightly.AUTHORIZATION).stat().st_mode & 0o777 == 0o600
    # No expiry: valid on any later night.
    assert nightly.due(state, MAIN, night() + timedelta(days=400)) is None
    # A signature over another reason does not transfer.
    with pytest.raises(ValueError, match="OWNER_SIGNATURE_REQUIRED"):
        nightly.authorize(state, "Something else", signature)
    nightly.revoke(state)
    assert nightly.due(state, MAIN, night()) == "not authorized"
    with pytest.raises(ValueError, match="revoked"):
        nightly.authorize(state, "Full regression of main every night", signature)


def test_runs_once_per_main_commit_in_quiet_hours(tmp_path: Path) -> None:
    state, key = owner(tmp_path)
    with pytest.raises(ValueError):
        nightly.authorize(state, "Nightly", None)
    nightly.authorize(state, "Nightly", sign(key, state / nightly.REQUEST))
    assert nightly.due(state, MAIN, night(14)) == "outside quiet hours"
    launched: list[list[str]] = []
    assert nightly.start(state, tmp_path, MAIN, night(1), launched.append) is None
    assert launched[0][-4:] == ["nightly", "--source", str(tmp_path), MAIN]
    assert nightly.start(state, tmp_path, MAIN, night(), launched.append) == "running"
    summary = {"main": MAIN, "status": "failure", "finished_at": night().isoformat()}
    (state / nightly.SUMMARY).write_text(json.dumps(summary))
    assert nightly.due(state, MAIN, night(3)) == "done for this main commit"
    assert nightly.due(state, "b" * 40, night(3)) is None  # a new main commit
    # A runner error is retried; a run that died without a summary is too.
    (state / nightly.SUMMARY).write_text(json.dumps(summary | {"status": "error"}))
    assert nightly.due(state, MAIN, night(3)) is None
    (state / nightly.SUMMARY).unlink()
    assert nightly.due(state, MAIN, night(1) + nightly.LAUNCH_TIMEOUT) is None


def test_tampered_authorization_never_starts_a_run(tmp_path: Path) -> None:
    state, key = owner(tmp_path)
    with pytest.raises(ValueError):
        nightly.authorize(state, "Nightly", None)
    nightly.authorize(state, "Nightly", sign(key, state / nightly.REQUEST))
    path = state / nightly.AUTHORIZATION
    record = json.loads(path.read_text())
    path.write_text(json.dumps(record | {"reason": "Nightly, and more"}))
    reason = nightly.due(state, MAIN, night())
    assert reason is not None and reason.startswith("authorization invalid")
    path.chmod(0o644)
    reason = nightly.due(state, MAIN, night())
    assert reason is not None and "owner-only" in reason
