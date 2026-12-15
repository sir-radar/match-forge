"""Acceptance run for physical recovery points on disposable clusters only.

Creates ``mfaccept-<run>-*`` containers, volumes and an internal Docker network,
a disposable Restic repository in ``--work`` and, for the machine-loss scenario,
a disposable repository on a separate drive (``--separate``). It never connects
to the operating cluster or its repositories. Everything it creates is removed
on exit, including after a failure or interrupt.

    python -m scripts.replica_acceptance --scale 20 --work DIR --evidence OUT.json
    python -m scripts.replica_acceptance --scale 1900 --scenarios normal,concurrent ...
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

from scripts.install_restic import docker_vm_machine, vm_restic_path
from scripts.replica_recovery import (
    SNAPSHOTS,
    Point,
    Recovery,
    ReplicaConfig,
    ReplicaError,
    bootstrap_standby,
    ensure_wal_limit,
    health,
    helper,
    iso,
    psql,
    repair_standby,
    run,
    utcnow,
)

ROOT = Path(__file__).resolve().parents[1]
RESTIC = str(ROOT / ".tools/bin/restic")
RESTIC_VM = str(vm_restic_path(docker_vm_machine()))
IMAGE = "postgres:18.6-bookworm"
ALL = (
    "logical_baseline",
    "normal",
    "repeat_point",
    "repeat_production_writes",
    "standby_down",
    "lagging",
    "drive",
    "space",
    "interrupted",
    "corrupt_archive",
    "corrupt_snapshot",
    "failed_restore",
    "concurrent",
    "logical_intact",
    "standby_restart",
    "primary_restart",
    "wal_limit",
    "failover",
    # Destroys the local primary, standby and repository: always last.
    "machine_loss",
)


# Sessions still inside pg_backup_start: a killed controller must not leave one behind.
IN_BACKUP = (
    "SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend'"
    " AND query LIKE '%pg_backup_start%' AND pid <> pg_backend_pid()"
)


class Harness:
    def __init__(self, args: argparse.Namespace) -> None:
        self.run_id = f"mfaccept-{secrets.token_hex(3)}"
        self.work = Path(args.work).resolve() / self.run_id
        self.work.mkdir(mode=0o700, parents=True)
        self.scale, self.separate = args.scale, args.separate
        self.network = f"{self.run_id}-net"
        self.primary, self.standby = f"{self.run_id}-primary", f"{self.run_id}-standby"
        self.password = self.work / "restic.password"
        self.password.write_text(secrets.token_hex(24))
        self.password.chmod(0o600)
        self.repository = self.work / "restic"
        self.evidence: dict[str, Any] = {
            "run_id": self.run_id,
            "started_at": iso(utcnow()),
            "scale": self.scale,
            "image": IMAGE,
            "scenarios": {},
        }
        self.config = ReplicaConfig(
            primary_container=self.primary,
            standby_container=self.standby,
            standby_volume=f"{self.standby}-data",
            state_dir=self.work / "state",
            restic_repository=str(self.repository),
            restic_password_file=self.password,
            restic_binary=RESTIC,
            restic_vm_binary=RESTIC_VM,
            min_vm_free_bytes=5 * 1024**3,
            min_host_free_bytes=20 * 1024**3,
            verify_tables=("public.pgbench_accounts",) if args.scale <= 100 else (),
            **(
                {"restic_read_concurrency": args.read_concurrency}
                if getattr(args, "read_concurrency", None)
                else {}
            ),
        )

    # -- disposable infrastructure --------------------------------------------------

    def sql(self, container: str, statement: str, timeout: float = 600) -> str:
        return psql(container, statement, user="postgres", database="football", timeout=timeout)

    def up(self) -> None:
        started = time.monotonic()
        run(
            [
                "docker",
                "network",
                "create",
                "--internal",
                "--label",
                "matchforge.replica=accept",
                self.network,
            ]
        )
        run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                self.primary,
                "--network",
                self.network,
                "--label",
                "matchforge.replica=accept",
                "-e",
                f"POSTGRES_PASSWORD={secrets.token_hex(12)}",
                "-e",
                "POSTGRES_DB=football",
                "-v",
                f"{self.primary}-data:/var/lib/postgresql",
                IMAGE,
                # Production runs the stock image with PostgreSQL's defaults; so does this.
            ]
        )
        for _ in range(120):
            with contextlib.suppress(ReplicaError):
                if self.sql(self.primary, "SELECT 1", timeout=10) == "1":
                    break
            time.sleep(1)
        self.sql(
            self.primary,
            "CREATE TABLE goose_db_version (id serial PRIMARY KEY, version_id bigint NOT NULL,"
            " is_applied boolean NOT NULL, tstamp timestamp DEFAULT now());"
            "INSERT INTO goose_db_version (version_id, is_applied)"
            " VALUES (0, true), (20261214000000, true);",
        )
        load_started = time.monotonic()
        run(
            [
                "docker",
                "exec",
                "-u",
                "postgres",
                self.primary,
                "pgbench",
                "-i",
                "-I",
                "dtGvp",
                "-s",
                str(self.scale),
                "-q",
                "football",
            ],
            timeout=14400,
        )
        self.evidence["load_seconds"] = round(time.monotonic() - load_started, 1)
        self.evidence["database_bytes"] = int(
            self.sql(self.primary, "SELECT pg_database_size('football')")
        )
        # The production topology: the standby shares the primary's network namespace.
        self.evidence["bootstrap"] = bootstrap_standby(self.config)
        self.wait_healthy()
        run(
            [RESTIC, "--repo", str(self.repository), "--password-file", str(self.password), "init"],
            timeout=120,
        )
        self.evidence["setup_seconds"] = round(time.monotonic() - started, 1)
        self.evidence["standby_health"] = health(self.config)

    def write_load(self, seconds: int, rate: int = 200) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            [
                "docker",
                "exec",
                "-u",
                "postgres",
                self.primary,
                "pgbench",
                "-n",
                "-c",
                "2",
                "-T",
                str(seconds),
                "-R",
                str(rate),
                "football",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def down(self) -> None:
        for kind in ("accept", "standby", "verifier", "restore", "archive", "helper"):
            ids = subprocess.run(
                ["docker", "ps", "-aq", "--filter", f"label=matchforge.replica={kind}"],
                capture_output=True,
                text=True,
            ).stdout.split()
            ids = [i for i in ids if self.owned(i)]
            if ids:
                subprocess.run(["docker", "rm", "-f", "-v", *ids], capture_output=True)
        mine: list[str] = []
        for _ in range(15):  # a container still being removed holds its volume
            volumes = subprocess.run(
                ["docker", "volume", "ls", "-q"], capture_output=True, text=True
            ).stdout.split()
            mine = [v for v in volumes if v.startswith((self.run_id, "mfreplica-verify-p"))]
            for volume in mine:
                subprocess.run(["docker", "volume", "rm", "-f", volume], capture_output=True)
            if not mine:
                break
            time.sleep(2)
        self.evidence["leftover_volumes"] = mine
        subprocess.run(["docker", "network", "rm", self.network], capture_output=True)
        shutil.rmtree(self.work, ignore_errors=True)
        if self.separate:
            shutil.rmtree(Path(self.separate) / self.run_id, ignore_errors=True)

    def owned(self, container: str) -> bool:
        name = (
            subprocess.run(
                ["docker", "inspect", "-f", "{{.Name}}", container], capture_output=True, text=True
            )
            .stdout.strip()
            .lstrip("/")
        )
        return name.startswith(self.run_id) or name.startswith("mfreplica-verify-p") or not name

    # -- scenarios ------------------------------------------------------------------

    def record(self, name: str, passed: bool, **detail: Any) -> None:
        self.evidence["scenarios"][name] = {"passed": passed, "at": iso(utcnow())} | detail
        print(
            json.dumps({"scenario": name, "passed": passed} | detail, default=str)[:600], flush=True
        )

    def baseline(self) -> dict[str, Any] | None:
        return Recovery(self.config).catalog.newest_verified()

    def local_snapshots(self) -> list[str]:
        return helper(
            self.config,
            f"mkdir -p {SNAPSHOTS} 2>/dev/null || true; ls {SNAPSHOTS} 2>/dev/null || true",
        ).split()

    def baseline_intact(self, before: dict[str, Any] | None) -> bool:
        """The point verified before the scenario is still verified and restorable.

        A newer verified point may have joined it; the old one must never be replaced
        by a failure, and stays in Restic. Its local snapshot must remain while it is
        still the newest verified point.
        """
        if before is None:
            return True
        after = self.baseline()
        points = {p["point_id"]: p for p in Recovery(self.config).catalog.load()["points"]}
        snapshots = json.loads(
            run(
                [
                    RESTIC,
                    "--repo",
                    str(self.repository),
                    "--password-file",
                    str(self.password),
                    "snapshots",
                    "--json",
                    "--no-lock",
                ]
            )
        )
        still_newest = bool(after and after["point_id"] == before["point_id"])
        return bool(
            after
            and points.get(before["point_id"], {}).get("state") == "VERIFIED"
            and any(s["id"] == before["snapshot_id"] for s in snapshots)
            and (not still_newest or before["point_id"] in self.local_snapshots())
        )

    def normal(self) -> None:
        load = self.write_load(3600)
        try:
            result = Recovery(self.config).run_point()
        finally:
            load.terminate()
        self.evidence["normal_point"] = result
        passed = result["state"] == "VERIFIED"
        restored: dict[str, Any] = {}
        if passed:
            # The operator's restore procedure, repeated twice into new volumes: it
            # never touches an existing volume and can be re-run after interruption.
            recovery = Recovery(self.config)
            for attempt in (1, 2):
                volume = f"{self.run_id}-restore-{attempt}"
                started = time.monotonic()
                recovery.restore(result, volume)
                restored[f"attempt_{attempt}_seconds"] = round(time.monotonic() - started, 1)
            try:
                recovery.restore(result, f"{self.run_id}-restore-1")
                restored["overwrite_refused"] = False
            except ReplicaError as error:
                restored["overwrite_refused"] = error.code == "TARGET_EXISTS"
        self.record(
            "normal",
            passed and restored.get("overwrite_refused", False),
            result_state=result["state"],
            reason=result.get("reason"),
            timings=result["timings"],
            verification=result["verification"],
            restore=restored,
        )

    def repeat_point(self) -> None:
        """The operating case: the next point after a while of writes, into a repository
        that already holds the previous one, so Restic stores only what changed."""
        if self.baseline() is None:
            first = Recovery(self.config).run_point()
            if first["state"] != "VERIFIED":
                self.record("repeat_point", False, reason=f"no first point: {first['reason']}")
                return
        load = self.write_load(3600, rate=400)
        try:
            time.sleep(300)  # five minutes of writes between the two points
            before = repository_bytes(self.repository)
            result = Recovery(self.config).run_point()
        finally:
            load.terminate()
        self.record(
            "repeat_point",
            result["state"] == "VERIFIED",
            result_state=result["state"],
            reason=result.get("reason"),
            timings=result["timings"],
            archive_bytes=result.get("archive_bytes"),
            archive=result.get("archive"),
            repository_bytes_added=repository_bytes(self.repository) - before,
            time_to_verified_point_seconds=point_seconds(result),
        )

    def repeat_production_writes(self) -> None:
        """The next point after six hours of production's measured writes, scaled.

        Production, sampled over 30.7 minutes on 15 December 2026 (pg_stat_user_tables,
        26 GB of tables): 7,121 inserts, 99,032 updates and 4,637 deletes, with the
        updates in tables holding about 13% of the data. Six hours is the scheduled
        point interval: about 1.16 million updates and 83,000 inserts. Here they hit a
        hot 13% of pgbench_accounts and append to pgbench_history; production's own
        rate (55 writes a second) keeps running while the point is taken.
        """
        if self.baseline() is None:
            first = Recovery(self.config).run_point()
            if first["state"] != "VERIFIED":
                self.record(
                    "repeat_production_writes", False, reason=f"no first point: {first['reason']}"
                )
                return
        rows = self.scale * 100_000
        hot = max(1, rows * 13 // 100)
        updates = max(1000, 1_160_000 * self.scale // 2000)
        inserts = max(100, 83_000 * self.scale // 2000)
        script = (
            f"\\set aid random(1, {hot})\n"
            "UPDATE pgbench_accounts SET abalance = abalance + 1 WHERE aid = :aid;\n"
        )
        append = (
            f"\\set aid random(1, {rows})\n"
            "INSERT INTO pgbench_history (tid, bid, aid, delta, mtime)"
            " VALUES (1, 1, :aid, 1, now());\n"
        )
        for name, body in (("hot.sql", script), ("append.sql", append)):
            run(
                [
                    "docker",
                    "exec",
                    "-i",
                    "-u",
                    "postgres",
                    self.primary,
                    "sh",
                    "-c",
                    f"cat > /tmp/{name}",
                ],
                stdin=body.encode(),
            )
        started = time.monotonic()
        for name, count in (("hot.sql", updates), ("append.sql", inserts)):
            run(
                [
                    "docker",
                    "exec",
                    "-u",
                    "postgres",
                    self.primary,
                    "pgbench",
                    "-n",
                    "-c",
                    "4",
                    "-j",
                    "4",
                    "-t",
                    str(max(1, count // 4)),
                    "-f",
                    f"/tmp/{name}",
                    "football",
                ],
                timeout=7200,
            )
        writes_seconds = round(time.monotonic() - started, 1)
        trickle = subprocess.Popen(
            [
                "docker",
                "exec",
                "-u",
                "postgres",
                self.primary,
                "pgbench",
                "-n",
                "-c",
                "1",
                "-T",
                "3600",
                "-R",
                "55",
                "-f",
                "/tmp/hot.sql",
                "football",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            before = repository_bytes(self.repository)
            result = Recovery(self.config).run_point()
        finally:
            trickle.terminate()
        self.record(
            "repeat_production_writes",
            result["state"] == "VERIFIED",
            result_state=result["state"],
            reason=result.get("reason"),
            updates=updates,
            inserts=inserts,
            hot_rows=hot,
            writes_seconds=writes_seconds,
            timings=result["timings"],
            archive=result.get("archive"),
            repository_bytes_added=repository_bytes(self.repository) - before,
            time_to_verified_point_seconds=point_seconds(result),
        )

    def standby_down(self) -> None:
        before = self.baseline()
        run(["docker", "stop", self.standby])
        try:
            result = Recovery(self.config).run_point()
        finally:
            run(["docker", "start", self.standby])
        self.wait_healthy()
        self.record(
            "standby_down",
            result["state"] == "SKIPPED"
            and "STANDBY_DOWN" in (result["reason"] or "")
            and self.baseline_intact(before),
            reason=result["reason"],
        )

    def lagging(self) -> None:
        before = self.baseline()
        self.sql(self.standby, "SELECT pg_wal_replay_pause()")
        load = self.write_load(120, rate=400)
        try:
            time.sleep(10)
            result = Recovery(
                replace(self.config, replay_wait_seconds=20, max_lag_bytes=1)
            ).run_point()
        finally:
            load.terminate()
            self.sql(self.standby, "SELECT pg_wal_replay_resume()")
        status = health(self.config)
        self.wait_healthy()
        self.record(
            "lagging",
            result["state"] == "SKIPPED"
            and "REPLICATION_LAG" in (result["reason"] or "")
            and self.baseline_intact(before),
            reason=result["reason"],
            lag_bytes=status.get("lag_bytes"),
        )

    def drive(self) -> None:
        """The enrolled-drive guard refuses an unmounted path and a different volume."""
        from scripts.backup_destination import BackupConfig, BackupError, inspect_volume

        outcomes = {}
        plain = self.work / "Volumes" / "NTC"
        plain.mkdir(parents=True)
        for label, config in (
            (
                "unmounted_directory",
                BackupConfig(plain, "988F99A7-D7C1-329C-9AFF-941D5D8B934C", "", "", ""),
            ),
            (
                "wrong_uuid",
                BackupConfig(
                    Path("/Volumes/NTC"), "00000000-0000-0000-0000-000000000000", "", "", ""
                ),
            ),
            (
                "internal_disk",
                BackupConfig(Path("/"), "00000000-0000-0000-0000-000000000000", "", "", ""),
            ),
        ):
            try:
                inspect_volume(config)
                outcomes[label] = "ACCEPTED"
            except BackupError as error:
                outcomes[label] = error.code
        self.record(
            "drive",
            outcomes["unmounted_directory"] == "DISCONNECTED"
            and outcomes["wrong_uuid"] in {"WRONG_DRIVE", "DISCONNECTED"}
            and outcomes["internal_disk"] in {"WRONG_DRIVE", "DISCONNECTED"},
            outcomes=outcomes,
        )

    def space(self) -> None:
        before = self.baseline()
        host = Recovery(replace(self.config, min_host_free_bytes=1 << 60)).run_point()
        vm = Recovery(replace(self.config, min_vm_free_bytes=1 << 60)).run_point()
        self.record(
            "space",
            all(r["state"] == "SKIPPED" and "INSUFFICIENT_SPACE" in r["reason"] for r in (host, vm))
            and self.baseline_intact(before),
            host=host["reason"],
            vm=vm["reason"],
        )

    def interrupted(self) -> None:
        before = self.baseline()
        config_path = self.work / "config.json"
        config_path.write_text(
            json.dumps(
                {k: str(v) if isinstance(v, Path) else v for k, v in self.config.__dict__.items()}
            )
        )
        outcomes = {}
        for stage in ("SNAPSHOTTING", "ARCHIVING"):
            child = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "scripts.replica_recovery",
                    "--config",
                    str(config_path),
                    "point",
                ],
                cwd=ROOT,
                stdout=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            assert child.stdout is not None
            for line in child.stdout:
                if line.strip() == stage:
                    time.sleep(2 if stage == "SNAPSHOTTING" else 5)
                    os.killpg(child.pid, signal.SIGKILL)
                    break
            child.wait()
            # Restic leaves its lock behind a killed process; the next run must cope.
            run(
                [
                    RESTIC,
                    "--repo",
                    str(self.repository),
                    "--password-file",
                    str(self.password),
                    "unlock",
                ]
            )
            in_backup = self.sql(
                self.standby,
                IN_BACKUP,
            )
            retry = Recovery(self.config).run_point()
            after_retry = self.sql(
                self.standby,
                IN_BACKUP,
            )
            killed = [
                p
                for p in Recovery(self.config).catalog.load()["points"]
                if p["state"] == "INTERRUPTED"
            ]
            outcomes[stage] = {
                "retry": retry["state"],
                "interrupted_marked": len(killed),
                "sessions_left_by_kill": int(in_backup),
                "sessions_left_after_retry": int(after_retry),
                "partials_left": [s for s in self.local_snapshots() if s.endswith(".partial")],
            }
        self.record(
            "interrupted",
            all(
                o["retry"] == "VERIFIED"
                and not o["partials_left"]
                and not o["sessions_left_after_retry"]
                for o in outcomes.values()
            )
            and self.baseline_intact(before) is not False,
            outcomes=outcomes,
        )

    def faulty(self, fault: Callable[[Recovery, Point], None], stage: str) -> dict[str, Any]:
        recovery = Recovery(self.config)
        original = getattr(recovery, stage)

        def broken(point: Point) -> None:
            fault(recovery, point)
            original(point)

        setattr(recovery, stage, broken)
        return recovery.run_point()

    def logical_baseline(self) -> None:
        """Today's mechanism on the same cluster: dump, archive, restore rehearsal.

        Mirrors the release agent: pg_dump --format=custom --compress=0 streamed into
        Restic, then the archive restored with parallel pg_restore into a fresh,
        network-less cluster, which must hold the same rows.
        """
        timings: dict[str, float] = {}
        tag = f"logical-{secrets.token_hex(3)}"
        started = time.monotonic()
        with tempfile.TemporaryFile() as errors:
            dump = subprocess.Popen(
                [
                    "docker",
                    "exec",
                    "-u",
                    "postgres",
                    self.primary,
                    "pg_dump",
                    "--dbname",
                    "football",
                    "--format=custom",
                    "--compress=0",
                ],
                stdout=subprocess.PIPE,
                stderr=errors,
            )
            backup = subprocess.run(
                [
                    RESTIC,
                    "--repo",
                    str(self.repository),
                    "--password-file",
                    str(self.password),
                    "backup",
                    "--json",
                    "--stdin",
                    "--stdin-filename",
                    "football.dump",
                    "--tag",
                    tag,
                ],
                stdin=dump.stdout,
                capture_output=True,
            )
            if dump.wait() != 0 or backup.returncode != 0:
                errors.seek(0)
                raise RuntimeError(f"logical dump failed: {errors.read()[-300:]!r}")
        timings["dump_and_archive_seconds"] = round(time.monotonic() - started, 1)
        dump_file = self.work / "football.dump"
        restored = f"{self.run_id}-logical"
        try:
            started = time.monotonic()
            with dump_file.open("wb") as handle:
                subprocess.run(
                    [
                        RESTIC,
                        "--repo",
                        str(self.repository),
                        "--password-file",
                        str(self.password),
                        "dump",
                        "latest",
                        "/football.dump",
                        "--tag",
                        tag,
                    ],
                    stdout=handle,
                    check=True,
                )
            timings["restic_dump_seconds"] = round(time.monotonic() - started, 1)
            dump_bytes = dump_file.stat().st_size
            dump_file.chmod(0o644)
            run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    restored,
                    "--network",
                    "none",
                    "--label",
                    "matchforge.replica=accept",
                    "-e",
                    "POSTGRES_PASSWORD=unused",
                    "-e",
                    "POSTGRES_DB=football",
                    "-v",
                    f"{dump_file}:/backup/football.dump:ro",
                    IMAGE,
                    "postgres",
                    "-c",
                    "shared_buffers=128MB",
                ],
            )
            for _ in range(120):
                ready = subprocess.run(
                    ["docker", "exec", "-u", "postgres", restored, "pg_isready", "-q"],
                    capture_output=True,
                )
                if ready.returncode == 0 and self.sql(restored, "SELECT 1") == "1":
                    break
                time.sleep(1)
            started = time.monotonic()
            run(
                [
                    "docker",
                    "exec",
                    "-u",
                    "postgres",
                    restored,
                    "pg_restore",
                    "--dbname",
                    "football",
                    "--no-owner",
                    "--no-acl",
                    "--exit-on-error",
                    "--jobs",
                    "4",
                    "/backup/football.dump",
                ],
                timeout=6 * 3600,
            )
            timings["pg_restore_seconds"] = round(time.monotonic() - started, 1)
            count = "SELECT count(*) FROM pgbench_accounts"
            source, copy = self.sql(self.primary, count), self.sql(restored, count)
        finally:
            subprocess.run(["docker", "rm", "-f", "-v", restored], capture_output=True)
            dump_file.unlink(missing_ok=True)
        timings["time_to_verified_point_seconds"] = round(
            timings["dump_and_archive_seconds"]
            + timings["restic_dump_seconds"]
            + timings["pg_restore_seconds"],
            1,
        )
        self.record(
            "logical_baseline",
            int(copy) >= int(source) > 0,
            timings=timings,
            dump_bytes=dump_bytes,
            rows={"source_at_check": int(source), "restored": int(copy)},
        )

    def corrupt_archive(self) -> None:
        before = self.baseline()
        # A separate repository: corrupting shared, deduplicated packs would damage
        # the baseline point too, which is a different (real) risk Restic check covers.
        isolated = self.work / "restic-corrupt"
        run([RESTIC, "--repo", str(isolated), "--password-file", str(self.password), "init"])
        config = replace(self.config, restic_repository=str(isolated))
        recovery = Recovery(config)
        original = recovery.verify

        def corrupt_then_verify(point: Point) -> None:
            packs = sorted(
                (isolated / "data").rglob("*"), key=lambda p: p.stat().st_size if p.is_file() else 0
            )
            target = packs[-1]
            target.chmod(0o600)  # Restic writes packs read-only.
            with target.open("r+b") as handle:
                handle.seek(target.stat().st_size // 2)
                handle.write(os.urandom(4096))
            original(point)

        recovery.verify = corrupt_then_verify  # type: ignore[method-assign]
        result = recovery.run_point()
        check = subprocess.run(
            [
                RESTIC,
                "--repo",
                str(isolated),
                "--password-file",
                str(self.password),
                "check",
                "--read-data",
            ],
            capture_output=True,
            text=True,
        )
        self.record(
            "corrupt_archive",
            result["state"] == "FAILED" and check.returncode != 0 and self.baseline_intact(before),
            reason=result["reason"],
            restic_check_exit=check.returncode,
        )

    def corrupt_snapshot(self) -> None:
        before = self.baseline()

        def corrupt(recovery: Recovery, point: Point) -> None:
            # Overwrite a page in the middle of pg_class's data file in the snapshot.
            relfile = self.sql(self.standby, "SELECT pg_relation_filepath('pg_class')")
            helper(
                self.config,
                f"f={SNAPSHOTS}/{point.point_id}/{relfile}; "
                "dd if=/dev/urandom of=$f bs=8192 seek=1 count=1 conv=notrunc status=none",
                writable=True,
            )

        result = self.faulty(corrupt, "archive")
        self.record(
            "corrupt_snapshot",
            result["state"] == "FAILED" and self.baseline_intact(before),
            reason=result["reason"],
            verification=result["verification"],
        )

    def failed_restore(self) -> None:
        before = self.baseline()

        def drop_wal(recovery: Recovery, point: Point) -> None:
            manifest = json.loads(
                helper(self.config, f"cat {SNAPSHOTS}/{point.point_id}/matchforge-snapshot.json")
            )
            helper(
                self.config,
                f"rm -f {SNAPSHOTS}/{point.point_id}/pg_wal/{manifest['required_wal'][-1]}",
                writable=True,
            )

        result = self.faulty(drop_wal, "archive")
        self.record(
            "failed_restore",
            result["state"] == "FAILED" and self.baseline_intact(before),
            reason=result["reason"],
        )

    def concurrent(self) -> None:
        config_path = self.work / "config.json"
        config_path.write_text(
            json.dumps(
                {k: str(v) if isinstance(v, Path) else v for k, v in self.config.__dict__.items()}
            )
        )
        children = [
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "scripts.replica_recovery",
                    "--config",
                    str(config_path),
                    "point",
                ],
                cwd=ROOT,
                stdout=subprocess.PIPE,
                text=True,
            )
            for _ in range(3)
        ]
        results = []
        for child in children:
            out, _ = child.communicate(timeout=14400)
            results.append(json.loads(out[out.index("{") :])["state"])
        self.record(
            "concurrent",
            sorted(results).count("VERIFIED") == 1 and results.count("BUSY") == 2,
            results=results,
        )

    def logical_intact(self) -> None:
        """The existing logical mechanism still works after every failed physical attempt."""
        dump = self.work / "logical.dump"
        with dump.open("wb") as out:
            subprocess.run(
                [
                    "docker",
                    "exec",
                    "-u",
                    "postgres",
                    self.primary,
                    "pg_dump",
                    "-Fc",
                    "-Z0",
                    "football",
                ],
                stdout=out,
                check=True,
                timeout=14400,
            )
        run(["docker", "exec", "-u", "postgres", self.primary, "createdb", "logical_restore_check"])
        with dump.open("rb") as source:
            restore = subprocess.run(
                [
                    "docker",
                    "exec",
                    "-i",
                    "-u",
                    "postgres",
                    self.primary,
                    "pg_restore",
                    "-d",
                    "logical_restore_check",
                    "--exit-on-error",
                ],
                stdin=source,
                capture_output=True,
                timeout=14400,
            )
        counts = [
            psql(
                self.primary, "SELECT count(*) FROM pgbench_accounts", user="postgres", database=db
            )
            for db in ("football", "logical_restore_check")
        ]
        run(["docker", "exec", "-u", "postgres", self.primary, "dropdb", "logical_restore_check"])
        dump.unlink()
        self.record(
            "logical_intact", restore.returncode == 0 and counts[0] == counts[1], accounts=counts
        )

    def machine_loss(self) -> None:
        """Copy a verified point to a separate drive, destroy everything local, recover."""
        if not self.separate:
            self.record("machine_loss", False, reason="no --separate drive given")
            return
        point = self.baseline()
        if point is None:  # run on its own: take the point it will recover from
            taken = Recovery(self.config).run_point()
            if taken["state"] != "VERIFIED":
                self.record("machine_loss", False, reason=f"no verified point: {taken['reason']}")
                return
            point = self.baseline()
            assert point is not None
        remote = Path(self.separate) / self.run_id / "restic"
        remote.parent.mkdir(mode=0o700, parents=True)
        run(
            [
                RESTIC,
                "--repo",
                str(remote),
                "--password-file",
                str(self.password),
                "init",
                "--copy-chunker-params",
                "--from-repo",
                str(self.repository),
                "--from-password-file",
                str(self.password),
            ],
            timeout=600,
        )
        started = time.monotonic()
        run(
            [
                RESTIC,
                "--repo",
                str(remote),
                "--password-file",
                str(self.password),
                "copy",
                "--from-repo",
                str(self.repository),
                "--from-password-file",
                str(self.password),
                point["snapshot_id"],
            ],
            timeout=14400,
        )
        copy_seconds = round(time.monotonic() - started, 1)
        copied = json.loads(
            run(
                [
                    RESTIC,
                    "--repo",
                    str(remote),
                    "--password-file",
                    str(self.password),
                    "snapshots",
                    "--json",
                ]
            )
        )
        check = run(
            [
                RESTIC,
                "--repo",
                str(remote),
                "--password-file",
                str(self.password),
                "check",
                "--read-data",
            ],
            timeout=14400,
        )
        # Lose the machine: primary, standby, every volume and the local repository.
        for container in (self.primary, self.standby):
            subprocess.run(["docker", "rm", "-f", "-v", container], capture_output=True)
        for volume in (f"{self.primary}-data", self.config.standby_volume):
            subprocess.run(["docker", "volume", "rm", "-f", volume], capture_output=True)
        shutil.rmtree(self.repository)
        survivor = dict(point) | {"snapshot_id": copied[0]["id"]}
        recovery = Recovery(replace(self.config, restic_repository=str(remote)))
        target = Point(**{k: v for k, v in survivor.items()})
        volume = f"{self.run_id}-recovered"
        started = time.monotonic()
        try:
            recovery.restore(survivor, volume)
            recovery.boot(target, f"{self.run_id}-recovered", volume)
            outcome, reason = "RECOVERED", None
        except ReplicaError as error:
            outcome, reason = "FAILED", str(error)
        finally:
            subprocess.run(
                ["docker", "rm", "-f", "-v", f"{self.run_id}-recovered"], capture_output=True
            )
            subprocess.run(["docker", "volume", "rm", "-f", volume], capture_output=True)
        self.record(
            "machine_loss",
            outcome == "RECOVERED",
            reason=reason,
            separate_repository=str(remote),
            copy_seconds=copy_seconds,
            restic_check="no errors were found" in check,
            recover_seconds=round(time.monotonic() - started, 1),
            verification=target.verification,
        )

    # -- production standby lifecycle ---------------------------------------------

    def writes_ok(self) -> bool:
        """The primary accepts and commits a write within ten seconds."""
        try:
            self.sql(
                self.primary,
                "CREATE TABLE IF NOT EXISTS mf_probe (at timestamptz);"
                "INSERT INTO mf_probe VALUES (now());",
                timeout=10,
            )
        except (ReplicaError, subprocess.TimeoutExpired):
            return False
        return True

    def standby_restart(self) -> None:
        """A killed standby never blocks the primary; repair restarts it on its volume."""
        run(["docker", "kill", self.standby])
        down = health(self.config)["state"]
        writes = self.writes_ok()
        repair = repair_standby(self.config)
        self.wait_healthy()
        self.record(
            "standby_restart",
            down == "STANDBY_DOWN" and writes and repair["action"] == "RESTARTED",
            observed=down,
            primary_writes_while_down=writes,
            repair=repair,
        )

    def primary_restart(self) -> None:
        """Restarting the primary replaces the shared namespace; repair reattaches."""
        before = int(self.sql(self.primary, "SELECT count(*) FROM pgbench_accounts"))
        run(["docker", "restart", self.primary], timeout=300)
        for _ in range(120):
            if self.writes_ok():
                break
            time.sleep(1)
        observed = health(self.config)["state"]
        repair = repair_standby(self.config)
        self.wait_healthy()
        after = int(self.sql(self.standby, "SELECT count(*) FROM pgbench_accounts"))
        self.record(
            "primary_restart",
            repair["action"] in {"RESTARTED", "NONE"} and after == before,
            observed=observed,
            repair=repair,
            standby_rows=after,
        )

    def wal_limit(self) -> None:
        """A dead standby cannot fill the primary's disk: the slot is dropped, then rebuilt.

        The limit is lowered to 64 MB for this scenario; the configured limit is
        restored afterwards.
        """
        small = replace(self.config, max_slot_wal_keep="64MB")
        ensure_wal_limit(small)
        run(["docker", "stop", self.standby])
        load = self.write_load(90, rate=2000)
        retained: list[int] = []
        try:
            for _ in range(45):
                retained.append(
                    int(
                        self.sql(
                            self.primary,
                            "SELECT coalesce(pg_current_wal_lsn() - restart_lsn, 0)::bigint"
                            f" FROM pg_replication_slots WHERE slot_name = '{self.config.slot}'",
                        )
                        or 0
                    )
                )
                time.sleep(2)
        finally:
            load.wait()
        self.sql(self.primary, "CHECKPOINT")
        status = self.sql(
            self.primary,
            f"SELECT wal_status FROM pg_replication_slots WHERE slot_name = '{self.config.slot}'",
        )
        writes = self.writes_ok()
        ensure_wal_limit(self.config)
        repair = repair_standby(self.config)
        self.wait_healthy(900)
        self.record(
            "wal_limit",
            status in {"lost", "unreserved"} and writes and repair["action"] == "REBUILT",
            slot_status_after_limit=status,
            max_retained_bytes=max(retained or [0]),
            primary_writes=writes,
            repair={k: v for k, v in repair.items() if k != "wal_limit"},
        )

    def failover(self) -> None:
        """Disaster rehearsal: fence the primary, promote the standby, then return.

        Fencing stops the primary before promotion so two writable copies never
        exist. Return to primary: the fenced primary restarts unchanged, the
        promoted copy is discarded and the standby is rebuilt from the primary.
        """
        self.sql(
            self.primary,
            "CREATE TABLE IF NOT EXISTS mf_marker (n int); INSERT INTO mf_marker VALUES (1)",
        )
        self.wait_healthy()
        marker_lsn = self.sql(self.primary, "SELECT pg_current_wal_lsn()")
        for _ in range(60):
            replay = self.sql(self.standby, "SELECT pg_last_wal_replay_lsn()")
            if (
                self.sql(self.standby, f"SELECT '{replay}'::pg_lsn >= '{marker_lsn}'::pg_lsn")
                == "t"
            ):
                break
            time.sleep(1)
        rows = self.sql(self.primary, "SELECT count(*) FROM pgbench_accounts")
        # 1. Fence: the primary stops accepting anything before the standby is promoted.
        run(["docker", "stop", self.primary], timeout=120)
        fenced = not self.writes_ok()
        # 2. Promote the standby (socket-only, in the primary's old namespace).
        started = time.monotonic()
        promoted = self.sql(self.standby, "SELECT pg_promote(true, 120)", timeout=150) == "t"
        promote_seconds = round(time.monotonic() - started, 1)
        writable = self.sql(self.standby, "SELECT NOT pg_is_in_recovery()") == "t"
        marker = self.sql(self.standby, "SELECT count(*) FROM mf_marker")
        promoted_rows = self.sql(self.standby, "SELECT count(*) FROM pgbench_accounts")
        self.sql(self.standby, "INSERT INTO mf_marker VALUES (2)")
        # 3. Return to primary: discard the promoted copy, restart the primary, rebuild.
        run(["docker", "rm", "-f", self.standby])
        run(["docker", "volume", "rm", "-f", self.config.standby_volume])
        run(["docker", "start", self.primary], timeout=120)
        for _ in range(120):
            if self.writes_ok():
                break
            time.sleep(1)
        primary_marker = self.sql(self.primary, "SELECT count(*) FROM mf_marker")
        repair = repair_standby(self.config)
        self.wait_healthy(900)
        self.record(
            "failover",
            fenced
            and promoted
            and writable
            and marker == "1"
            and promoted_rows == rows
            and primary_marker == "1"
            and repair["action"] == "REBUILT",
            fenced=fenced,
            promote_seconds=promote_seconds,
            promoted_rows=int(promoted_rows),
            primary_rows=int(rows),
            primary_unchanged_after_return=primary_marker == "1",
            repair={k: v for k, v in repair.items() if k != "wal_limit"},
        )

    def wait_healthy(self, seconds: int = 300) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if health(self.config)["state"] == "HEALTHY":
                return
            time.sleep(2)
        raise ReplicaError("STANDBY_UNHEALTHY", json.dumps(health(self.config)))


@contextlib.contextmanager
def harness(args: argparse.Namespace) -> Iterator[Harness]:
    instance = Harness(args)
    previous = signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        yield instance
    finally:
        signal.signal(signal.SIGTERM, previous)
        instance.down()


def point_seconds(result: dict[str, Any]) -> float:
    """Time to a verified point; verifying_seconds already holds restore, boot and amcheck."""
    stages = (
        "preflight_seconds",
        "waiting_for_replay_seconds",
        "snapshotting_seconds",
        "archiving_seconds",
        "verifying_seconds",
    )
    return float(round(sum(result["timings"].get(k, 0) for k in stages), 1))


def repository_bytes(path: Path) -> int:
    return sum(f.stat().st_size for f in Path(path).rglob("*") if f.is_file())


def production_backup_running() -> bool:
    """A release-agent backup is running: restic backing up the release repository, or
    docker running pg_dump or pg_restore. Only those executables count, so a shell or a
    script whose text merely mentions them is never taken for a backup."""
    listing = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True)
    for line in listing.stdout.splitlines():
        program = Path(line.split(" ", 1)[0]).name
        if program == "restic" and "release-backups/restic" in line and " backup" in line:
            return True
        if program in {"docker", "docker-compose", "com.docker.cli"} and re.search(
            r"\bpg_(dump|restore)\b", line
        ):
            return True
    return False


def wait_for_production_backups(poll: float = 30) -> None:
    """Do not start a scenario while a production backup runs on the same VM.

    Keeps test load out of production backup timings and resource measurements.
    """
    while production_backup_running():
        print("waiting: a production backup is running", flush=True)
        time.sleep(poll)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scale", type=int, default=20, help="pgbench scale (1900 is about 28 GB)")
    parser.add_argument(
        "--work", required=True, help="host directory for the disposable repository"
    )
    parser.add_argument(
        "--separate", help="a directory on a physically separate drive (machine loss)"
    )
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--scenarios", default=",".join(ALL))
    parser.add_argument(
        "--read-concurrency", type=int, help="files Restic reads at once (default: the config's)"
    )
    args = parser.parse_args()
    requested = {s for s in args.scenarios.split(",") if s}
    if unknown := requested - set(ALL):
        parser.error(f"unknown scenarios: {', '.join(sorted(unknown))}")
    # Run in ALL's order whatever order was asked: machine_loss destroys the cluster.
    chosen = [s for s in ALL if s in requested]
    with harness(args) as h:
        try:
            h.up()
            for name in chosen:
                wait_for_production_backups()
                started = time.monotonic()
                try:
                    getattr(h, name)()
                except Exception as error:  # noqa: BLE001 - record and continue to the next scenario
                    h.record(name, False, error=f"{type(error).__name__}: {error}")
                h.evidence["scenarios"].setdefault(name, {})["seconds"] = round(
                    time.monotonic() - started, 1
                )
        finally:
            h.evidence["finished_at"] = iso(utcnow())
            args.evidence.write_text(json.dumps(h.evidence, indent=1, default=str))
    failed = [n for n, s in h.evidence["scenarios"].items() if not s.get("passed")]
    print(json.dumps({"failed": failed, "evidence": str(args.evidence)}))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
