"""Read-only registered-file diagnostics; case details retain full integrity checks."""

from __future__ import annotations

import os
import time as clock
from pathlib import Path
from stat import S_ISREG
from threading import Lock
from typing import Any
from uuid import UUID

from jsonschema import ValidationError
from psycopg import Connection

from football.integrity import (
    PostgresIntegrityVerifier,
    _raw_relative_path,
    verify_raw_resource_file,
)
from football.product.domain import sha256_json
from football.product.historical_manifest import verify_manifest
from football.product.identity_admission import _retained_payload
from football.product.resolution_errors import case_not_found, invalid_request
from football.storage.raw import ImmutableFileStore

RESOURCE_SELECT = """SELECT p.code,s.manifest_path,s.manifest_sha256,s.source_identity,
    s.source_revision,s.git_sha,r.id,r.provider_path,r.sha256,r.size_bytes,r.acquired_at,
    s.id,s.status,r.parse_status,r.validation_status
    FROM football.source_resources r JOIN football.source_snapshots s ON s.id=r.source_snapshot_id
    JOIN football.providers p ON p.id=s.provider_id"""


def resource_check(root: Path, row: tuple[Any, ...]) -> dict[str, Any]:
    raw = verify_raw_resource_file(root, row[6], row[0], row[4], row[7], row[8], row[9])
    if raw.status == "PASS":
        return {"status": "PASS", "path": raw.path, "reason": "EXACT_REGISTERED_BYTES"}
    try:
        payload = _retained_payload(root, row[0], row[1:11])
        if payload is not None:
            return {
                "status": "PASS",
                "path": resource_path(root, row),
                "reason": "EXACT_REGISTERED_BYTES",
            }
    except (OSError, ValueError, KeyError, TypeError, ValidationError):
        pass
    return {
        "status": "BLOCKED",
        "path": raw.path,
        "reason": "REGISTERED_BYTES_UNAVAILABLE_OR_CHECKSUM_MISMATCH",
    }


def resource_path(
    root: Path, row: tuple[Any, ...], manifests: dict[tuple[Any, ...], Any] | None = None
) -> str:
    provider, manifest, _, identity, revision, git_sha, _, path = row[:8]
    if revision.startswith("manifest-v1:"):
        version = revision.removeprefix("manifest-v1:").rsplit(":", 1)[0]
        key = (manifest, provider, identity, version)
        if manifests is None or key not in manifests:
            verified = verify_manifest(
                root, manifest, provider, identity, version, verify_resources=False
            )
            if manifests is not None:
                manifests[key] = verified
        value, digest = verified if manifests is None else manifests[key]
        if digest != row[2]:
            raise ValueError("manifest checksum mismatch")
        entries = [entry for entry in value["resources"] if entry["provider_path"] == path]
        if len(entries) != 1:
            raise ValueError("source path is not unique in manifest")
        return str(entries[0]["raw_path"])
    return f"openfootball/{git_sha}/{path}" if provider == "openfootball" else str(manifest)


def quick_resource_check(
    root: str, row: tuple[Any, ...], manifests: dict[tuple[Any, ...], Any]
) -> dict[str, Any] | None:
    """Check presence and registered size only; opening the case verifies the checksum.

    ``root`` is the resolved data directory. Paths are only stat-ed, never read,
    so a lexical containment check replaces a per-file ``realpath``.
    """
    relative: str | None = _raw_relative_path(row[0], row[4], row[7], row[8])
    try:
        try:
            if relative is None:
                raise FileNotFoundError
            status = os.lstat(contained(root, relative))
        except FileNotFoundError:
            # Like the full check, fall back to the registered manifest's layout.
            relative = resource_path(Path(root), row, manifests)
            status = os.lstat(contained(root, relative))
    except FileNotFoundError:
        return {"path": relative, "reason": "REGISTERED_FILE_MISSING"}
    except (OSError, ValueError, KeyError, TypeError, ValidationError):
        return {"path": relative, "reason": "REGISTERED_LAYOUT_UNVERIFIABLE"}
    if not S_ISREG(status.st_mode):
        return {"path": relative, "reason": "REGISTERED_PATH_NOT_A_REGULAR_FILE"}
    if status.st_size != row[9]:
        return {"path": relative, "reason": "REGISTERED_SIZE_MISMATCH"}
    return None


def contained(root: str, relative: str) -> str:
    if (
        not relative
        or relative.startswith("/")
        or "\\" in relative
        or "//" in relative
        or "/../" in f"/{relative}/"
        or "/./" in f"/{relative}/"
    ):
        raise ValueError("registered path must be a normalized relative path")
    return f"{root}/{relative}"


def data_detail(connection: Connection[Any], root: Path, case_key: str) -> dict[str, Any]:
    kind, identifier = case_key.split(":", 1)
    key = UUID(identifier)
    result: dict[str, Any]
    if kind == "resource":
        row = connection.execute(RESOURCE_SELECT + " WHERE r.id=%s", (key,)).fetchone()
        if row is None:
            raise case_not_found("source resource not found")
        check = resource_check(root, row)
        registered = {
            "provider": row[0],
            "source_snapshot_id": str(row[11]),
            "resource_id": str(key),
            "provider_path": row[7],
            "sha256": row[8],
            "size_bytes": row[9],
            "manifest_path": row[1],
            "manifest_sha256": row[2],
            "source_identity": row[3],
            "source_revision": row[4],
            "acquired_at": row[10].isoformat(),
            "snapshot_status": row[12],
            "parse_status": row[13],
            "validation_status": row[14],
        }
        datasets = connection.execute(
            """SELECT id FROM football.dataset_versions WHERE source_snapshot_id=%s
               UNION SELECT dataset_version_id FROM football.dataset_inputs
               WHERE source_resource_id=%s ORDER BY id""",
            (row[11], key),
        ).fetchall()
        files = resource_files(root, row)
        result = {
            "case_key": case_key,
            "registration": registered,
            "verification": check,
            "dependent_datasets": [str(item[0]) for item in datasets],
            "registered_files": files,
            "next_action": "Supply exact registered bytes or record an explicit disposition.",
        }
    elif kind == "dataset":
        result = dataset_detail(connection, root, key)
    else:
        raise invalid_request("unsupported missing-data case")
    result["status"] = result["verification"]["status"]
    result["recovery_methods"] = [
        "VERIFY_ORIGINAL_EVIDENCE",
        "RESTORE_EXACT_RETAINED_BYTES",
        "EXPLICIT_CASE_EXCLUSION",
        "DEFER_WITH_REASON",
    ]
    result["parity_status"] = "RECHECK_REQUIRED; EXCLUSION_DOES_NOT_ESTABLISH_FULL_DATA_PARITY"
    result["evidence_version"] = sha256_json(result)
    return result


def resource_files(root: Path, row: tuple[Any, ...]) -> list[dict[str, Any]]:
    raw = verify_raw_resource_file(root, row[6], row[0], row[4], row[7], row[8], row[9])
    files = []
    if row[4].startswith("manifest-v1:"):
        files.append(
            {"kind": "SOURCE_MANIFEST", "path": row[1], "sha256": row[2], "size_bytes": None}
        )
    try:
        path = raw.path if raw.path is not None else resource_path(root, row)
        # A wrapper manifest's entries, rather than a guessed provider path, own its layout.
        if row[4].startswith("manifest-v1:"):
            path = resource_path(root, row)
        ImmutableFileStore(root).path_for(path)
        files.append(
            {"kind": "SOURCE_RESOURCE", "path": path, "sha256": row[8], "size_bytes": row[9]}
        )
    except (OSError, ValueError, KeyError, TypeError, ValidationError):
        pass  # Only the registered manifest can reveal the raw path; never guess it.
    return files


def dataset_detail(connection: Connection[Any], root: Path, key: UUID) -> dict[str, Any]:
    row = connection.execute(
        "SELECT to_jsonb(d) FROM football.dataset_versions d WHERE id=%s", (key,)
    ).fetchone()
    if row is None:
        raise case_not_found("dataset version not found")
    inputs = connection.execute(
        "SELECT to_jsonb(i) FROM football.dataset_inputs i WHERE dataset_version_id=%s "
        "ORDER BY source_resource_id",
        (key,),
    ).fetchall()
    check = PostgresIntegrityVerifier(connection, root).verify_dataset(key).to_dict()
    files = connection.execute(
        "SELECT relative_path,physical_sha256,size_bytes FROM football.dataset_files "
        "WHERE dataset_version_id=%s ORDER BY relative_path",
        (key,),
    ).fetchall()
    return {
        "case_key": f"dataset:{key}",
        "registration": row[0],
        "inputs": [i[0] for i in inputs],
        "registered_files": [
            {
                "kind": "DATASET_MANIFEST",
                "path": row[0]["manifest_path"],
                "sha256": row[0]["manifest_sha256"],
                "size_bytes": None,
            },
            *[
                {"kind": "DATASET_FILE", "path": path, "sha256": digest, "size_bytes": size}
                for path, digest, size in files
            ],
        ],
        "reconstruction": {
            "status": "BLOCKED",
            "input_lineage_registered": bool(inputs),
            "build_spec_sha256": row[0].get("build_spec_sha256"),
            "reason": "A new immutable version requires independently approved source-backed "
            "build inputs and the existing dataset publisher; missing bytes alone "
            "do not authorize replacement or a changed historical cutoff.",
        },
        "verification": {**check, "status": "PASS" if check["status"] == "PASS" else "BLOCKED"},
        "next_action": "Recover original bytes and lineage; rebuilt outputs require a new "
        "immutable version. No automatic rebuild is permitted by this review.",
    }


_MISSING_CACHE_TTL_SECONDS = 60.0
_CACHE_LOCK = Lock()
_VERIFIED_RESOURCES: dict[str, dict[UUID, tuple[str, str, int]]] = {}
_MISSING_RESULTS_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def invalidate_missing_cache(root: Path | None = None) -> None:
    with _CACHE_LOCK:
        if root is None:
            _MISSING_RESULTS_CACHE.clear()
        else:
            _MISSING_RESULTS_CACHE.pop(str(root.resolve()), None)


def _resource_missing_items(
    connection: Connection[Any],
    resolved: str,
    retired: dict[tuple[str, UUID], tuple[str, str]],
) -> tuple[list[dict[str, Any]], bool, dict[UUID, tuple[str, str, int]]]:
    items: list[dict[str, Any]] = []
    manifests: dict[tuple[Any, ...], Any] = {}
    rows = connection.execute(RESOURCE_SELECT + " ORDER BY r.id").fetchall()
    # At production scale (218k+ immutable source_resources), skip re-statting files already
    # verified present with matching path/sha256/size in this process; small test roots always
    # re-stat every file.
    incremental = len(rows) > 500
    with _CACHE_LOCK:
        verified = dict(_VERIFIED_RESOURCES.get(resolved, {})) if incremental else {}

    newly_verified: dict[UUID, tuple[str, str, int]] = {}
    for row in rows:
        res_id, provider_path, sha256, size_bytes = row[6], row[7], row[8], row[9]
        if retired.get(("source_resources", res_id)) == (provider_path, sha256):
            continue
        if incremental and verified.get(res_id) == (provider_path, sha256, size_bytes):
            continue
        problem = quick_resource_check(resolved, row, manifests)
        if problem is not None:
            items.append(
                {
                    "case_key": f"resource:{res_id}",
                    "kind": "resource",
                    "provider": row[0],
                    "status": "BLOCKED",
                    "reason": problem["reason"],
                    "name": provider_path,
                    "verification_path": problem["path"],
                    "sha256": sha256,
                    "source_snapshot_id": str(row[11]),
                }
            )
        elif incremental:
            newly_verified[res_id] = (provider_path, sha256, size_bytes)
    return items, incremental, newly_verified


def _dataset_missing_items(
    connection: Connection[Any],
    root: Path,
    retired: dict[tuple[str, UUID], tuple[str, str]],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for key, path, digest in connection.execute(
        "SELECT id,manifest_path,manifest_sha256 FROM football.dataset_versions ORDER BY id"
    ):
        if retired.get(("dataset_versions", key)) == (path, digest):
            continue
        dataset_check = next(
            (
                item
                for item in PostgresIntegrityVerifier(connection, root).dataset_file_checks(key)
                if item.status != "PASS"
            ),
            None,
        )
        if dataset_check is not None:
            items.append(
                {
                    "case_key": f"dataset:{key}",
                    "kind": "dataset",
                    "provider": "",
                    "name": str(key),
                    "verification_path": dataset_check.path,
                    "expected_sha256": dataset_check.expected_sha256,
                    "recorded_status": dataset_check.status,
                    "status": "BLOCKED",
                    "reason": dataset_check.failure_reason,
                }
            )
    return items


def missing_cases(
    connection: Connection[Any], root: Path, *, use_cache: bool = True
) -> list[dict[str, Any]]:
    # The full registered inventory is checked; results are never inferred from an older report.
    # Listing checks presence and size so it stays interactive; hashing every
    # registered file (gigabytes) on each read timed out. Case detail hashes.
    resolved = str(root.resolve())
    now = clock.monotonic()
    if use_cache:
        with _CACHE_LOCK:
            cached = _MISSING_RESULTS_CACHE.get(resolved)
            if cached is not None and (now - cached[0]) < _MISSING_CACHE_TTL_SECONDS:
                return [dict(item) for item in cached[1]]

    retired = retired_registrations(connection)
    items, incremental, newly_verified = _resource_missing_items(connection, resolved, retired)
    items.extend(_dataset_missing_items(connection, root, retired))
    if incremental:
        with _CACHE_LOCK:
            bucket = _VERIFIED_RESOURCES.setdefault(resolved, {})
            bucket.update(newly_verified)
            _MISSING_RESULTS_CACHE[resolved] = (clock.monotonic(), [dict(i) for i in items])
    return items


def retired_registrations(
    connection: Connection[Any],
) -> dict[tuple[str, UUID], tuple[str, str]]:
    """Only recorded retirements tied to these exact registrations remove active cases."""
    ready = connection.execute(
        "SELECT to_regclass('football.recovery_scope_retirements')"
    ).fetchone()
    if not ready or not ready[0]:
        return {}
    return {
        (table, key): (path, digest)
        for table, key, path, digest in connection.execute(
            """SELECT registration_table,registration_id,registered_path,registered_sha256
               FROM football.recovery_scope_retirements
               WHERE registration_table IN ('source_resources','dataset_versions')
                 AND recorded_at<=transaction_timestamp()"""
        )
    }


def missing_page(connection: Connection[Any], root: Path, query: dict[str, Any]) -> dict[str, Any]:
    items = missing_cases(connection, root)
    dispositions = data_dispositions(connection)
    for item in items:
        item["disposition"] = dispositions.get(item["case_key"], "UNREVIEWED")
    filtered = [item for item in items if matches(item, query)]
    page, size = query.get("page", 1), query.get("page_size", 20)
    return {
        "items": filtered[(page - 1) * size : page * size],
        "page": page,
        "page_size": size,
        "total": len(filtered),
        "counts": {"BLOCKED": len(filtered)},
        "groups": [],
        "scope": "REGISTERED_FILE_PRESENCE_AND_SIZE; checksums and full dataset integrity "
        "are verified when a case is opened; recorded synthetic retirements are omitted",
    }


def data_dispositions(connection: Connection[Any]) -> dict[str, str]:
    ready = connection.execute("SELECT to_regclass('football.resolution_review_events')").fetchone()
    if not ready or not ready[0]:
        return {}
    return dict(
        connection.execute(
            "SELECT DISTINCT ON(case_key) case_key,action FROM football.resolution_review_events "
            "WHERE case_key LIKE 'resource:%' OR case_key LIKE 'dataset:%' "
            "ORDER BY case_key,recorded_at DESC,event_id DESC"
        ).fetchall()
    )


def matches(item: dict[str, Any], query: dict[str, Any]) -> bool:
    return all(
        not query.get(key) or item.get(key) == query[key] for key in ("provider", "status", "kind")
    ) and (str(query.get("q", "")).casefold() in str(item).casefold())
