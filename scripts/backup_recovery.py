"""Complete snapshot-bound capture and explicitly isolated recovery verification."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any
from uuid import uuid4

import psycopg
from football.integrity import PostgresIntegrityVerifier
from psycopg import sql

from scripts.capture_architecture_v2_baseline import (
    ROOT,
    compare_relations,
    compose_command,
    cutoff_hash,
    repository_state,
    write_json,
)
from scripts.capture_architecture_v2_baseline import file_sha256 as digest_file
from scripts.recovery_dispositions import disposition_records
from scripts.recovery_files import (
    capture_files,
    registered_file_size,
    registered_files,
    regular_file,
    repository_source_root,
    restore_files,
    verify_files,
    verify_files_in_place,
)
from scripts.recovery_scope import (
    EMPTY_SHA256,
    GOVERNED_SCOPE,
    inventory,
    load_plan,
    quick_preflight_check,
    selected_governed_inventory,
    selected_inventory,
    validate_gaps,
    validate_governed,
)

DUMP_COMPRESS_MODES = ("0", "lz4", "zstd:1", "zstd:3", "gzip:1")
DEFAULT_DUMP_COMPRESS = "zstd:1"
DEFAULT_CAPTURE_STATEMENT_TIMEOUT_MS = 1_800_000
# Usually about a second, but a busy host can need far longer, and giving up here discards
# a backup that is already captured and uploaded.
CONTAINER_START_SECONDS = 300
_COMPRESS_FACTORS: dict[str, tuple[float, float, float]] = {
    "0": (0.85, 1.00, 1.20),
    "lz4": (0.20, 0.28, 0.40),
    "zstd:1": (0.10, 0.15, 0.25),
    "zstd:3": (0.09, 0.14, 0.23),
    "gzip:1": (0.12, 0.18, 0.28),
}


def dump_compression_mode() -> str:
    mode = os.environ.get("MATCHFORGE_BACKUP_DUMP_COMPRESS", DEFAULT_DUMP_COMPRESS).strip()
    if mode not in DUMP_COMPRESS_MODES:
        raise ValueError(f"unsupported backup dump compression mode: {mode}")
    return mode


def capture_statement_timeout_ms() -> int:
    raw = os.environ.get(
        "MATCHFORGE_BACKUP_CAPTURE_STATEMENT_TIMEOUT_MS",
        str(DEFAULT_CAPTURE_STATEMENT_TIMEOUT_MS),
    ).strip()
    value = int(raw)
    if not 60_000 <= value <= 7_200_000:
        raise ValueError("capture statement timeout must be between 60000 and 7200000 ms")
    return value


def estimate_database_dump_bytes(
    connection: psycopg.Connection[Any], compress_mode: str
) -> dict[str, int]:
    """Estimate custom-format pg_dump size from relation, TOAST and bytea catalog stats."""
    if compress_mode not in _COMPRESS_FACTORS:
        raise ValueError(f"unsupported backup dump compression mode: {compress_mode}")
    db_row = connection.execute("SELECT pg_database_size(current_database())").fetchone()
    assert db_row is not None
    physical_db_bytes = int(db_row[0])
    rows = connection.execute(
        """
        SELECT
            coalesce(pg_relation_size(c.oid), 0) AS heap_bytes,
            coalesce(pg_total_relation_size(c.reltoastrelid), 0) AS toast_bytes,
            EXISTS (
                SELECT 1 FROM pg_attribute a
                WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
                  AND a.atttypid = 'bytea'::regtype
            ) AS has_bytea
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('r', 'p')
          AND n.nspname NOT IN ('pg_catalog', 'information_schema')
        """
    ).fetchall()
    logical_uncompressed = 0.0
    for heap_bytes, toast_bytes, has_bytea in rows:
        logical_uncompressed += float(heap_bytes) * 1.0
        # PostgreSQL TOAST values are compressed on disk (~3.5x); bytea values expand 2x in hex.
        toast_factor = 7.0 if has_bytea else 3.5
        logical_uncompressed += float(toast_bytes) * toast_factor
    if logical_uncompressed <= 0:
        logical_uncompressed = float(physical_db_bytes)
    low_f, mid_f, high_f = _COMPRESS_FACTORS[compress_mode]
    return {
        "database_bytes": physical_db_bytes,
        "estimated_bytes": max(int(logical_uncompressed * mid_f), 1),
        "low_bytes": max(int(logical_uncompressed * low_f), 1),
        "high_bytes": max(int(logical_uncompressed * high_f), 1),
    }


# Capture status -> recorded recovery scope. FULL_RECOVERY ("CAPTURED") has none.
CAPTURE_SCOPES: dict[str, str | None] = {
    "CAPTURED": None,
    "CAPTURED_RECOVERABLE": "RECOVERABLE_ONLY",
    "CAPTURED_GOVERNED": GOVERNED_SCOPE,
}
# Only registrations retired as synthetic lineage may fail their reader in a governed restore.
READER_TABLES = {"DATASET": "dataset_versions", "MODEL_ARTIFACT": "model_artifacts"}


class WorkMeter:
    """Receives measured progress. This one ignores it; an Admin job records it."""

    def detail(self, text: str) -> None:
        del text

    def measure(
        self,
        done: int,
        total: int | None,
        *,
        estimated: bool = False,
        uploaded: int | None = None,
    ) -> None:
        del done, total, estimated, uploaded

    def sample(self, sampler: Callable[[], None]) -> contextlib.AbstractContextManager[None]:
        """Call ``sampler`` about once a second while the block runs."""
        del sampler
        return contextlib.nullcontext()


UNMEASURED = WorkMeter()


def stop_backends(application_name: str) -> None:
    """End a dump inside the database container; stopping its client leaves it running."""
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as control:
        control.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name=%s",
            (application_name,),
        )


def global_fingerprint() -> str:
    with psycopg.connect(
        os.environ["DATABASE_URL"], options="-c default_transaction_read_only=on"
    ) as connection:
        roles = connection.execute(
            "SELECT to_jsonb(r)::text FROM pg_authid r ORDER BY rolname"
        ).fetchall()
        spaces = connection.execute(
            "SELECT to_jsonb(t)::text FROM pg_tablespace t ORDER BY spcname"
        ).fetchall()
    return hashlib.sha256(json.dumps([roles, spaces]).encode()).hexdigest()


def require_compose_database(
    connection: psycopg.Connection[Any] | psycopg.Cursor[Any], database: str
) -> dict[str, Any]:
    query = (
        "SELECT system_identifier::text||'|'||"
        "(SELECT oid::text FROM pg_database WHERE datname=current_database()) "
        "FROM pg_control_system()"
    )
    expected = connection.execute(query).fetchone()
    actual = subprocess.check_output(
        compose_command("psql", "--dbname", database, "-Atc", query),
        cwd=ROOT,
        text=True,
        timeout=8,
    ).strip()
    if expected is None or actual != expected[0]:
        raise ValueError("dump transport differs from selected database identity")
    cluster, oid = actual.split("|")
    return {"system_identifier": cluster, "oid": int(oid), "name": database}


def recovery_estimate(
    data_root: Path,
    recovery_plan: dict[str, Any] | None = None,
    *,
    use_reviewed_estimate: bool = False,
    governed: bool = False,
) -> dict[str, Any]:
    with psycopg.connect(
        os.environ["DATABASE_URL"],
        options="-c default_transaction_read_only=on -c statement_timeout=30000",
    ) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        row = connection.execute("SELECT pg_database_size(current_database())").fetchone()
        assert row is not None
        source_root = repository_source_root(ROOT)
        extra: dict[str, Any] = {}
        if recovery_plan is not None and use_reviewed_estimate:
            checked = quick_preflight_check(connection, data_root, source_root, recovery_plan)
            referenced_files = checked["available_files"]
            referenced_bytes = checked["logical_bytes"]
            extra["preflight_unavailable"] = len(checked["unavailable"])
            extra["preflight_unavailable_sha256"] = checked["unavailable_sha256"]
            extra["preflight_excluded_sha256"] = checked["excluded_sha256"]
        elif recovery_plan is None:
            refs = registered_files(connection, data_root, repository_root=source_root)
            directories: dict[tuple[Path, str], str] = {}
            referenced_bytes = sum(
                registered_file_size(
                    data_root if ref.root == "data" else source_root, ref.path, directories
                )
                for ref in refs
            )
            referenced_files = len(refs)
        else:
            select = selected_governed_inventory if governed else selected_inventory
            selected = select(connection, data_root, recovery_plan)
            referenced_files = len(selected["references"])
            referenced_bytes = selected["logical_bytes"]
        connection.rollback()
    return {
        "referenced_files": referenced_files,
        "referenced_bytes": referenced_bytes,
        "estimated_staging_bytes": int(row[0]) + referenced_bytes,
        **extra,
    }


def capture_relation_digests(connection: psycopg.Connection[Any]) -> dict[str, Any]:
    """Compute per-table row count and order-independent 256-bit digest inside the snapshot."""
    relations = connection.execute(
        """SELECT n.nspname, c.relname
           FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
           WHERE (n.nspname='football' OR (n.nspname='public' AND c.relname='goose_db_version'))
             AND c.relkind IN ('r','p') ORDER BY n.nspname,c.relname"""
    ).fetchall()
    result: dict[str, Any] = {}
    for schema, name in relations:
        query = sql.SQL(
            "SELECT count(*)::bigint, "
            "coalesce(bit_xor(('x'||substr(d,1,16))::bit(64)::bigint),0)::text||':'||"
            "coalesce(bit_xor(('x'||substr(d,17,16))::bit(64)::bigint),0)::text||':'||"
            "coalesce(bit_xor(('x'||substr(d,33,16))::bit(64)::bigint),0)::text||':'||"
            "coalesce(bit_xor(('x'||substr(d,49,16))::bit(64)::bigint),0)::text "
            "FROM (SELECT encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex') AS d "
            "FROM {} t) s"
        ).format(sql.Identifier(schema, name))
        row = connection.execute(query).fetchone()
        assert row is not None
        result[f"{schema}.{name}"] = {"rows": int(row[0]), "sha256": str(row[1])}
    return result


def _stream_dump_and_hash(stdout: IO[bytes], dump_path: Path, digest_out: list[str]) -> None:
    digest = hashlib.sha256()
    with dump_path.open("xb") as dump:
        while chunk := stdout.read(1024 * 1024):
            dump.write(chunk)
            digest.update(chunk)
    digest_out.append(digest.hexdigest())


def _resolve_capture_refs(
    connection: psycopg.Connection[Any],
    data_root: Path,
    source_root: Path,
    recovery_plan: dict[str, Any] | None,
    governed: bool,
    report: dict[str, Any],
) -> list[Any]:
    if recovery_plan is None:
        return registered_files(connection, data_root, repository_root=source_root)
    select = selected_governed_inventory if governed else selected_inventory
    selected = select(connection, data_root, recovery_plan)
    report["recovery_scope"] = {
        "scope": GOVERNED_SCOPE if governed else "RECOVERABLE_ONLY",
        "full_recovery": False,
        "unavailable": selected["unavailable"],
        "unavailable_sha256": selected["unavailable_sha256"],
        "excluded": selected["excluded"],
        "excluded_sha256": selected["excluded_sha256"],
    }
    if governed:
        report["recovery_scope"]["governed_sha256"] = selected["governed_sha256"]
    return list(selected["references"])


def capture_recovery(
    output: Path,
    data_root: Path,
    recovery_plan: dict[str, Any] | None = None,
    *,
    governed: bool = False,
    meter: WorkMeter = UNMEASURED,
    expected_bytes: int | None = None,
) -> dict[str, Any]:
    if governed and recovery_plan is None:
        raise ValueError("a governed capture needs the owner-reviewed inventory")
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    report: dict[str, Any] = {
        "version": 1,
        "status": "INCOMPLETE",
        "repository": repository_state(),
    }
    report["capture_process_configuration"] = {
        name: os.environ[name]
        for name in (
            "API_ADDR",
            "WEB_ORIGIN",
            "FOOTBALL_DATA_ROOT",
            "MATCHFORGE_REPO_ROOT",
            "MATCHFORGE_OPERATIONAL_SYNC_INTERVAL",
            "MATCHFORGE_HISTORY_SYNC_ENABLED",
            "MATCHFORGE_HISTORY_SYNC_INTERVAL",
            "MATCHFORGE_FULL_SYNC_SCHEDULE",
            "MATCHFORGE_FOTMOB_ENABLED",
            "MATCHFORGE_PITCHAPI_ENABLED",
        )
        if name in os.environ
    }
    report["configuration_limit"] = (
        "Capture process settings, not proof of the running release configuration. "
        "Database, provider and Admin credentials must be recovered or replaced separately."
    )
    report["data_root"] = str(data_root.resolve())
    write_json(output / "recovery.json", report)
    started = time.monotonic()
    globals_before = global_fingerprint()
    capture_options = (
        f"-c default_transaction_read_only=on -c statement_timeout={capture_statement_timeout_ms()}"
    )
    with psycopg.connect(
        os.environ["DATABASE_URL"],
        options=capture_options,
        application_name="matchforge-manual-recovery-capture",
    ) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        connection.execute("SET LOCAL TIME ZONE 'UTC'")
        state = connection.execute(
            "SELECT transaction_timestamp(),pg_export_snapshot(),current_database(),version(),"
            "pg_current_wal_lsn()::text,pg_current_snapshot()::text"
        ).fetchone()
        assert state is not None
        captured_at, snapshot, database, version, snapshot_lsn, snapshot_xid = state
        report["database_identity"] = require_compose_database(connection, database)
        database_size = connection.execute("SELECT pg_database_size(current_database())").fetchone()
        assert database_size is not None
        report["database_size_bytes"] = database_size[0]
        database_owner = connection.execute(
            "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database()"
        ).fetchone()
        assert database_owner is not None
        report.update(
            captured_at=captured_at.isoformat(),
            snapshot=snapshot,
            snapshot_lsn=snapshot_lsn,
            snapshot_xid=snapshot_xid,
            database=database,
            postgres_version=version,
            database_owner=database_owner[0],
        )
        meter.detail("Validating recovery inventory and registered files")
        source_root = repository_source_root(ROOT)
        refs = _resolve_capture_refs(
            connection, data_root, source_root, recovery_plan, governed, report
        )
        compress_mode = dump_compression_mode()
        report["dump_compress"] = compress_mode
        t_globals = time.monotonic()
        with (output / "globals.sql").open("xb") as globals_file:
            subprocess.run(
                compose_command("pg_dumpall", "--globals-only"),
                cwd=ROOT,
                stdout=globals_file,
                stderr=subprocess.PIPE,
                check=True,
                timeout=60,
            )
        timings: dict[str, float] = {"capturing_globals": round(time.monotonic() - t_globals, 3)}
        dump_client = "matchforge-backup-dump-" + uuid4().hex
        dump_path, copied = output / "database.dump", [0]
        dump_digest: list[str] = []

        def measure_capture() -> None:
            size = dump_path.stat().st_size if dump_path.exists() else 0
            meter.measure(size + sum(copied), expected_bytes, estimated=True)

        t_dump = time.monotonic()
        meter.detail("Dumping database snapshot")
        with meter.sample(measure_capture):
            process = subprocess.Popen(
                compose_command(
                    "pg_dump",
                    "--dbname",
                    database,
                    "--format=custom",
                    f"--compress={compress_mode}",
                    "--snapshot",
                    snapshot,
                    forward_env=("PGAPPNAME", "PGOPTIONS"),
                ),
                cwd=ROOT,
                env={
                    **os.environ,
                    "PGAPPNAME": dump_client,
                    "PGOPTIONS": "-c lock_timeout=30000",
                },
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            assert process.stdout is not None
            writer = threading.Thread(
                target=_stream_dump_and_hash,
                args=(process.stdout, dump_path, dump_digest),
                daemon=True,
            )
            writer.start()
            try:
                meter.detail("Computing table integrity digests")
                t_rel = time.monotonic()
                report["relations"] = capture_relation_digests(connection)
                timings["capturing_relations"] = round(time.monotonic() - t_rel, 3)
                prior_cutoffs = connection.execute(
                    "SELECT min(football_cutoff),min(knowledge_cutoff) "
                    "FROM football.product_forecasts"
                ).fetchone()
                cutoffs = {
                    captured_at,
                    *(value for value in (prior_cutoffs or ()) if value is not None),
                }
                report["cutoffs"] = {
                    cutoff.isoformat(): cutoff_hash(connection, cutoff)
                    for cutoff in sorted(cutoffs)
                }
                meter.detail(f"Capturing registered files ({len(refs)} files)")
                t_files = time.monotonic()
                report["files"] = capture_files(
                    refs,
                    {"data": data_root, "repository": source_root},
                    output,
                    on_file=copied.append,
                )
                timings["capturing_files"] = round(time.monotonic() - t_files, 3)
                if recovery_plan is not None:
                    report["artifact_reader_results"] = artifact_reader_results(
                        connection, output / "files/data"
                    )
                report["extensions"] = connection.execute(
                    "SELECT extname,extversion FROM pg_extension ORDER BY extname"
                ).fetchall()
                if process.poll() is None:
                    meter.detail("Finishing database snapshot dump")
                if process.wait(timeout=3600) != 0:
                    raise RuntimeError("database snapshot dump failed")
                writer.join(timeout=60)
                if not dump_digest:
                    raise RuntimeError("database snapshot dump stream failed")
                timings["capturing_dump"] = round(time.monotonic() - t_dump, 3)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=30)
                    stop_backends(dump_client)
                writer.join(timeout=10)
        connection.rollback()
    if global_fingerprint() != globals_before:
        raise ValueError("global database metadata changed during capture; retry manually")
    report["global_metadata_fingerprint"] = globals_before
    meter.detail("Archiving application code and recording checksums")
    t_archive = time.monotonic()
    # The repository archive supplies exact code, migrations, schemas, locks and
    # example configuration. Local credentials must be recovered separately.
    with (output / "application.tar").open("xb") as application:
        subprocess.run(["git", "archive", "HEAD"], cwd=ROOT, stdout=application, check=True)
    timings["capturing_archive"] = round(time.monotonic() - t_archive, 3)
    report["checksums"] = {
        "database.dump": dump_digest[0],
        "globals.sql": digest_file(output / "globals.sql"),
        "application.tar": digest_file(output / "application.tar"),
        "recovery-files.json": digest_file(output / "recovery-files.json"),
    }
    report["components"] = {
        name: {
            "bytes": (output / name).stat().st_size,
            "sha256": digest,
        }
        for name, digest in report["checksums"].items()
    }
    report["components"]["registered_files"] = {
        "count": len(report["files"]["files"]),
        "bytes": report["files"]["logical_bytes"],
    }
    report["verification_status"] = "PENDING"
    report["stage_timings"] = timings
    report["duration_seconds"] = time.monotonic() - started
    if report["files"]["status"] == "COMPLETE":
        report["status"] = (
            "CAPTURED_GOVERNED"
            if governed
            else "CAPTURED_RECOVERABLE"
            if recovery_plan is not None
            else "CAPTURED"
        )
    report["restore_verified"] = False
    write_json(output / "recovery.json", report)
    return report


def _verify_capture_scope(report: dict[str, Any]) -> None:
    scope = report.get("recovery_scope")
    if CAPTURE_SCOPES[report["status"]] != (scope["scope"] if scope is not None else None):
        raise ValueError("recovery scope does not match capture status")
    if scope is None:
        return
    validate_gaps(scope, scope["scope"])
    if scope["full_recovery"] is not False:
        raise ValueError("a scoped capture cannot claim full recovery")
    if scope["scope"] == GOVERNED_SCOPE:
        validate_governed(scope)


def verify_capture(
    root: Path, *, allow_recoverable: bool = False, allow_governed: bool = False
) -> dict[str, Any]:
    report: dict[str, Any] = json.loads(regular_file(root, "recovery.json").read_text())
    accepted = {"CAPTURED"}
    if allow_recoverable:
        accepted.add("CAPTURED_RECOVERABLE")
    if allow_governed:
        accepted.add("CAPTURED_GOVERNED")
    if report["version"] != 1 or report["status"] not in accepted:
        raise ValueError("incomplete or unsupported recovery capture")
    _verify_capture_scope(report)
    if verify_files(root):
        raise ValueError("recovery file verification failed")
    required = {"database.dump", "globals.sql", "application.tar", "recovery-files.json"}
    if set(report["checksums"]) != required:
        raise ValueError("incomplete recovery checksums")
    for name, digest in report["checksums"].items():
        if digest_file(regular_file(root, name)) != digest:
            raise ValueError("recovery checksum verification failed")
    return report


def artifact_reader_results(
    connection: psycopg.Connection[Any], data_root: Path
) -> list[dict[str, object]]:
    verifier = PostgresIntegrityVerifier(connection, data_root)
    results = []
    for (identity,) in connection.execute("SELECT id FROM football.dataset_versions ORDER BY id"):
        results.append(verifier.verify_dataset(identity).to_dict())
    for (identity,) in connection.execute("SELECT id FROM football.model_artifacts ORDER BY id"):
        results.append(verifier.verify_model_artifact(identity).to_dict())
    return results


RELOCATED_EVIDENCE = ".recovered-evidence"


def restore_application(archive: Path, repository: Path) -> dict[str, str]:
    """Restore regular tracked files only; never follow archive links or lose evidence.

    A record may register an older version of a tracked file. When the current
    application file has the same path, the retained bytes move unchanged to a
    content-addressed path and the returned locations map their checksum to it.
    """
    from football.contracts.source import validate_relative_posix_path

    relocated: dict[str, str] = {}
    with tarfile.open(archive / "application.tar") as application:
        for member in application.getmembers():
            name = member.name.rstrip("/")
            validate_relative_posix_path(name)
            if not (member.isfile() or member.isdir()):
                raise ValueError("application archive contains a link or special file")
            if name == RELOCATED_EVIDENCE or name.startswith(RELOCATED_EVIDENCE + "/"):
                raise ValueError("application archive uses the relocated evidence path")
        for member in application.getmembers():
            target = repository / member.name
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True, mode=0o700)
                continue
            source = application.extractfile(member)
            assert source is not None
            with source:
                payload = source.read()
            if target.exists():
                existing = regular_file(repository, member.name)
                retained = digest_file(existing)
                if hashlib.sha256(payload).hexdigest() == retained:
                    continue
                location = f"{RELOCATED_EVIDENCE}/{retained}"
                kept = repository / location
                kept.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                if kept.exists():
                    if digest_file(regular_file(repository, location)) != retained:
                        raise ValueError("relocated evidence conflicts with retained evidence")
                    existing.unlink()
                else:
                    existing.rename(kept)
                relocated[retained] = location
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with target.open("xb") as output:
                output.write(payload)
            target.chmod(member.mode & 0o777)
    return relocated


def verify_artifact_readers(connection: psycopg.Connection[Any], data_root: Path) -> dict[str, int]:
    verifier = PostgresIntegrityVerifier(connection, data_root)
    counts = {"datasets": 0, "models": 0}
    for (identity,) in connection.execute("SELECT id FROM football.dataset_versions ORDER BY id"):
        if verifier.verify_dataset(identity).status != "PASS":
            raise ValueError("restored dataset is incompatible with its registered reader")
        counts["datasets"] += 1
    for (identity,) in connection.execute("SELECT id FROM football.model_artifacts ORDER BY id"):
        if verifier.verify_model_artifact(identity).status != "PASS":
            raise ValueError("restored model is incompatible with its registered reader")
        counts["models"] += 1
    return counts


# The comment prefix the storage lifecycle accepts for a registered disposable database.
DISPOSABLE_MARKER_PREFIX = "matchforge-disposable-test-database:v1:"

_SELF_AUTHORITATIVE_SQL = """
SELECT EXISTS (SELECT 1 FROM football.storage_protections p
  WHERE p.backend='postgres' AND p.role='AUTHORITATIVE_OPERATING_DATABASE'
  AND p.identity->>'system_identifier'=%s
  AND (p.identity->>'oid')::bigint=(SELECT oid FROM pg_database WHERE datname=current_database()))
"""

_REGISTER_RESTORE_SQL = """
INSERT INTO football.storage_lifecycle_resources(identity_key, resource_class, backend, identity,
  location, owner_kind, owner_ref, created_at, last_activity_at)
VALUES (%s, 'TEST_DATABASE', 'postgres', %s, %s, 'RESTORE_VERIFICATION', %s,
  clock_timestamp(), clock_timestamp())
"""


def register_restore_database(control: psycopg.Connection[Any], database: str) -> bool:
    """Record a new restore-test database for the five-hour lifecycle cleanup.

    ``verify_restore`` drops the database in ``finally``; a killed process cannot. The
    record binds the cluster, OID and name to a fresh marker and to this process (host,
    PID, start time), so the lifecycle cleanup can drop the database once this process
    has verifiably exited. Registration happens only on the authoritative operating
    database, where the cleanup reads its registry; elsewhere it returns ``False``.
    """
    row = control.execute(
        "SELECT system_identifier::text, "
        "to_regclass('football.storage_lifecycle_resources') IS NOT NULL FROM pg_control_system()"
    ).fetchone()
    if row is None or not row[1]:
        return False
    cluster = str(row[0])
    if control.execute(_SELF_AUTHORITATIVE_SQL, (cluster,)).fetchone() != (True,):
        return False
    found = control.execute(
        "SELECT oid::bigint FROM pg_database WHERE datname=%s", (database,)
    ).fetchone()
    if found is None:
        raise ValueError("restore database disappeared before registration")
    oid = int(found[0])
    marker = DISPOSABLE_MARKER_PREFIX + hashlib.sha256(os.urandom(32)).hexdigest()
    started = subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(os.getpid())], capture_output=True, text=True, check=True
    ).stdout
    owner = {
        "host": socket.gethostname(),
        "pid": os.getpid(),
        "process_started": " ".join(started.split()),
        "marker": marker,
    }
    key = f"postgres:{cluster}:{oid}"
    control.execute(
        sql.SQL("COMMENT ON DATABASE {} IS {}").format(
            sql.Identifier(database), sql.Literal(marker)
        )
    )
    with control.transaction():
        control.execute(
            _REGISTER_RESTORE_SQL,
            (
                key,
                json.dumps({"system_identifier": cluster, "oid": oid, "database": database}),
                f"{cluster}/{database}",
                json.dumps(owner),
            ),
        )
        control.execute(
            "INSERT INTO football.storage_lifecycle_events(identity_key, event, detail) "
            "VALUES (%s, 'REGISTERED', %s)",
            (key, json.dumps({"owner_kind": "RESTORE_VERIFICATION"})),
        )
    return True


def measured_restore(
    dump: IO[bytes], meter: WorkMeter, part: int, parts: int
) -> contextlib.AbstractContextManager[None]:
    """Measure pg_restore by how far it has read the dump it shares with this process."""
    size = os.fstat(dump.fileno()).st_size

    def measure() -> None:
        meter.measure(part * size + os.lseek(dump.fileno(), 0, os.SEEK_CUR), parts * size)

    return meter.sample(measure)


def verify_restore(
    root: Path,
    destination: Path,
    *,
    allow_recoverable: bool = False,
    allow_governed: bool = False,
    meter: WorkMeter = UNMEASURED,
    restores: int = 1,
) -> dict[str, Any]:
    meter.detail("Checking the files read back from the destination")
    report = verify_capture(
        root, allow_recoverable=allow_recoverable, allow_governed=allow_governed
    )
    require_restore_storage(report, root, destination)
    destination.mkdir(parents=True, exist_ok=False, mode=0o700)
    restore_files(root, {"data": destination / "data", "repository": destination / "repository"})
    relocated = restore_application(root, destination / "repository")
    if restores >= 2 and shutil.which("docker"):
        unified = _try_unified_docker_restore(root, destination, report, relocated, meter)
        if unified is not None:
            write_json(destination / "verification.json", unified)
            return unified
    database = "football_restore_test_" + uuid4().hex
    started = time.monotonic()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as control:
        if database == control.info.dbname:
            raise ValueError("restore target equals source database")
        # New random database only; there is no caller-supplied operating target.
        control.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(database))
        )
        try:
            if not register_restore_database(control, database):
                print(
                    "restore verification: no lifecycle registry; a database left by a "
                    "killed run needs owner disposition",
                    file=sys.stderr,
                )
            meter.detail("Loading the backup into an isolated test database")
            with (
                (root / "database.dump").open("rb") as dump,
                measured_restore(dump, meter, 0, restores),
            ):
                subprocess.run(
                    compose_command(
                        "pg_restore",
                        "--dbname",
                        database,
                        "--exit-on-error",
                        "--no-owner",
                        "--no-acl",
                    ),
                    cwd=ROOT,
                    stdin=dump,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    check=True,
                    timeout=3600,
                )
            meter.detail("Comparing every restored row and file with the original")
            params = psycopg.conninfo.make_conninfo(os.environ["DATABASE_URL"], dbname=database)
            with psycopg.connect(params) as restored:
                restored.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                restored.execute("SET LOCAL TIME ZONE 'UTC'")
                relations = capture_relation_digests(restored)
                cutoffs = {
                    cutoff: cutoff_hash(restored, datetime.fromisoformat(cutoff))
                    for cutoff in report["cutoffs"]
                }
                extensions = restored.execute(
                    "SELECT extname,extversion FROM pg_extension ORDER BY extname"
                ).fetchall()
                if (
                    compare_relations(report["relations"], relations)
                    or compare_relations(report["cutoffs"], cutoffs)
                    or [list(row) for row in extensions] != report["extensions"]
                ):
                    raise ValueError("restored database verification failed")
                artifact_readers = verify_restored_dependencies(
                    restored, destination, report, relocated
                )
        finally:
            if not re.fullmatch(r"football_restore_test_[0-9a-f]{32}", database):
                raise ValueError("unsafe restore database")
            control.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database))
            )
    scope = report.get("recovery_scope") or {}
    result = {
        "status": {
            None: "PASS",
            "RECOVERABLE_ONLY": "PASS_RECOVERABLE",
            GOVERNED_SCOPE: "PASS_GOVERNED_SCOPE",
        }[scope.get("scope")],
        "full_recovery": False,
        "unavailable_dependencies": len(scope.get("unavailable", [])),
        "database_isolated": True,
        "duration_seconds": time.monotonic() - started,
        "verified_at": datetime.now(UTC).isoformat(),
        "global_role_restore": "NOT_RUN: apply globals only to a new isolated cluster",
        "registered_artifact_readers": artifact_readers,
    }
    if scope.get("scope") == GOVERNED_SCOPE:
        result["excluded_dependencies"] = len(scope["excluded"])
        result["governed_sha256"] = scope["governed_sha256"]
    write_json(destination / "verification.json", result)
    return result


def _globals_sql_for_bootstrap_role(globals_path: Path, bootstrap_role: str) -> bytes:
    """Comment out CREATE ROLE for the already-initialized bootstrap superuser.

    PostgreSQL 16+ pg_dumpall emits ``GRANT ... GRANTED BY <bootstrap_role>`` which requires
    the isolated cluster to be initialized with that same bootstrap superuser; commenting out
    only the redundant ``CREATE ROLE <bootstrap_role>;`` keeps ``ALTER ROLE`` and ``ON_ERROR_STOP``.
    """
    lines: list[str] = []
    targets = {f"CREATE ROLE {bootstrap_role};", f'CREATE ROLE "{bootstrap_role}";'}
    for line in globals_path.read_text(encoding="utf-8").splitlines(keepends=True):
        if line.strip() in targets:
            lines.append(f"-- bootstrap superuser already exists: {bootstrap_role}\n")
        else:
            lines.append(line)
    return "".join(lines).encode("utf-8")


def _restore_container_connect_kwargs(
    container: str, sock_dir: str, admin: str, dbname: str, use_tcp: bool
) -> dict[str, Any]:
    """Build psycopg connect kwargs for the isolated restore container."""
    options = f"-c statement_timeout={capture_statement_timeout_ms()}"
    if not use_tcp:
        return {"host": sock_dir, "user": admin, "dbname": dbname, "options": options}
    mapped = subprocess.check_output(
        ["docker", "port", container, "5432/tcp"], text=True, timeout=15
    ).strip()
    port = int(mapped.splitlines()[0].rsplit(":", 1)[-1])
    return {"host": "127.0.0.1", "port": port, "user": admin, "dbname": dbname, "options": options}


def _try_unified_docker_restore(
    root: Path,
    destination: Path,
    report: dict[str, Any],
    relocated: dict[str, str],
    meter: WorkMeter,
) -> dict[str, Any] | None:
    """Run one parallel isolated Docker restore (globals + data + verification)."""
    import tempfile

    try:
        source = subprocess.check_output(
            [str(ROOT / "scripts/compose.sh"), "ps", "-q", "postgres"],
            cwd=ROOT,
            text=True,
            timeout=15,
            stderr=subprocess.DEVNULL,
        ).strip()
        if not source:
            return None
        image = subprocess.check_output(
            ["docker", "inspect", "--format", "{{.Image}}", source],
            text=True,
            timeout=15,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None
    meter.detail("Restoring roles, ownership and database in an isolated container")
    container = "matchforge-backup-restore-" + uuid4().hex
    admin = str(report.get("database_owner") or ("recovery_drill_" + uuid4().hex))
    command = ["docker", "exec", container]
    jobs = str(min(max(os.cpu_count() or 2, 2), 4))
    started = time.monotonic()
    use_tcp = sys.platform == "darwin"
    with tempfile.TemporaryDirectory(prefix="mf-pgsock-") as sock_dir:
        os.chmod(sock_dir, 0o777)
        network_args = (
            ["--publish", "127.0.0.1::5432"]
            if use_tcp
            else ["--network", "none", "-v", f"{Path(sock_dir).resolve()}:/var/run/postgresql"]
        )
        try:
            subprocess.run(
                [
                    "docker",
                    "run",
                    "--detach",
                    "--pull=never",
                    "--name",
                    container,
                    *network_args,
                    "-v",
                    f"{root.resolve()}:/backup:ro",
                    "--env",
                    "POSTGRES_HOST_AUTH_METHOD=trust",
                    "--env",
                    f"POSTGRES_USER={admin}",
                    "--env",
                    "POSTGRES_DB=postgres",
                    image,
                    "-c",
                    "fsync=off",
                    "-c",
                    "synchronous_commit=off",
                    "-c",
                    "full_page_writes=off",
                    "-c",
                    "maintenance_work_mem=512MB",
                    "-c",
                    "max_wal_size=4GB",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=True,
                timeout=CONTAINER_START_SECONDS,
            )
            wait_for_restore_cluster(command, admin)
            subprocess.run(
                [
                    "docker",
                    "exec",
                    "-i",
                    container,
                    "psql",
                    "-U",
                    admin,
                    "-d",
                    "postgres",
                    "-v",
                    "ON_ERROR_STOP=1",
                ],
                input=_globals_sql_for_bootstrap_role(root / "globals.sql", admin),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=True,
                timeout=120,
            )
            subprocess.run(
                [
                    *command,
                    "pg_restore",
                    "-U",
                    admin,
                    "-d",
                    "template1",
                    "--create",
                    "--exit-on-error",
                    f"--jobs={jobs}",
                    "/backup/database.dump",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=True,
                timeout=3600,
            )
            meter.detail("Comparing every restored row and file with the original")
            verify_cluster_catalog(command, admin, report)
            connect_kwargs = _restore_container_connect_kwargs(
                container, sock_dir, admin, report["database"], use_tcp
            )
            with psycopg.connect(**connect_kwargs) as restored:
                restored.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                restored.execute("SET LOCAL TIME ZONE 'UTC'")
                relations = capture_relation_digests(restored)
                cutoffs = {
                    cutoff: cutoff_hash(restored, datetime.fromisoformat(cutoff))
                    for cutoff in report["cutoffs"]
                }
                extensions = restored.execute(
                    "SELECT extname,extversion FROM pg_extension ORDER BY extname"
                ).fetchall()
                if (
                    compare_relations(report["relations"], relations)
                    or compare_relations(report["cutoffs"], cutoffs)
                    or [list(row) for row in extensions] != report["extensions"]
                ):
                    raise ValueError("restored database verification failed")
                artifact_readers = verify_restored_dependencies(
                    restored, destination, report, relocated
                )
        finally:
            cleanup = subprocess.run(
                ["docker", "rm", "--force", "--volumes", container],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if cleanup.returncode and "No such container" not in cleanup.stderr:
                cleanup.check_returncode()
    duration = time.monotonic() - started
    scope = report.get("recovery_scope") or {}
    result: dict[str, Any] = {
        "status": {
            None: "PASS",
            "RECOVERABLE_ONLY": "PASS_RECOVERABLE",
            GOVERNED_SCOPE: "PASS_GOVERNED_SCOPE",
        }[scope.get("scope")],
        "full_recovery": False,
        "unavailable_dependencies": len(scope.get("unavailable", [])),
        "database_isolated": True,
        "duration_seconds": duration,
        "verified_at": datetime.now(UTC).isoformat(),
        "global_role_restore": {
            "status": "PASS",
            "network": "127.0.0.1" if use_tcp else "none",
            "globals_applied": True,
            "original_ownership_restored": True,
            "duration_seconds": duration,
        },
        "registered_artifact_readers": artifact_readers,
    }
    if scope.get("scope") == GOVERNED_SCOPE:
        result["excluded_dependencies"] = len(scope["excluded"])
        result["governed_sha256"] = scope["governed_sha256"]
    return result


def verify_cluster_restore(
    root: Path, report: dict[str, Any], meter: WorkMeter = UNMEASURED
) -> dict[str, Any]:
    """Replay global roles and original ownership outside the source cluster."""
    meter.detail("Restoring roles and ownership in a separate database server")
    source = subprocess.check_output(
        [str(ROOT / "scripts/compose.sh"), "ps", "-q", "postgres"], cwd=ROOT, text=True, timeout=15
    ).strip()
    image = subprocess.check_output(
        ["docker", "inspect", "--format", "{{.Image}}", source], text=True, timeout=15
    ).strip()
    container = "matchforge-backup-restore-" + uuid4().hex
    admin = str(report.get("database_owner") or ("recovery_drill_" + uuid4().hex))
    command = ["docker", "exec", container]
    started = time.monotonic()
    try:
        subprocess.run(
            [
                "docker",
                "run",
                "--detach",
                "--pull=never",
                "--name",
                container,
                "--network",
                "none",
                "--env",
                "POSTGRES_HOST_AUTH_METHOD=trust",
                "--env",
                f"POSTGRES_USER={admin}",
                "--env",
                "POSTGRES_DB=postgres",
                image,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            check=True,
            timeout=CONTAINER_START_SECONDS,
        )
        wait_for_restore_cluster(command, admin)
        subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                container,
                "psql",
                "-U",
                admin,
                "-d",
                "postgres",
                "-v",
                "ON_ERROR_STOP=1",
            ],
            input=_globals_sql_for_bootstrap_role(root / "globals.sql", admin),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            check=True,
            timeout=120,
        )
        with (
            (root / "database.dump").open("rb") as dump,
            measured_restore(dump, meter, 1, 2),
        ):
            subprocess.run(
                [
                    "docker",
                    "exec",
                    "-i",
                    container,
                    "pg_restore",
                    "-U",
                    admin,
                    "-d",
                    "template1",
                    "--create",
                    "--exit-on-error",
                ],
                stdin=dump,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=True,
                timeout=3600,
            )
        verify_cluster_catalog(command, admin, report)
    finally:
        cleanup = subprocess.run(
            ["docker", "rm", "--force", "--volumes", container],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if cleanup.returncode and "No such container" not in cleanup.stderr:
            cleanup.check_returncode()
    return {
        "status": "PASS",
        "network": "none",
        "globals_applied": True,
        "original_ownership_restored": True,
        "duration_seconds": time.monotonic() - started,
    }


def wait_for_restore_cluster(command: list[str], admin: str) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        ready = subprocess.run(
            [*command, "pg_isready", "-h", "127.0.0.1", "-U", admin, "-d", "postgres"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        if ready.returncode == 0:
            return
        time.sleep(0.2)
    raise ValueError("isolated PostgreSQL did not become ready")


def verify_cluster_catalog(command: list[str], admin: str, report: dict[str, Any]) -> None:
    expected = {name: item["rows"] for name, item in report["relations"].items()}
    counts = (
        sql.SQL(" UNION ALL ")
        .join(
            sql.SQL("SELECT {}::text AS name,count(*) AS rows FROM {}").format(
                sql.Literal(name), sql.Identifier(*name.split(".", 1))
            )
            for name in sorted(expected)
        )
        .as_string(None)
    )
    query = (
        "SELECT json_build_object('owner',pg_get_userbyid(datdba),"
        "'extensions',(SELECT json_agg(json_build_array(extname,extversion) ORDER BY extname)"
        " FROM pg_extension),'counts',(SELECT json_object_agg(name,rows) FROM ("
        + counts
        + ") restored)) FROM pg_database WHERE datname=current_database()"
    )
    metadata = json.loads(
        subprocess.check_output(
            [
                *command,
                "psql",
                "-U",
                admin,
                "-d",
                report["database"],
                "-At",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                query,
            ],
            text=True,
            timeout=600,
        )
    )
    if (
        metadata["owner"] != report["database_owner"]
        or metadata["extensions"] != [list(row) for row in report["extensions"]]
        or metadata["counts"] != expected
    ):
        raise ValueError("isolated cluster ownership, extensions or relation counts differ")


def verify_restored_dependencies(
    connection: psycopg.Connection[Any],
    destination: Path,
    report: dict[str, Any],
    relocated: dict[str, str] | None = None,
) -> dict[str, Any]:
    locations = relocated or {}
    scope = report.get("recovery_scope")
    if scope is not None and scope["scope"] == GOVERNED_SCOPE:
        return verify_governed_dependencies(connection, destination, report, locations)
    if scope is not None:
        selected = inventory(
            connection, destination / "data", destination / "repository", locations
        )
        if selected["unavailable_sha256"] != scope["unavailable_sha256"] or selected[
            "excluded_sha256"
        ] != scope.get("excluded_sha256", EMPTY_SHA256):
            raise ValueError("restored unavailable dependencies differ from the captured inventory")
        readers = artifact_reader_results(connection, destination / "data")
        if readers != report["artifact_reader_results"]:
            raise ValueError("restored artifact reader results differ from the captured results")
        return {"results": readers, "full_recovery": False}
    refs = [
        replace(ref, source_path=locations[ref.sha256])
        if ref.root == "repository" and ref.sha256 in locations
        else ref
        for ref in registered_files(
            connection, destination / "data", repository_root=destination / "repository"
        )
    ]
    verified = verify_files_in_place(
        refs,
        {"data": destination / "data", "repository": destination / "repository"},
    )
    if verified["status"] != "COMPLETE":
        raise ValueError("restored snapshot-to-file verification failed")
    return verify_artifact_readers(connection, destination / "data")


def verify_governed_dependencies(
    connection: psycopg.Connection[Any],
    destination: Path,
    report: dict[str, Any],
    locations: dict[str, str],
) -> dict[str, Any]:
    """Restored governed scope: no gap, the same approved exclusions, every original intact."""
    scope = report["recovery_scope"]
    roots = {"data": destination / "data", "repository": destination / "repository"}
    selected = inventory(connection, roots["data"], roots["repository"], locations)
    if (
        selected["unavailable"]
        or selected["excluded_sha256"] != scope["excluded_sha256"]
        or selected["governed_sha256"] != scope["governed_sha256"]
    ):
        raise ValueError("restored governed scope differs from the captured approvals")
    verified = verify_files_in_place(selected["references"], roots)
    if verified["status"] != "COMPLETE":
        raise ValueError("restored snapshot-to-file verification failed")
    readers = artifact_reader_results(connection, roots["data"])
    if readers != report["artifact_reader_results"]:
        raise ValueError("restored artifact reader results differ from the captured results")
    retired = {
        key
        for key, record in disposition_records(connection).items()
        if record["disposition"] == "SYNTHETIC_TEST_LINEAGE"
    }
    for result in readers:
        table = READER_TABLES[str(result["artifact_kind"])]
        if result["status"] != "PASS" and (table, str(result["artifact_id"])) not in retired:
            raise ValueError(
                "a restored artifact outside the governed exclusions failed its reader"
            )
    return {
        "results": readers,
        "full_recovery": False,
        "verified_files": len(selected["references"]),
        "excluded_dependencies": len(selected["excluded"]),
        "governed_sha256": selected["governed_sha256"],
    }


def require_restore_storage(report: dict[str, Any], root: Path, destination: Path) -> None:
    configured = Path(os.environ.get("FOOTBALL_DATA_ROOT", str(ROOT / ".local/football-data")))
    if destination.resolve().is_relative_to(configured.resolve()):
        raise ValueError("isolated restore must be outside the operating data root")
    source = report.get("data_root")
    if source and destination.resolve().is_relative_to(Path(source).resolve()):
        raise ValueError("isolated restore must be outside the source data root")
    parent = destination.parent
    while not parent.exists():
        parent = parent.parent
    required = report["files"]["logical_bytes"] + report.get(
        "database_size_bytes", (root / "database.dump").stat().st_size
    )
    if shutil.disk_usage(parent).free < required:
        raise ValueError("insufficient storage for the isolated restore estimate")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    capture = sub.add_parser("capture")
    capture.add_argument("--output", type=Path, required=True)
    capture.add_argument("--data-root", type=Path, required=True)
    capture.add_argument("--recoverable-inventory", type=Path)
    capture.add_argument("--governed", action="store_true")
    restore = sub.add_parser("verify-restore")
    restore.add_argument("--capture", type=Path, required=True)
    restore.add_argument("--destination", type=Path, required=True)
    restore.add_argument("--allow-recoverable", action="store_true")
    restore.add_argument("--allow-governed", action="store_true")
    args = parser.parse_args()
    result = (
        capture_recovery(
            args.output,
            args.data_root,
            load_plan(args.recoverable_inventory) if args.recoverable_inventory else None,
            governed=args.governed,
        )
        if args.action == "capture"
        else verify_restore(
            args.capture,
            args.destination,
            allow_recoverable=args.allow_recoverable,
            allow_governed=args.allow_governed,
        )
    )
    print(json.dumps({"status": result["status"]}))
    if result["status"] == "INCOMPLETE":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
