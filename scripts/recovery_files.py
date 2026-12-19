"""Snapshot-bound immutable file capture; no recursive .local backup or source repair."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import threading
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from football.contracts.source import SHA256_PATTERN, validate_relative_posix_path
from football.integrity import _raw_relative_path
from football.providers.football_data_uk_evidence import FootballDataUkAcquisitionEvidenceV1
from psycopg import Connection, sql

from scripts.capture_architecture_v2_baseline import ROOT
from scripts.capture_architecture_v2_baseline import file_sha256 as digest_file


class RecoveryReferenceError(ValueError):
    """The snapshot's registered dependencies cannot describe one complete file set."""


@dataclass(frozen=True)
class FileReference:
    root: str
    path: str
    sha256: str | None
    size: int | None = None
    registrations: tuple[dict[str, Any], ...] = field(default=(), compare=False, hash=False)
    source_path: str | None = field(default=None, compare=False, hash=False)

    def __post_init__(self) -> None:
        if self.root not in ("data", "repository"):
            raise ValueError("unknown recovery root")
        validate_relative_posix_path(self.path)
        if self.source_path is not None:
            validate_relative_posix_path(self.source_path)
        if self.sha256 is not None and not SHA256_PATTERN.fullmatch(self.sha256):
            raise ValueError("invalid registered checksum")

    def registered_by(self, registrations: tuple[dict[str, Any], ...]) -> FileReference:
        """This reference with other owners. Its path and checksum are already validated, and
        validating hundreds of thousands of them again is most of a preflight's work."""
        copied = object.__new__(FileReference)
        copied.__dict__.update(self.__dict__, registrations=registrations)
        return copied


_registration_order = json.JSONEncoder(sort_keys=True).encode


def repository_source_root(default: Path) -> Path:
    """Find registered originals when application code runs from a release copy."""
    configured = os.environ.get("MATCHFORGE_RUNTIME_WORKSPACE")
    return Path(configured).resolve(strict=True) if configured else default


def protected_recovery_file(path: Path, default: Path) -> Path:
    root = repository_source_root(default)
    if root != default and not path.is_absolute():
        path = root / path
    return regular_file(root, path.absolute().relative_to(root).as_posix())


def _path_without_symlinks(root: Path, relative: str) -> Path:
    current = root
    if current.is_symlink():
        raise ValueError("symlink recovery root")
    for part in Path(relative).parts:
        current /= part
        if current.is_symlink():
            raise ValueError("symlink recovery dependency")
    return current


def regular_file(root: Path, relative: str) -> Path:
    validate_relative_posix_path(relative)
    current = _path_without_symlinks(root, relative)
    current.resolve().relative_to(root.resolve())
    if not stat.S_ISREG(current.stat().st_mode):
        raise ValueError("recovery dependency is not a regular file")
    return current


def registered_file_size(
    root: Path, relative: str, directories: dict[tuple[Path, str], str]
) -> int:
    """Size of one dependency, under the same rules as ``regular_file``.

    ``relative`` is a path a ``FileReference`` has already validated. ``directories`` keeps
    the parents already proven free of symlinks, so checking hundreds of thousands of files
    inspects each directory once, not once per file. Capture still checks every file alone.
    """
    parent, _, name = relative.rpartition("/")
    directory = directories.get((root, parent))
    if directory is None:
        directory = str(_path_without_symlinks(root, parent))
        directories[root, parent] = directory
    found = os.lstat(f"{directory}/{name}")
    if stat.S_ISLNK(found.st_mode):
        raise ValueError("symlink recovery dependency")
    if not stat.S_ISREG(found.st_mode):
        raise ValueError("recovery dependency is not a regular file")
    return found.st_size


def unique_references(references: Iterable[FileReference]) -> list[FileReference]:
    result: dict[tuple[str, str], FileReference] = {}
    for ref in references:
        key = ref.root, ref.path
        previous = result.get(key)
        if previous and previous.sha256 and ref.sha256 and previous.sha256 != ref.sha256:
            raise RecoveryReferenceError(
                f"conflicting recovery registrations: {ref.root}/{ref.path}; "
                f"{previous.sha256} != {ref.sha256}"
            )
        if (
            previous
            and previous.size is not None
            and ref.size is not None
            and previous.size != ref.size
        ):
            raise RecoveryReferenceError("conflicting recovery sizes")
        if previous:
            ref = FileReference(
                ref.root,
                ref.path,
                ref.sha256 or previous.sha256,
                previous.size if ref.size is None else ref.size,
                (*previous.registrations, *ref.registrations),
                ref.source_path or previous.source_path,
            )
        result[key] = ref
    return [
        ref
        if len(ref.registrations) < 2
        else ref.registered_by(tuple(sorted(ref.registrations, key=_registration_order)))
        for ref in sorted(result.values(), key=lambda ref: (ref.root, ref.path))
    ]


def _capture_one(
    ref: FileReference,
    roots: Mapping[str, Path],
    archive: Path,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, int]:
    try:
        source = regular_file(
            roots["repository"] if ref.source_path is not None else roots[ref.root],
            ref.source_path if ref.source_path is not None else ref.path,
        )
        target = archive / "files" / ref.root / ref.path
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        before = source.stat()
        digest = hashlib.sha256()
        copied_bytes = 0
        with source.open("rb") as src, target.open("xb") as dest:
            while chunk := src.read(1024 * 1024):
                dest.write(chunk)
                digest.update(chunk)
                copied_bytes += len(chunk)
        actual = digest.hexdigest()
        if ref.sha256 is not None and actual != ref.sha256:
            raise ValueError("registered checksum mismatch")
        if ref.size is not None and copied_bytes != ref.size:
            raise ValueError("registered size mismatch")
        after = source.stat()
        if (after.st_size, after.st_mtime_ns, after.st_ino) != (
            before.st_size,
            before.st_mtime_ns,
            before.st_ino,
        ):
            raise ValueError("source changed during capture")
        shutil.copystat(source, target, follow_symlinks=False)
        return (
            {
                **asdict(ref),
                "sha256": actual,
                "size": copied_bytes,
                "mtime_ns": before.st_mtime_ns,
                "registered_checksum": _physical_checksum_registered(ref),
            },
            None,
            copied_bytes,
        )
    except (OSError, ValueError) as error:
        return None, {**asdict(ref), "error": type(error).__name__}, 0


def capture_files(
    references: Iterable[FileReference],
    roots: Mapping[str, Path],
    archive: Path,
    *,
    on_file: Callable[[int], None] = lambda _: None,
) -> dict[str, Any]:
    refs = unique_references(references)
    archive.mkdir(parents=True, exist_ok=True, mode=0o700)
    report: dict[str, Any] = {"status": "INCOMPLETE", "files": [], "failures": []}
    lock = threading.Lock()
    workers = min(8, os.cpu_count() or 4)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for ok, err, size in pool.map(lambda r: _capture_one(r, roots, archive), refs):
            if ok is not None:
                report["files"].append(ok)
                with lock:
                    on_file(size)
            elif err is not None:
                report["failures"].append(err)
    report["files"].sort(key=lambda item: (item["root"], item["path"]))
    report["failures"].sort(key=lambda item: (item["root"], item["path"]))
    report["status"] = "INCOMPLETE" if report["failures"] else "COMPLETE"
    report["logical_bytes"] = sum(item["size"] for item in report["files"])
    with (archive / "recovery-files.json").open("x") as handle:
        json.dump(report, handle, indent=2, sort_keys=True)
        handle.write("\n")
    return report


def _verify_one_in_place(ref: FileReference, roots: Mapping[str, Path]) -> dict[str, Any] | None:
    try:
        source = regular_file(
            roots["repository"] if ref.source_path is not None else roots[ref.root],
            ref.source_path if ref.source_path is not None else ref.path,
        )
        size = source.stat().st_size
        if ref.size is not None and size != ref.size:
            raise ValueError("registered size mismatch")
        if ref.sha256 is not None and digest_file(source) != ref.sha256:
            raise ValueError("registered checksum mismatch")
        return None
    except (OSError, ValueError) as error:
        return {**asdict(ref), "error": type(error).__name__}


def verify_files_in_place(
    references: Iterable[FileReference],
    roots: Mapping[str, Path],
) -> dict[str, Any]:
    """Verify restored files directly in place without duplicating them to disk."""
    refs = unique_references(references)
    failures: list[dict[str, Any]] = []
    workers = min(8, os.cpu_count() or 4)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for err in pool.map(lambda r: _verify_one_in_place(r, roots), refs):
            if err is not None:
                failures.append(err)
    failures.sort(key=lambda item: (item["root"], item["path"]))
    return {"status": "INCOMPLETE" if failures else "COMPLETE", "failures": failures}


def _physical_checksum_registered(ref: FileReference) -> bool:
    if not ref.registrations:
        return ref.sha256 is not None
    return any(
        entry.get("checksum_kind") == "PHYSICAL" and entry.get("registered_sha256") == ref.sha256
        for entry in ref.registrations
    )


def verify_files(archive: Path) -> list[str]:
    report = json.loads(regular_file(archive, "recovery-files.json").read_text())
    if report["status"] != "COMPLETE" or report["failures"]:
        return ["incomplete recovery file closure"]
    failures = []
    for item in report["files"]:
        ref = FileReference(item["root"], item["path"], item["sha256"], item["size"])
        try:
            path = regular_file(archive, f"files/{ref.root}/{ref.path}")
            if path.stat().st_size != ref.size or digest_file(path) != ref.sha256:
                failures.append(ref.path)
        except (OSError, ValueError):
            failures.append(ref.path)
    return failures


def _restore_one(archive: Path, roots: Mapping[str, Path], item: dict[str, Any]) -> None:
    target = roots[item["root"]] / item["path"]
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    digest = hashlib.sha256()
    with (
        target.open("xb") as dest,
        regular_file(archive, f"files/{item['root']}/{item['path']}").open("rb") as src,
    ):
        while chunk := src.read(1024 * 1024):
            dest.write(chunk)
            digest.update(chunk)
    os.utime(target, ns=(item["mtime_ns"], item["mtime_ns"]))
    if digest.hexdigest() != item["sha256"]:
        raise ValueError("restored file verification failed")


def restore_files(archive: Path, roots: Mapping[str, Path]) -> None:
    failures = verify_files(archive)
    if failures:
        raise ValueError("incomplete or failed file verification")
    for root in roots.values():
        if root.is_symlink() or (root.exists() and any(root.iterdir())):
            raise ValueError("restore requires new empty roots")
    report = json.loads((archive / "recovery-files.json").read_text())
    workers = min(8, os.cpu_count() or 4)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(lambda item: _restore_one(archive, roots, item), report["files"]))


# SQL migrations and current readers define these physical dependencies. Inline
# DB payloads, provider-native keys and validation JSON pointers are not files.
FILE_COLUMNS = {
    "acquired_resources": ("raw_path", "raw_sha256", "size_bytes"),
    "dataset_versions": ("manifest_path", "manifest_sha256", None),
    "dataset_files": ("relative_path", "physical_sha256", "size_bytes"),
    "model_artifacts": ("manifest_path", "manifest_sha256", None),
    "model_artifact_files": ("relative_path", "physical_sha256", "size_bytes"),
    "baseline_forecasts": ("payload_path", "payload_sha256", None),
    "sprint2_evaluation_runs": ("report_path", "report_sha256", None),
    "resource_observation_artifacts": ("artifact_path", "artifact_sha256", None),
    "canonical_resource_resolutions": ("artifact_path", "artifact_sha256", None),
    "provider_resource_capabilities": ("artifact_path", "artifact_sha256", None),
    "provider_resource_authority": ("artifact_path", "artifact_sha256", None),
    "provider_resource_coverage": ("artifact_path", "artifact_sha256", None),
    "canonical_resource_coverage": ("artifact_path", "artifact_sha256", None),
    # Immutable official-source resources under the data root.
    "official_source_snapshots": ("raw_path", "sha256", "size_bytes"),
}


def _require_classified_columns(connection: Connection[Any]) -> None:
    known = {(table, columns[0]) for table, columns in FILE_COLUMNS.items()} | {
        ("source_snapshots", "manifest_path"),  # Provider contracts distinguish logical identities.
        ("source_resources", "provider_path"),  # Provider key, resolved from its source manifest.
        ("validation_findings", "field_path"),  # JSON pointer, not a filesystem dependency.
        ("product_history_sync_attempts", "last_resolution_path"),  # Inline decision history.
        ("product_sync_runs", "log_path"),  # Diagnostic stream; authoritative state is in the DB.
        ("product_model_evaluations", "report_uri"),
        # Discovery cache pointer: a missing file is looked up again, so not a dependency.
        ("official_source_discovery_lookups", "evidence_path"),
        # Dispositions copy the path of the registration they name; not a dependency.
        ("recovery_scope_retirements", "registered_path"),
        ("source_manifest_corrections", "registered_path"),
        ("source_manifest_raw_file_bindings", "registered_path"),
    }
    actual = set(
        connection.execute(
            "SELECT c.table_name,c.column_name FROM information_schema.columns c "
            "JOIN information_schema.tables t USING(table_catalog,table_schema,table_name) "
            "WHERE c.table_schema='football' AND t.table_type='BASE TABLE' AND "
            "(column_name LIKE %s OR column_name LIKE %s)",
            ("%\\_path", "%\\_uri"),
        ).fetchall()
    )
    if actual - known:
        raise RecoveryReferenceError(
            f"unclassified database file references: {sorted(actual - known)}"
        )


def _unresolved_reference(
    unresolved: list[dict[str, Any]] | None, registration: dict[str, Any], error: Exception
) -> None:
    if unresolved is None:
        raise error
    unresolved.append({**registration, "error": type(error).__name__, "reason": str(error)})


def _column_files(connection: Connection[Any]) -> list[FileReference]:
    references: list[FileReference] = []
    for table, (path, checksum, size) in FILE_COLUMNS.items():
        keys = connection.execute(
            "SELECT a.attname FROM pg_index i JOIN pg_attribute a "
            "ON a.attrelid=i.indrelid AND a.attnum=ANY(i.indkey) "
            "WHERE i.indrelid=%s::regclass AND i.indisprimary ORDER BY a.attnum",
            ("football." + table,),
        ).fetchall()
        key_fields = sql.SQL(",").join(
            part for (name,) in keys for part in (sql.Literal(name), sql.Identifier(name))
        )
        query = sql.SQL("SELECT jsonb_build_object({}),{},{},{} FROM football.{}").format(
            key_fields,
            sql.Identifier(path),
            sql.Identifier(checksum),
            sql.Identifier(size) if size else sql.SQL("NULL"),
            sql.Identifier(table),
        )
        for identity, relative, digest, length in connection.execute(query):
            owner = {
                "table": table,
                "keys": identity,
                "column": path,
                "registered_sha256": digest,
                "checksum_kind": "PHYSICAL",
            }
            references.append(FileReference("data", relative, digest, length, (owner,)))
    return references


def _snapshot_files(
    connection: Connection[Any], data_root: Path, unresolved: list[dict[str, Any]] | None
) -> list[FileReference]:
    references = []
    bindings = _raw_file_bindings(connection)
    for identity, provider, revision, path, digest in connection.execute(
        "SELECT s.id,p.code,s.source_revision,s.manifest_path,s.manifest_sha256 "
        "FROM football.source_snapshots s JOIN football.providers p ON p.id=s.provider_id"
    ):
        owner: dict[str, Any] = {
            "table": "source_snapshots",
            "keys": {"id": str(identity)},
            "column": "manifest_path",
            "registered_sha256": digest,
        }
        bound = bindings.get(str(identity))
        try:
            ref = source_manifest_reference(data_root, provider, revision, path, digest, bound)
            if bound is not None:
                owner["checksum_kind"] = "BOUND_RESOURCE"
                owner["source_resource_id"] = bound.source_resource_id
            else:
                owner["checksum_kind"] = (
                    "PATH_IDENTITY"
                    if ref.sha256 is None
                    else ("PHYSICAL" if ref.sha256 == digest else "LOGICAL_IDENTITY")
                )
            references.append(ref.registered_by((owner,)))
        except (OSError, ValueError, KeyError, TypeError) as error:
            _unresolved_reference(
                unresolved,
                {"registration": owner, "path": path, "sha256": digest, "size": None},
                error,
            )
    return references


def registered_files(
    connection: Connection[Any],
    data_root: Path,
    *,
    unresolved: list[dict[str, Any]] | None = None,
    repository_root: Path = ROOT,
) -> list[FileReference]:
    _require_classified_columns(connection)
    references = _column_files(connection)
    references.extend(_snapshot_files(connection, data_root, unresolved))
    references.extend(source_files(connection, data_root, unresolved=unresolved))
    for (payload,) in connection.execute(
        "SELECT record_bytes FROM football.runtime_model_registrations"
    ):
        entry = json.loads(bytes(payload))
        references.append(
            FileReference("repository", entry["artifact_uri"], entry["artifact_hash"])
        )
        for path in (*entry["evaluation_refs"], *entry["calibrator_refs"]):
            references.append(FileReference("repository", path, None))
    for (path,) in connection.execute(
        "SELECT report_uri FROM football.product_model_evaluations WHERE report_uri IS NOT NULL"
    ):
        references.append(FileReference("data", path, None))
    for (plan,) in connection.execute(
        "SELECT f.plan FROM football.resolution_file_recovery_work f "
        "JOIN football.work_items w USING(work_id) "
        "WHERE w.state IN ('PENDING','RUNNING','RETRY_WAIT')"
    ):
        references.append(
            FileReference("data", plan["recovery_path"], plan["sha256"], plan["size_bytes"])
        )
    parity = connection.execute(
        "SELECT EXISTS(SELECT 1 FROM football.resolution_parity_work)"
    ).fetchone()
    if parity and parity[0]:
        from football.product.resolution_migration import migration_report
        from football.product.resolution_parity import retained_comparisons

        report = migration_report(repository_root)
        retained = retained_comparisons(repository_root, report)
        references.extend(
            FileReference(
                "repository",
                item["source_ref"],
                item["expected_sha256"],
                item.get("expected_bytes"),
            )
            for item in retained["checks"]
        )
    return unique_references(references)


def source_files(
    connection: Connection[Any],
    root: Path,
    *,
    unresolved: list[dict[str, Any]] | None = None,
) -> list[FileReference]:
    rows = connection.execute(
        """SELECT p.code,s.manifest_path,s.manifest_sha256,s.source_revision,s.git_sha,
                  r.provider_path,r.sha256,r.size_bytes,a.raw_path,r.id,s.id
           FROM football.source_snapshots s JOIN football.providers p ON p.id=s.provider_id
           JOIN football.source_resources r ON r.source_snapshot_id=s.id
           LEFT JOIN football.acquired_resources a ON a.source_resource_id=r.id
           ORDER BY s.id,r.id"""
    )
    manifests: dict[str, Any] = {}
    refs = []
    for row in rows:
        owner = {
            "table": "source_resources",
            "keys": {"id": str(row[9])},
            "source_snapshot_id": str(row[10]),
            "provider": row[0],
            "provider_path": row[5],
            "registered_sha256": row[6],
            "checksum_kind": "PHYSICAL",
        }
        try:
            ref = _source_reference(root, row[:9], manifests)
            refs.append(ref.registered_by((owner,)))
        except (OSError, ValueError, KeyError, TypeError) as error:
            _unresolved_reference(
                unresolved, {"registration": owner, "sha256": row[6], "size": row[7]}, error
            )
    return refs


def _source_reference(root: Path, row: tuple[Any, ...], manifests: dict[str, Any]) -> FileReference:
    provider, manifest_path, manifest_hash, revision, git_sha, path, digest, size, acquired = row
    if acquired:
        return FileReference("data", acquired, digest, size)
    if revision.startswith("manifest-v1:") or provider == "statsbomb_open_data":
        return _manifest_resource(root, row, manifests)
    try:
        relative = legacy_source_path(provider, git_sha, path, manifest_path, manifest_hash, digest)
    except RecoveryReferenceError:
        raw_relative = _raw_relative_path(provider, revision, path, digest)
        if raw_relative is None:
            raise
        relative = raw_relative
    return FileReference("data", relative, digest, size)


def _manifest_resource(
    root: Path, row: tuple[Any, ...], manifests: dict[str, Any]
) -> FileReference:
    _, manifest_path, manifest_hash, _, _, path, digest, size, _ = row
    if manifest_path not in manifests:
        raw = regular_file(root, manifest_path).read_bytes()
        if hashlib.sha256(raw).hexdigest() != manifest_hash:
            raise RecoveryReferenceError("source manifest checksum mismatch")
        manifest = json.loads(raw)
        entries = {r.get("provider_path", r.get("path")): r for r in manifest["resources"]}
        if len(entries) != len(manifest["resources"]):
            raise RecoveryReferenceError("source manifest resource paths are not unique")
        manifests[manifest_path] = entries
    try:
        entry = manifests[manifest_path][path]
    except KeyError as error:
        raise RecoveryReferenceError("source manifest lacks a registered resource") from error
    if entry["sha256"] != digest or entry["size_bytes"] != size:
        raise RecoveryReferenceError("source manifest registration mismatch")
    return FileReference("data", entry["raw_path"], digest, size)


def legacy_source_path(
    provider: str,
    git_sha: str | None,
    path: str,
    manifest_path: str,
    manifest_hash: str,
    resource_hash: str,
) -> str:
    if provider == "openfootball" and git_sha:
        return f"openfootball/{git_sha}/{path}"
    if manifest_hash in (resource_hash, hashlib.sha256(manifest_path.encode()).hexdigest()):
        return manifest_path  # Legacy location; the resource checksum still binds original bytes.
    raise RecoveryReferenceError("legacy source resource lacks a verified physical file locator")


@dataclass(frozen=True)
class RawFileBinding:
    """A recorded MANIFEST_PATH_IS_RAW_RESOURCE binding (migration 202611120300)."""

    registered_path: str
    registered_sha256: str
    source_resource_id: str
    sha256: str
    size: int
    resource_matches: bool = True


def _raw_file_bindings(connection: Connection[Any]) -> dict[str, RawFileBinding]:
    """Read bindings when the table exists; databases before 202611120300 have none."""
    row = connection.execute(
        "SELECT to_regclass('football.source_manifest_raw_file_bindings')"
    ).fetchone()
    if row is None or row[0] is None:
        return {}
    return {
        str(snapshot): RawFileBinding(path, registered, str(resource), digest, size, matches)
        for snapshot, path, registered, resource, digest, size, matches in connection.execute(
            "SELECT b.source_snapshot_id,b.registered_path,b.registered_sha256,"
            "b.source_resource_id,b.resource_sha256,b.resource_size_bytes,"
            "r.sha256 IS NOT DISTINCT FROM b.resource_sha256 "
            "AND r.size_bytes IS NOT DISTINCT FROM b.resource_size_bytes "
            "FROM football.source_manifest_raw_file_bindings b "
            "LEFT JOIN football.source_resources r ON r.id=b.source_resource_id"
        )
    }


def source_manifest_reference(
    root: Path,
    provider: str,
    revision: str,
    path: str,
    digest: str,
    bound: RawFileBinding | None = None,
) -> FileReference:
    path_digest = hashlib.sha256(path.encode()).hexdigest() == digest
    if bound is not None:
        # The path digest identifies the snapshot; the bound resource checksum and size are
        # what the bytes at that path must match. Capture then verifies the copied bytes.
        if (
            not bound.resource_matches
            or revision.startswith("manifest-v1:")
            or not path_digest
            or (bound.registered_path, bound.registered_sha256) != (path, digest)
            or revision != bound.sha256
            or Path(path).stem != bound.sha256
        ):
            raise RecoveryReferenceError("raw-file binding differs from the registration")
        return FileReference("data", path, bound.sha256, bound.size)
    if not revision.startswith("manifest-v1:") and path_digest:
        # HistoricalBackfillStore originally registered a pathname identity, not a byte hash.
        # Source resource registrations still bind the original payload hashes and sizes.
        return FileReference("data", path, None)
    receipt_path = (
        f"manifests/provider=football_data_uk/acquisition_sha256={digest}/"
        "acquisition-evidence-v1.json"
    )
    if provider == "football_data_uk" and path == receipt_path:
        raw = regular_file(root, path).read_bytes()
        evidence = FootballDataUkAcquisitionEvidenceV1.from_bytes(raw)
        if evidence.sha256 != digest or revision != digest:
            raise RecoveryReferenceError("acquisition receipt identity differs from registration")
        return FileReference("data", path, hashlib.sha256(raw).hexdigest(), len(raw))
    return FileReference("data", path, digest)
