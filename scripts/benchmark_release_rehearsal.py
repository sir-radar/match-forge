"""Benchmark release-point verification and restore rehearsal, old path against new.

Builds a disposable, network-less PostgreSQL database of a chosen size, then
times both paths of ``ResticBackups`` on the same Restic snapshot:

* ``serial``: checksum read-back with an archive listing, then a second Restic
  read streamed into a serial ``pg_restore`` (the pre-change path, still the
  fallback);
* ``staged``: one Restic read hashed while staging the archive, a listing of the
  staged file, then ``pg_restore --jobs``.

Use ``--backup-gate`` to time the full verified backup gate with an attached
copy destination, and separately time any deferred copy.

Use ``--server-settings`` to time the staged parallel restore on a default
PostgreSQL server against the bulk-load settings the rehearsal now uses
(issue #465).

It never connects to the operating database or services. Everything it creates
(containers, Restic repository, staged files) is removed on exit, including
after failures and interrupts.

    uv run python -m scripts.benchmark_release_rehearsal --rows 2000000 --tables 8
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import secrets
import shutil
import signal
import subprocess
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from scripts import release_agent
from scripts.release_agent import Config, Database, ResticBackups, ResticDestination, terminate

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "postgres:18.6-bookworm"
USER = "matchforge"


def docker(*args: str, check: bool = True) -> str:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=check
    ).stdout.strip()


def wait_ready(name: str) -> None:
    for _ in range(120):
        ready = subprocess.run(
            ["docker", "exec", name, "pg_isready", "-U", USER, "-d", "football"],
            capture_output=True,
        )
        if ready.returncode == 0:
            # The image restarts the server once after initialising.
            time.sleep(3)
            if (
                subprocess.run(
                    [
                        "docker",
                        "exec",
                        name,
                        "psql",
                        "-U",
                        USER,
                        "-d",
                        "football",
                        "-c",
                        "SELECT 1",
                    ],
                    capture_output=True,
                ).returncode
                == 0
            ):
                return
        time.sleep(1)
    raise SystemExit("The disposable source database did not start.")


def seed(name: str, tables: int, rows: int) -> dict[str, Any]:
    statements = [
        "CREATE SCHEMA football",
        "CREATE TABLE public.goose_db_version (id serial PRIMARY KEY, version_id bigint,"
        " is_applied boolean, tstamp timestamp DEFAULT now())",
        "INSERT INTO public.goose_db_version (version_id, is_applied)"
        " VALUES (0, true), (202611170001, true)",
    ]
    for index in range(tables):
        statements += [
            f"CREATE TABLE football.t{index} (id bigint PRIMARY KEY, key text, body text,"
            " observed_at timestamptz, payload jsonb)",
            f"INSERT INTO football.t{index} SELECT g, md5(g::text), repeat(md5((g*7)::text), 3),"
            " timestamptz '2026-01-01' + g * interval '1 second',"
            f" jsonb_build_object('g', g, 'm', g % 97) FROM generate_series(1, {rows}) g",
            f"CREATE INDEX ON football.t{index} (key)",
            f"CREATE INDEX ON football.t{index} (observed_at)",
        ]
    started = time.monotonic()
    subprocess.run(
        [
            "docker",
            "exec",
            "-i",
            name,
            "psql",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            USER,
            "-d",
            "football",
        ],
        input=";\n".join(statements) + ";\n",
        text=True,
        check=True,
        capture_output=True,
    )
    size = docker(
        "exec", name, "psql", "-U", USER, "-d", "football", "-Atc",
        "SELECT pg_database_size(current_database())",
    )  # fmt: skip
    return {"seed_seconds": round(time.monotonic() - started, 1), "database_bytes": int(size)}


MIGRATION = 202611170001


class SeededDatabase:
    def __init__(self, database_bytes: int, tables: int) -> None:
        self.database_bytes = database_bytes
        self.tables = tables

    def observe(self) -> dict[str, Any]:
        return {
            "database_bytes": self.database_bytes,
            "football_tables": self.tables,
            "governed_point": None,
        }

    def applied(self) -> list[int]:
        return [MIGRATION]


def init_destination(binary: Path, scratch: Path, name: str) -> ResticDestination:
    repo, password = scratch / name, scratch / f"{name}.password"
    password.write_text(secrets.token_hex(16))
    password.chmod(0o600)
    environment = {"RESTIC_PASSWORD_FILE": str(password)}
    subprocess.run(
        [str(binary), "--repo", str(repo), "init"],
        env=environment,
        capture_output=True,
        check=True,
    )
    identity = json.loads(
        subprocess.check_output(
            [str(binary), "--repo", str(repo), "--no-cache", "cat", "config"],
            env=environment,
        )
    )["id"]
    return ResticDestination(name, str(repo), environment, identity)


def backup_gate(
    store: ResticBackups,
    scratch: Path,
    binary: Path,
    primary: ResticDestination,
    database_bytes: int,
    tables: int,
) -> dict[str, Any]:
    copy = init_destination(binary, scratch, "copy")
    targets = {primary.name: primary, copy.name: copy}
    store.config = replace(
        store.config,
        backup_destinations=(
            {"name": primary.name, "kind": primary.kind},
            {"name": copy.name, "kind": copy.kind, "copy": True},
        ),
    )
    store.database = cast(Database, SeededDatabase(database_bytes, tables))
    store.resolve = lambda spec: targets[spec["name"]]  # type: ignore[method-assign]
    started = time.monotonic()
    point = store.create({"release_id": "bench"}, "VERIFIED_RESTORE")
    gate_seconds = round(time.monotonic() - started, 1)
    result = {
        "gate_seconds": gate_seconds,
        "bytes": point["bytes"],
        "archive_entries": point["toc_entries"],
        "rehearsal": point["restore_rehearsal"],
        "stages": point["timings"],
    }
    if "retention_seconds" in point["timings"]:
        started = time.monotonic()
        status = store.maintain(True, lambda *_: None)
        result["deferred_copy_seconds"] = round(time.monotonic() - started, 1)
        assert status["copies"] == {copy.name: "COMPLETED"}, status
    else:
        assert point["copies"] == {copy.name: "CURRENT"}, point["copies"]
    assert store.catalog()["points"][-1]["copies"] == {copy.name: "COPIED"}
    return result


def main() -> None:  # noqa: PLR0915 - one linear benchmark
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tables", type=int, default=8)
    parser.add_argument("--rows", type=int, default=1_000_000)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--backup-gate", action="store_true")
    parser.add_argument("--server-settings", action="store_true")
    parser.add_argument("--scratch-root", type=Path, default=ROOT / ".local")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, terminate)
    restic_binary = ROOT / ".tools/bin/restic"
    source = f"matchforge-release-benchmark-{secrets.token_hex(4)}"
    scratch = Path(tempfile.mkdtemp(prefix="release-benchmark-", dir=args.scratch_root))
    result: dict[str, Any] = {"image": IMAGE, "tables": args.tables, "rows_per_table": args.rows}
    cleaner: ResticBackups | None = None
    try:
        docker(
            "run", "-d", "--rm", "--network", "none", "--name", source,
            "-e", f"POSTGRES_USER={USER}", "-e", "POSTGRES_DB=football",
            "-e", f"POSTGRES_PASSWORD={secrets.token_hex(8)}", IMAGE,
        )  # fmt: skip
        wait_ready(source)
        result |= seed(source, args.tables, args.rows)
        workspace = scratch / "workspace"
        (workspace / ".tools/bin").mkdir(parents=True)
        (workspace / ".tools/bin/restic").symlink_to(restic_binary)
        target = init_destination(restic_binary, scratch, "benchmark")

        def backups(jobs: int) -> ResticBackups:
            config = Config(
                repository="o/r", remote_url="unused", workspace=workspace,
                releases_root=scratch / "releases", runtime_env=scratch / "runtime.env",
                services={}, restore_reserve_bytes=0, restore_jobs=jobs,
            )  # fmt: skip
            store = ResticBackups(config, {"POSTGRES_USER": USER}, None)  # type: ignore[arg-type]
            store.compose = lambda program, *a: [  # type: ignore[method-assign]
                "docker",
                "exec",
                "-i",
                source,
                program,
                "--username",
                USER,
                *a,
            ]
            store.rehearsal_image = lambda: IMAGE  # type: ignore[method-assign]
            config.state_dir.mkdir(parents=True, exist_ok=True)
            return store

        cleaner = backups(args.jobs)
        if args.backup_gate:
            result["backup_gate"] = backup_gate(
                cleaner, scratch, restic_binary, target, result["database_bytes"], args.tables
            )
        else:
            started = time.monotonic()
            digest, size, snapshot = cleaner.capture(target, "football", "p.dump", "bench")
            result |= {
                "archive_bytes": size,
                "dump_and_upload_seconds": round(time.monotonic() - started, 1),
            }
            observed = {"database_bytes": result["database_bytes"], "football_tables": args.tables}
            tuned = release_agent.REHEARSAL_SERVER_SETTINGS
            runs = (
                (("default_server", args.jobs, ()), ("bulk_load_server", args.jobs, tuned))
                if args.server_settings
                else (("serial", 1, tuned), ("staged", args.jobs, tuned))
            )
            for label, jobs, settings in runs:
                release_agent.REHEARSAL_SERVER_SETTINGS = settings
                point: dict[str, Any] = {
                    "snapshot_id": snapshot, "filename": "p.dump", "sha256": digest, "bytes": size,
                    "applied_migrations": [MIGRATION], "timings": {},
                }  # fmt: skip
                started = time.monotonic()
                rehearsal = backups(jobs).verify_and_rehearse(target, point, observed)
                total = round(time.monotonic() - started, 1)
                timings = {k: v for k, v in point["timings"].items() if k != "restore_plan"}
                result[label] = timings | {
                    "verify_and_rehearse_seconds": total,
                    "mode": rehearsal["mode"],
                    "jobs": rehearsal["jobs"],
                }
            before, after = (label for label, _, _ in runs)
            result["improvement_percent"] = round(
                100 * (1 - result[after]["verify_and_rehearse_seconds"]
                       / result[before]["verify_and_rehearse_seconds"]), 1,
            )  # fmt: skip
        result["host"] = {
            "platform": platform.platform(),
            "cpus": os.cpu_count(),
            "docker_cpus": int(docker("info", "--format", "{{.NCPU}}")),
            "docker_memory_bytes": int(docker("info", "--format", "{{.MemTotal}}")),
        }
        text = json.dumps(result, indent=2, sort_keys=True)
        print(text)
        if args.output:
            args.output.write_text(text + "\n")
    finally:
        docker("rm", "-f", "--volumes", source, check=False)
        if cleaner is not None:
            # Rehearsal containers carry this benchmark's own state-directory label.
            cleaner.clean_up()
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    main()
