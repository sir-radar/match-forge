import hashlib
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest
from football.providers.football_data_uk_evidence import (
    FootballDataUkAcquisitionEvidenceStoreV1,
    FootballDataUkAcquisitionEvidenceV1,
)

from python.football.tests.test_football_data_uk_evidence import _receipts
from scripts.recovery_files import (
    FileReference,
    RawFileBinding,
    RecoveryReferenceError,
    capture_files,
    legacy_source_path,
    registered_file_size,
    regular_file,
    restore_files,
    source_manifest_reference,
    unique_references,
    verify_files,
)


def reference(payload: bytes, path: str = "raw/original.json") -> FileReference:
    return FileReference("data", path, hashlib.sha256(payload).hexdigest(), len(payload))


def test_recovery_preserves_exact_files_and_mtime_without_original_directory(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    (source / "raw").mkdir(parents=True)
    payload = b'{"original":true}\n'
    (source / "raw/original.json").write_bytes(payload)
    archive = tmp_path / "archive"
    report = capture_files([reference(payload)], {"data": source}, archive)
    assert report["status"] == "COMPLETE"
    source.rename(tmp_path / "unavailable-original")
    target = tmp_path / "restored"
    restore_files(archive, {"data": target})
    assert (target / "raw/original.json").read_bytes() == payload
    assert (target / "raw/original.json").stat().st_mtime_ns == (
        tmp_path / "unavailable-original/raw/original.json"
    ).stat().st_mtime_ns
    assert verify_files(archive) == []
    (archive / "files/data/raw/original.json").write_bytes(b"corrupt")
    assert verify_files(archive)
    with pytest.raises(ValueError, match="verification"):
        restore_files(archive, {"data": tmp_path / "other"})


@pytest.mark.parametrize(
    "path", ["../escape", "/absolute", "raw/../../escape", "raw\\file", "raw/a\nb", "raw/a\x00b"]
)
def test_recovery_rejects_path_escape(tmp_path: Path, path: str) -> None:
    with pytest.raises(ValueError):
        reference(b"payload", path)


def test_missing_wrong_and_symlink_dependencies_never_complete(tmp_path: Path) -> None:
    (tmp_path / "wrong").write_bytes(b"wrong")
    (tmp_path / "link").symlink_to(tmp_path / "wrong")
    report = capture_files(
        [reference(b"original", path) for path in ("missing", "wrong", "link")],
        {"data": tmp_path},
        tmp_path / "archive",
    )
    assert report["status"] == "INCOMPLETE"
    assert len(report["failures"]) == 3
    with pytest.raises(ValueError, match="incomplete"):
        restore_files(tmp_path / "archive", {"data": tmp_path / "restored"})


def test_bulk_size_check_applies_the_same_rules_as_a_single_file_check(tmp_path: Path) -> None:
    root = tmp_path / "data"
    (root / "raw/folder").mkdir(parents=True)
    (root / "raw/file").write_bytes(b"original")
    (root / "top").write_bytes(b"top")
    (root / "raw/link").symlink_to(root / "raw/file")
    (root / "linked").symlink_to(root / "raw")
    (tmp_path / "alias").symlink_to(root)

    def outcome(check: Callable[[Path, str], int], base: Path, path: str) -> int | type[Exception]:
        try:
            return check(base, path)
        except (OSError, ValueError) as error:
            return type(error)

    def alone(base: Path, path: str) -> int:
        return regular_file(base, path).stat().st_size

    directories: dict[tuple[Path, str], str] = {}
    bulk = partial(registered_file_size, directories=directories)
    paths = ("raw/file", "raw/link", "raw/folder", "raw/gone", "raw/file/child", "gone/file")
    for base in (root, tmp_path / "alias"):
        for path in (*paths, "linked/file", "top", *paths):
            assert outcome(bulk, base, path) == outcome(alone, base, path), (base, path)
    assert registered_file_size(root, "raw/file", directories) == len(b"original")
    with pytest.raises(ValueError, match="symlink"):
        registered_file_size(root, "linked/file", directories)


def test_shared_path_keeps_every_owner_in_a_stable_order() -> None:
    owners = [{"table": table, "keys": {"id": table}} for table in ("b", "a", "c")]
    refs = [reference(b"one").registered_by((owner,)) for owner in owners]
    expected = (owners[1], owners[0], owners[2])
    for ordered in (refs, refs[::-1]):
        (merged,) = unique_references(ordered)
        assert merged.registrations == expected
        assert merged == reference(b"one")


def test_conflicting_registrations_and_nonempty_restore_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="conflicting"):
        capture_files([reference(b"one"), reference(b"two")], {"data": tmp_path}, tmp_path / "a")
    (tmp_path / "file").write_bytes(b"one")
    capture_files([reference(b"one", "file")], {"data": tmp_path}, tmp_path / "b")
    with pytest.raises(ValueError, match="empty"):
        restore_files(tmp_path / "b", {"data": tmp_path})


def test_legacy_resource_locator_requires_proven_bytes_or_existing_provider_layout() -> None:
    assert (
        legacy_source_path("legacy", None, "native.json", "source.json", "a" * 64, "a" * 64)
        == "source.json"
    )
    assert (
        legacy_source_path(
            "openfootball", "commit", "native.json", "manifest.json", "a" * 64, "b" * 64
        )
        == "openfootball/commit/native.json"
    )
    with pytest.raises(RecoveryReferenceError, match="verified physical file locator"):
        legacy_source_path("unknown", None, "native.json", "manifest.json", "a" * 64, "b" * 64)


@pytest.mark.parametrize("reverse", [False, True])
def test_duplicate_references_preserve_every_registered_size_requirement(
    tmp_path: Path, reverse: bool
) -> None:
    payload = b"original"
    (tmp_path / "file").write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    refs = [FileReference("data", "file", digest, 999), FileReference("data", "file", digest)]
    if reverse:
        refs.reverse()
    report = capture_files(refs, {"data": tmp_path}, tmp_path / "capture")
    assert report["status"] == "INCOMPLETE"
    assert len(report["failures"]) == 1


def test_legacy_path_identity_is_not_treated_as_a_physical_file_checksum(tmp_path: Path) -> None:
    path = "football_data_uk/2026-2027/original.csv"
    identity = hashlib.sha256(path.encode()).hexdigest()
    ref = source_manifest_reference(tmp_path, "football_data_uk", "old-revision", path, identity)
    assert ref.sha256 is None
    assert legacy_source_path("football_data_uk", None, "E0.csv", path, identity, "a" * 64) == path


def _bound(payload: bytes) -> tuple[str, str, RawFileBinding]:
    digest = hashlib.sha256(payload).hexdigest()
    path = f"football_data_uk/2010-2011/{digest}.zip"
    identity = hashlib.sha256(path.encode()).hexdigest()
    return path, identity, RawFileBinding(path, identity, "resource-id", digest, len(payload))


def test_bound_path_digest_captures_the_resource_checksum(tmp_path: Path) -> None:
    payload = b"raw provider archive"
    path, identity, bound = _bound(payload)
    ref = source_manifest_reference(
        tmp_path, "football_data_uk", bound.sha256, path, identity, bound
    )
    assert (ref.path, ref.sha256, ref.size) == (path, bound.sha256, len(payload))
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_bytes(payload)
    assert capture_files([ref], {"data": tmp_path}, tmp_path / "ok")["status"] == "COMPLETE"
    (tmp_path / path).write_bytes(payload + b"!")
    assert capture_files([ref], {"data": tmp_path}, tmp_path / "bad")["status"] == "INCOMPLETE"


@pytest.mark.parametrize(
    "change",
    [
        {"resource_matches": False},
        {"registered_sha256": "f" * 64},
        {"registered_path": "football_data_uk/other.zip"},
        {"sha256": "e" * 64},
    ],
)
def test_bound_reference_rejects_a_binding_that_differs(tmp_path: Path, change: dict) -> None:
    from dataclasses import replace

    path, identity, bound = _bound(b"raw provider archive")
    with pytest.raises(RecoveryReferenceError, match="raw-file binding"):
        source_manifest_reference(
            tmp_path, "football_data_uk", bound.sha256, path, identity, replace(bound, **change)
        )


def test_bound_reference_rejects_manifest_v1_and_physical_registrations(tmp_path: Path) -> None:
    path, identity, bound = _bound(b"raw provider archive")
    with pytest.raises(RecoveryReferenceError):
        source_manifest_reference(
            tmp_path, "football_data_uk", f"manifest-v1:{bound.sha256}", path, identity, bound
        )
    with pytest.raises(RecoveryReferenceError):
        source_manifest_reference(
            tmp_path, "football_data_uk", bound.sha256, path, bound.sha256, bound
        )


def test_acquisition_evidence_preserves_logical_identity_and_physical_bytes(tmp_path: Path) -> None:
    evidence = FootballDataUkAcquisitionEvidenceV1(receipts=_receipts())
    stored = FootballDataUkAcquisitionEvidenceStoreV1(tmp_path).publish(evidence)
    relative = stored.path.relative_to(tmp_path).as_posix()
    ref = source_manifest_reference(
        tmp_path, "football_data_uk", evidence.sha256, relative, evidence.sha256
    )
    assert ref.sha256 == hashlib.sha256(evidence.to_bytes()).hexdigest()
    assert ref.sha256 != evidence.sha256
    assert stored.path.read_bytes() == evidence.to_bytes()
    stored.path.write_bytes(evidence.to_bytes() + b" ")
    with pytest.raises(ValueError):
        source_manifest_reference(
            tmp_path, "football_data_uk", evidence.sha256, relative, evidence.sha256
        )


def test_relocated_original_is_copied_by_checksum_with_registration_trace(tmp_path: Path) -> None:
    retained = tmp_path / "repository"
    retained.mkdir()
    payload = b"retained exact original"
    (retained / "retained.json").write_bytes(payload)
    ref = FileReference(
        "data",
        "missing/report.json",
        hashlib.sha256(payload).hexdigest(),
        len(payload),
        registrations=({"table": "sprint2_evaluation_runs", "keys": {"id": "stable-id"}},),
        source_path="retained.json",
    )
    archive = tmp_path / "capture"
    result = capture_files([ref], {"data": tmp_path / "data", "repository": retained}, archive)
    assert result["status"] == "COMPLETE"
    assert result["files"][0]["registrations"][0]["keys"]["id"] == "stable-id"
    target = tmp_path / "restored"
    restore_files(archive, {"data": target})
    assert (target / "missing/report.json").read_bytes() == payload
    assert (retained / "retained.json").read_bytes() == payload
    with pytest.raises(ValueError):
        FileReference("data", "file", None, source_path="../escape")
