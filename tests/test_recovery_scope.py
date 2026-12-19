import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from scripts import recovery_scope
from scripts.recovery_files import FileReference
from scripts.recovery_scope import inspect_references, load_plan, unavailable_hash


def test_exact_retained_copy_and_missing_registration_are_distinct(tmp_path: Path) -> None:
    payload = b"original evidence"
    (tmp_path / "retained").write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    owner = {"table": "model_artifacts", "keys": {"id": "registered-id"}}
    ref = FileReference("data", "missing", digest, len(payload), (owner,))
    roots = {"data": tmp_path / "data", "repository": tmp_path}
    found = inspect_references([ref], roots, {digest: "retained"})
    assert found["references"] == [replace(ref, source_path="retained")]
    assert found["logical_bytes"] == len(payload)
    assert not found["unavailable"]
    (tmp_path / "retained").write_bytes(b"different bytes")
    missing = inspect_references([ref], roots, {digest: "retained"})
    assert not missing["references"]
    assert missing["unavailable"][0]["registrations"] == (owner,)


def test_preflight_sizes_every_batch_and_reports_gaps_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recovery_scope, "STAT_BATCH", 2)
    data = tmp_path / "data"
    data.mkdir()
    (tmp_path / "retained").write_bytes(b"retained")
    for index in range(5):
        (data / f"file-{index}").write_bytes(b"x" * index)
    owner = {"table": "source_resources", "keys": {"id": "registered-id"}}
    refs = [FileReference("data", f"file-{index}", None, index) for index in range(5)]
    refs.insert(1, FileReference("data", "gone-first", None, None, (owner,)))
    refs.insert(4, FileReference("data", "file-3", None, 99))
    refs.append(FileReference("data", "moved", "a" * 64, len(b"retained")))
    available, size, missing = recovery_scope._stat_references(
        refs, {"data": data, "repository": tmp_path}, {"a" * 64: "retained"}
    )
    assert (available, size) == (6, sum(range(5)) + len(b"retained"))
    assert [(gap["path"], gap["error"]) for gap in missing] == [
        ("gone-first", "FileNotFoundError"),
        ("file-3", "ValueError"),
    ]
    assert missing[0]["registrations"] == (owner,)


def test_gap_binding_ignores_environment_errors_but_preserves_exact_ids() -> None:
    item = {"path": "missing", "sha256": "a" * 64, "registration": {"id": "one"}}
    assert unavailable_hash([item]) == unavailable_hash([{**item, "reason": "new machine"}])
    assert unavailable_hash([item]) != unavailable_hash([{**item, "registration": {"id": "two"}}])


def test_plan_rejects_changed_gaps_and_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recovery_scope, "ROOT", tmp_path)
    plan = {
        "scope": "RECOVERABLE_ONLY",
        "unavailable": [],
        "unavailable_sha256": unavailable_hash([]),
        "locations": {"a" * 64: "retained/file"},
    }
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    assert load_plan(path) == plan
    link = tmp_path / "link.json"
    link.symlink_to(path)
    with pytest.raises(ValueError, match="symlink"):
        load_plan(link)
    plan["unavailable"].append({"path": "new missing dependency"})
    path.write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="bindings"):
        load_plan(path)
