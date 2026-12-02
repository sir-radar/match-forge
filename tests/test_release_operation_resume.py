from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts import release_operation_resume as resumes
from scripts.release_agent import Agent, Block, write_private

KEY = "example-operation"
NOW = datetime(2026, 12, 2, tzinfo=UTC)
DATABASE = {"system_identifier": "operating"}


def review(sha: str = "b" * 40, versions: list[int] | None = None) -> dict[str, Any]:
    return {
        "serving_sha": sha,
        "declaration_sha256": "a" * 64,
        "paths": {"worker.py": "100644 " + "c" * 40},
        "applied_migrations": versions or [1],
        "changes": [],
    }


def propose(directory: Path, progress: dict[str, Any]) -> str:
    proposal = review()
    assert not resumes.authorize(directory, KEY, proposal, progress, DATABASE, NOW)
    assert proposal["state"] == "REVIEW_REQUIRED"
    path = directory / "operation-status"
    path.mkdir(exist_ok=True)
    write_private(path / f"{KEY}.json", progress | {"status": "BLOCKED", "resume_review": proposal})
    return cast(str, proposal["review_id"])


def test_approval_resumes_existing_checkpoint_and_is_reused(tmp_path: Path) -> None:
    progress = {"processed": 325, "next_prediction": 325, "pass": 2}
    review_id = propose(tmp_path, progress)
    resumes.cli(tmp_path, KEY, review_id, "Reviewed worker diff and replay rehearsal")
    resumes.cli(tmp_path, KEY, review_id, "Reviewed worker diff and replay rehearsal")
    approved = review()
    assert resumes.authorize(tmp_path, KEY, approved, progress, DATABASE, NOW)
    assert approved["state"] == "READY_TO_RESUME"
    assert progress["next_prediction"] == 325
    assert progress["pass"] == 2
    progress["next_prediction"] = 350
    assert resumes.authorize(tmp_path, KEY, review(), progress, DATABASE, NOW)
    assert progress["next_prediction"] == 350
    assert resumes.authorize(tmp_path, KEY, review("d" * 40), progress, DATABASE, NOW)
    evidence = list((tmp_path / "operation-evidence" / KEY / "resume-reviews").glob("*.json"))
    assert len(evidence) == 1
    assert resumes.read_private_json(evidence[0])["approval"]["review_id"] == review_id


@pytest.mark.parametrize("changed", ["release", "ledger", "checkpoint", "database", "blob"])
def test_revalidation_rejects_stale_approvals(tmp_path: Path, changed: str) -> None:
    progress = {"processed": 325, "next_prediction": 325}
    review_id = propose(tmp_path, progress)
    resumes.cli(tmp_path, KEY, review_id, "Reviewed prior state")
    updated = review()
    database = DATABASE
    if changed == "release":
        updated["serving_sha"] = "d" * 40
    if changed == "ledger":
        updated["applied_migrations"] = [1, 2]
    if changed == "checkpoint":
        progress["next_prediction"] = 326
    if changed == "database":
        database = {"system_identifier": "other"}
    if changed == "blob":
        updated["paths"]["worker.py"] = "100644 " + "d" * 40
    assert not resumes.authorize(tmp_path, KEY, updated, progress, database, NOW)
    assert updated["review_id"] != review_id
    assert not (tmp_path / "operation-evidence").exists()


def test_only_one_conflicting_concurrent_approval_is_retained(tmp_path: Path) -> None:
    review_id = propose(tmp_path, {"processed": 2})

    def approve(reason: str) -> bool:
        try:
            resumes.cli(tmp_path, KEY, review_id, reason)
        except SystemExit as error:
            assert "different approval" in str(error)
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(approve, ["first review", "other review"])) == [False, True]


def test_dependency_and_ledger_findings_use_exact_modes_and_versions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(resumes, "migration_blobs", lambda *_args: {1: "blob"})
    git = SimpleNamespace(
        show=lambda *_args: None,
        run=lambda *args: (
            "100644 blob " + ("a" if args[4] == "old" else "b") * 40 + "\tworker.py\0"
        ),
        mirror=Path("/mirror"),
    )
    agent = cast(Agent, SimpleNamespace(git=git, database=SimpleNamespace(applied=lambda: [2])))
    result = resumes.compare(
        agent, KEY, "old", "new", {"worker.py"}, {"declaration_sha256": "a" * 64}
    )
    assert result["missing_migrations"] == [1]
    assert result["unexpected_migrations"] == [2]
    assert result["changes"] == [
        {"path": "worker.py", "before": "100644 " + "a" * 40, "after": "100644 " + "b" * 40}
    ]


def test_approval_refuses_unsafe_checkpoint_and_cannot_reopen_completed(tmp_path: Path) -> None:
    with pytest.raises(Block, match="checkpoint"):
        resumes.authorize(tmp_path, KEY, review(), {"checkpoint": "../escape.json"}, DATABASE, NOW)
    path = tmp_path / "operation-status"
    path.mkdir()
    write_private(path / f"{KEY}.json", {"status": "COMPLETED"})
    with pytest.raises(SystemExit, match="current review ID"):
        resumes.cli(tmp_path, KEY, "a" * 64, "Reviewed")
