"""Release-point verification and restore rehearsal.

Unit tests use the pinned Restic binary and no database. The real-component
test at the end also needs Docker and runs only with
``MATCHFORGE_RELEASE_REAL_TESTS=1``: it dumps a disposable PostgreSQL
container into a temporary Restic repository and restores it in parallel. It
never touches the operating database or services.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.release_agent import (
    Block,
    Config,
    ResticBackups,
    ResticDestination,
    Retry,
    docker_cpus,
)

ROOT = Path(__file__).resolve().parents[1]
RESTIC = ROOT / ".tools/bin/restic"
GIB = 1024**3
needs_restic = pytest.mark.skipif(not RESTIC.exists(), reason="pinned Restic is not installed")


REQUIRE_DUMP_CLUSTER = ResticBackups.require_dump_cluster


@pytest.fixture(autouse=True)
def _operating_dump_cluster(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests replace pg_dump; the source cluster check has its own tests."""
    monkeypatch.setattr(ResticBackups, "require_dump_cluster", lambda self, database: None)


def restic(repo: Path, password: Path, *args: str, stdin: bytes | None = None) -> str:
    return subprocess.run(
        [str(RESTIC), "--repo", str(repo), "--password-file", str(password), "--no-cache", *args],
        input=stdin,
        capture_output=True,
        check=True,
    ).stdout.decode()


@needs_restic
def test_backup_capture_times_out_while_dump_pipe_is_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backups, _, repo, password = setup(tmp_path)
    restic(repo, password, "init")
    identity = json.loads(restic(repo, password, "cat", "config"))["id"]
    backups.config.state_dir.mkdir(parents=True)
    target = ResticDestination(
        "local", str(repo), {"RESTIC_PASSWORD_FILE": str(password)}, identity
    )
    monkeypatch.setattr(
        backups, "compose", lambda *_: [sys.executable, "-c", "import signal; signal.pause()"]
    )
    monkeypatch.setattr("scripts.release_agent.BACKUP_CAPTURE_TIMEOUT_SECONDS", 0.1)
    children: list[subprocess.Popen[bytes]] = []
    popen = subprocess.Popen

    def record_child(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        child = popen(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr("scripts.release_agent.subprocess.Popen", record_child)
    with pytest.raises(Retry, match="upload timed out"):
        backups.capture(target, "football", "p.dump", "r1")
    assert len(children) == 2
    assert all(child.returncode is not None for child in children)


@needs_restic
def test_backup_capture_uses_the_recovery_login_when_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = secrets.token_hex(16)
    role_env = tmp_path / "db-roles.env"
    role_env.write_text(f"MATCHFORGE_DB_PASSWORD_RECOVERY={token}\n")
    role_env.chmod(0o600)
    backups, _, repo, password = setup(tmp_path, backup_role_env=role_env)
    restic(repo, password, "init")
    identity = json.loads(restic(repo, password, "cat", "config"))["id"]
    target = ResticDestination(
        "local", str(repo), {"RESTIC_PASSWORD_FILE": str(password)}, identity
    )

    popen = subprocess.Popen
    dump_checked = False

    def check_dump(command: list[str], **options: Any) -> subprocess.Popen[bytes]:
        nonlocal dump_checked
        if "pg_dump" in command:
            dump_checked = True
            assert command[1:8] == [
                "exec",
                "-T",
                "-e",
                "PGPASSWORD",
                "-e",
                "PGAPPNAME",
                "postgres",
            ]
            assert command[8:] == [
                "pg_dump",
                "--username",
                "matchforge_recovery",
                "--host",
                "127.0.0.1",
                "--port",
                "5432",
                "--dbname",
                "football",
                "--format=custom",
                "--compress=0",
            ]
            assert all(token not in arg for arg in command)
            assert options["env"]["PGPASSWORD"] == token
            assert options["env"]["PGAPPNAME"] == "matchforge-release-backup"
            command = [sys.executable, "-c", "print('archive bytes')"]
        return popen(command, **options)

    monkeypatch.setattr("scripts.release_agent.subprocess.Popen", check_dump)
    digest, size, snapshot = backups.capture(target, "football", "p.dump", "r1")
    assert dump_checked and size > 0
    assert digest == hashlib.sha256(b"archive bytes\n").hexdigest()
    assert snapshot


def test_backup_capture_refuses_missing_configured_recovery_credentials(tmp_path: Path) -> None:
    backups, target, _, _ = setup(tmp_path, backup_role_env=tmp_path / "missing.env")
    with pytest.raises(Block, match="Could not read the release backup role environment"):
        backups.capture(target, "football", "p.dump", "r1")


class Observed:
    def __init__(self, database_bytes: int = 1024, tables: int = 1) -> None:
        self.value = {"database_bytes": database_bytes, "football_tables": tables}

    def observe(self) -> dict[str, Any]:
        return self.value


def setup(tmp_path: Path, **config: Any) -> tuple[ResticBackups, ResticDestination, Path, Path]:
    workspace = tmp_path / "workspace"
    (workspace / ".tools/bin").mkdir(parents=True)
    if RESTIC.exists():
        (workspace / ".tools/bin/restic").symlink_to(RESTIC)
    repo, password = tmp_path / "repo", tmp_path / "repo.password"
    password.write_text(secrets.token_hex(16))
    password.chmod(0o600)
    settings = Config(
        repository="o/r",
        remote_url="unused",
        workspace=workspace,
        releases_root=tmp_path / "releases",
        runtime_env=tmp_path / "runtime.env",
        services={},
        restore_reserve_bytes=0,
        **config,
    )
    backups = ResticBackups(settings, {"POSTGRES_USER": "matchforge"}, Observed())  # type: ignore[arg-type]
    target = ResticDestination("local", str(repo), {"RESTIC_PASSWORD_FILE": str(password)}, "id")
    return backups, target, repo, password


def store(repo: Path, password: Path, payload: bytes, filename: str = "p.dump") -> str:
    report = restic(
        repo, password, "backup", "--json", "--stdin", "--stdin-filename", filename, stdin=payload
    )
    return [json.loads(x) for x in report.splitlines() if '"summary"' in x][-1]["snapshot_id"]


@needs_restic
def test_staging_reads_once_hashes_everything_and_rejects_corruption(tmp_path: Path) -> None:
    backups, target, repo, password = setup(tmp_path)
    restic(repo, password, "init")
    payload = secrets.token_bytes(3 << 20)
    snapshot = store(repo, password, payload)
    point = {
        "snapshot_id": snapshot,
        "filename": "p.dump",
        "sha256": hashlib.sha256(payload).hexdigest(),
        "bytes": len(payload),
    }
    backups.staging_dir.mkdir(parents=True)
    staged = backups.staging_dir / "stage-good.dump"
    backups.stage(target, point, staged)
    assert staged.read_bytes() == payload
    assert staged.stat().st_mode & 0o777 == 0o600

    corrupt = backups.staging_dir / "stage-corrupt.dump"
    with pytest.raises(Retry, match="checksum"):
        backups.stage(target, point | {"sha256": "0" * 64}, corrupt)
    assert not corrupt.exists()

    truncated = backups.staging_dir / "stage-truncated.dump"
    with pytest.raises(Retry, match="checksum"):
        backups.stage(target, point | {"bytes": len(payload) + 1}, truncated)
    assert not truncated.exists()

    # A stored point that does not exist (damaged repository) fails the same way.
    missing = backups.staging_dir / "stage-missing.dump"
    with pytest.raises(Retry, match="checksum"):
        backups.stage(target, point | {"snapshot_id": "f" * 64}, missing)
    assert not missing.exists()


def test_restore_plan_falls_back_to_serial_without_space_cpus_or_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scripts.release_agent.docker_cpus", lambda: 8)
    monkeypatch.setattr("scripts.release_agent.os.cpu_count", lambda: 8)
    usage = shutil._ntuple_diskusage  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "scripts.release_agent.shutil.disk_usage", lambda _: usage(1000 * GIB, 900 * GIB, 100 * GIB)
    )
    backups, _, _, _ = setup(tmp_path)
    observed = {"database_bytes": 10 * GIB}
    plan = backups.restore_plan(30 * GIB, observed)
    assert plan["mode"] == "STAGED_PARALLEL" and plan["jobs"] == 4
    assert plan["required_bytes"] == 30 * GIB + 20 * GIB

    # Archive plus twice the database must fit; otherwise the serial stream is used.
    plan = backups.restore_plan(90 * GIB, observed)
    assert plan["mode"] == "SERIAL_STREAM" and "Staging needs" in plan["reason"]

    monkeypatch.setattr("scripts.release_agent.docker_cpus", lambda: 2)
    plan = backups.restore_plan(GIB, observed)
    assert plan["mode"] == "STAGED_PARALLEL" and plan["jobs"] == 2

    monkeypatch.setattr("scripts.release_agent.docker_cpus", lambda: 8)
    monkeypatch.setattr("scripts.release_agent.os.cpu_count", lambda: 1)
    plan = backups.restore_plan(GIB, observed)
    assert plan["mode"] == "SERIAL_STREAM" and plan["jobs"] == 1

    serial, _, _, _ = setup(tmp_path / "serial", restore_jobs=1)
    assert serial.restore_plan(GIB, observed)["reason"] == "Parallel restore is disabled."


def test_staged_rehearsal_reads_restic_once_and_always_removes_the_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backups, target, _, _ = setup(tmp_path)
    calls: list[str] = []
    point: dict[str, Any] = {
        "snapshot_id": "s",
        "filename": "p.dump",
        "sha256": "d",
        "bytes": 1,
        "timings": {},
    }

    def stage(_target: Any, _point: Any, staged: Path) -> None:
        calls.append("stage")
        staged.write_bytes(b"archive")

    def rehearse(
        _t: Any, _p: Any, _o: Any, archive: Path | None = None, jobs: int = 1, **_: Any
    ) -> Any:
        calls.append(f"rehearse:{'file' if archive and archive.exists() else 'restic'}:{jobs}")
        return {"status": "PASS", "duration_seconds": 1.0}

    monkeypatch.setattr(
        backups, "restore_plan", lambda *_: {"mode": "STAGED_PARALLEL", "jobs": 4, "reason": None}
    )
    monkeypatch.setattr(backups, "stage", stage)
    monkeypatch.setattr(backups, "list_archive", lambda _: 7)
    monkeypatch.setattr(backups, "rehearse", rehearse)
    monkeypatch.setattr(backups, "verify", lambda *_: calls.append("verify") or 7)
    backups.staging_dir.mkdir(parents=True)
    assert backups.verify_and_rehearse(target, point, {})["status"] == "PASS"
    assert calls == ["stage", "rehearse:file:4"]  # no separate checksum read-back
    assert point["toc_entries"] == 7 and point["verified_at"]
    assert "stage_and_checksum_seconds" in point["timings"]
    assert point["timings"]["cleanup_seconds"] >= 0
    assert not list(backups.staging_dir.glob("stage-*"))

    # A failed restore still removes the staged archive.
    def broken(*_: Any, **__: Any) -> Any:
        raise Retry("Isolated restore rehearsal failed: disk full")

    monkeypatch.setattr(backups, "rehearse", broken)
    with pytest.raises(Retry):
        backups.verify_and_rehearse(target, point, {})
    assert not list(backups.staging_dir.glob("stage-*"))

    # Without capacity the original two-read serial path runs; nothing is skipped.
    calls.clear()
    monkeypatch.setattr(backups, "rehearse", rehearse)
    monkeypatch.setattr(
        backups, "restore_plan", lambda *_: {"mode": "SERIAL_STREAM", "jobs": 4, "reason": "x"}
    )
    backups.verify_and_rehearse(target, point, {})
    assert calls == ["verify", "rehearse:restic:1"]


def test_cleanup_removes_staged_archives_left_by_an_interrupted_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backups, _, _, _ = setup(tmp_path)
    commands: list[list[str]] = []

    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        stdout = "abc123\n" if command[:2] == ["docker", "ps"] else ""
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr("scripts.release_agent.subprocess.run", run)
    backups.staging_dir.mkdir(parents=True)
    (backups.staging_dir / "stage-old.dump").write_bytes(b"x")
    (backups.staging_dir / "unrelated.tmp").write_bytes(b"x")
    removed = backups.clean_up()
    assert removed == ["stage-old.dump", "container abc123"]
    assert (backups.staging_dir / "unrelated.tmp").exists()
    # Only this agent's labelled containers are listed and removed.
    assert commands[0][-1] == f"label={backups.rehearsal_label}"
    # --volumes also removes the image's anonymous data volume, which holds a full restore.
    assert commands[1] == ["docker", "rm", "-f", "--volumes", "abc123"]
    other, _, _, _ = setup(tmp_path / "other")
    assert other.rehearsal_label != backups.rehearsal_label


def test_every_rehearsal_container_removal_also_removes_its_volumes() -> None:
    """The PostgreSQL image declares an anonymous data volume. ``docker rm -f`` keeps it,
    even for a ``--rm`` container, so each rehearsal leaked a full restored database
    (about 33 GB on 17 November 2026)."""
    for script in ("scripts/release_agent.py", "scripts/benchmark_release_rehearsal.py"):
        source = (ROOT / script).read_text()
        removals = re.findall(r"""["']rm["'],\s*["']-f["'],\s*["']?([-\w]*)""", source)
        assert removals, script
        assert all(flag == "--volumes" for flag in removals), (script, removals)


# -- disposable real components ----------------------------------------------------

REAL = os.environ.get("MATCHFORGE_RELEASE_REAL_TESTS") == "1"
IMAGE = "postgres:18.6-bookworm"


def docker(*args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, **kwargs)


# Real-mode containers carry the pytest process id: a killed run skips its `finally`,
# so the next run removes containers whose process is gone, and never a live run's.
TEST_PID_LABELS = ("matchforge.release-test-pid", "matchforge.release-test-rehearsal-pid")


def reap_orphaned_containers() -> list[str]:
    listing = "".join(
        docker(
            "ps", "-a", "--filter", f"label={key}",
            "--format", f'{{{{.ID}}}} {{{{.Label "{key}"}}}}\n',
        ).stdout
        for key in TEST_PID_LABELS
    )  # fmt: skip
    orphaned = []
    for line in listing.splitlines():
        container, _, pid = line.partition(" ")
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            orphaned.append(container)
        except (ValueError, PermissionError):
            continue
    for container in orphaned:
        docker("rm", "-f", "--volumes", container)
    return orphaned


def fail_restore(
    case: str, name: str, restore: Callable[[], subprocess.CompletedProcess[bytes]]
) -> subprocess.CompletedProcess[bytes]:
    """Fail the ``rows`` phase, or let one of the split table's connections meet a row
    it must refuse."""
    if case == "rows":
        return subprocess.CompletedProcess([], 42, b"", b"injected worker failure")
    docker(
        "exec", name, "psql", "-U", "matchforge", "-d", "football", "-c",
        "ALTER TABLE football.product_read_reports ADD CHECK (id <> 777)", check=True,
    )  # fmt: skip
    result = restore()
    assert result.returncode != 0, "a refused row must fail the restore"
    return result


class TargetDatabase:
    def __init__(self, tables: list[str]) -> None:
        self.tables = tables

    def backup_tables(self, tables: list[str]) -> list[str]:
        return self.tables

    def applied(self) -> list[int]:
        return [202611170001, 202611170002]


def check_targeted_point(
    backups: ResticBackups, target: ResticDestination, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A targeted point is verified by the rows it stores, not by pg_dump's exit status."""
    named = ["football.t0", "football.t1"]
    with monkeypatch.context() as patch:
        patch.setattr(backups, "available", lambda: (target, []))
        patch.setattr(backups, "database", TargetDatabase(named))
        stored = backups.create_targeted({"release_id": "r2"}, ["football.t0"])
        assert stored["target_tables"] == [*named, "public.goose_db_version"]
        proof = (target, stored["snapshot_id"], stored["filename"], stored["sha256"])
        assert backups.verify(*proof, named) == stored["toc_entries"]
        with pytest.raises(Retry, match=r"missing rows of football\.t2"):
            backups.verify(*proof, [*named, "football.t2"])
        points = backups.catalog()["points"]
        patch.setattr(backups, "database", TargetDatabase(["football.of"]))
        with pytest.raises(Retry, match="snapshot"):
            backups.create_targeted({"release_id": "r3"}, ["of"])
        assert backups.catalog()["points"] == points


@pytest.mark.skipif(not (REAL and RESTIC.exists()), reason="set MATCHFORGE_RELEASE_REAL_TESTS=1")
@pytest.mark.parametrize(("jobs", "fail_parallel"), [(1, ""), (4, ""), (4, "rows"), (4, "split")])
def test_real_point_capture_verify_and_rehearsal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: int, fail_parallel: str
) -> None:
    reap_orphaned_containers()
    source_label, rehearsal_label = (f"{key}={os.getpid()}" for key in TEST_PID_LABELS)
    source = f"matchforge-release-test-{secrets.token_hex(4)}"
    docker(
        "run", "-d", "--rm", "--network", "none", "--label", source_label, "--name", source,
        "-e", "POSTGRES_USER=matchforge", "-e", "POSTGRES_DB=football",
        "-e", f"POSTGRES_PASSWORD={secrets.token_hex(8)}", IMAGE, check=True,
    )  # fmt: skip
    try:
        for _ in range(60):
            if (
                docker(
                    "exec",
                    source,
                    "pg_isready",
                    "-h",
                    "127.0.0.1",
                    "-U",
                    "matchforge",
                    "-d",
                    "football",
                ).returncode
                == 0
            ):  # noqa: E501
                break
            time.sleep(1)
        else:
            pytest.fail("The disposable source database did not become ready.")
        seed = (
            "CREATE SCHEMA football;"
            " CREATE TABLE public.goose_db_version (id serial PRIMARY KEY, version_id bigint,"
            " is_applied boolean, tstamp timestamp DEFAULT now());"
            " INSERT INTO public.goose_db_version (version_id, is_applied)"
            " VALUES (0, true), (202611170001, true), (202611170002, true);"
            + "".join(
                f" CREATE TABLE football.t{i} AS SELECT g AS id, md5(g::text) AS v"
                f" FROM generate_series(1, 20000) g; CREATE INDEX ON football.t{i} (v);"
                for i in range(6)
            )
            # Values that COPY escapes: each must still travel as one line.
            + " CREATE TABLE football.product_read_reports AS SELECT g AS id,"
            " E'a\\nb\\t\\\\. \\u00e9' || g AS v FROM generate_series(1, 20000) g;"
            " ALTER TABLE football.product_read_reports ADD CONSTRAINT rows_are_valid"
            " CHECK (v LIKE 'a%');"
        )
        docker("exec", source, "psql", "-U", "matchforge", "-d", "football", "-c", seed, check=True)
        backups, _, repo, password = setup(tmp_path, restore_jobs=jobs)
        restic(repo, password, "init")
        identity = json.loads(restic(repo, password, "cat", "config"))["id"]
        backups.config.state_dir.mkdir(parents=True)
        monkeypatch.setattr(
            backups,
            "compose",
            lambda program, *args: [
                "docker",
                "exec",
                "-i",
                source,
                program,
                "--username",
                "matchforge",
                *args,
            ],  # noqa: E501
        )
        monkeypatch.setattr(backups, "rehearsal_image", lambda: IMAGE)
        monkeypatch.setattr(type(backups), "rehearsal_label", property(lambda _: rehearsal_label))
        host_cpus, daemon_cpus = os.cpu_count(), docker_cpus()
        if fail_parallel:
            # This case must enter parallel pg_restore to inject a partial write.
            # The healthy cases below exercise the actual host's resource limits.
            monkeypatch.setattr("scripts.release_agent.os.cpu_count", lambda: 2)
            monkeypatch.setattr("scripts.release_agent.docker_cpus", lambda: 2)
            monkeypatch.setattr(
                "scripts.release_agent.shutil.disk_usage",
                lambda _: shutil._ntuple_diskusage(1000 * GIB, 0, 1000 * GIB),  # type: ignore[attr-defined]
            )
        target = ResticDestination(
            "local", str(repo), {"RESTIC_PASSWORD_FILE": str(password)}, identity
        )
        digest, size, snapshot = backups.capture(target, "football", "p.dump", "r1")
        point: dict[str, Any] = {
            "snapshot_id": snapshot,
            "filename": "p.dump",
            "sha256": digest,
            "bytes": size,
            "applied_migrations": [202611170001, 202611170002],
            "timings": {},
        }
        observed = {"database_bytes": 64 << 20, "football_tables": 7}
        attempted: list[str] = []
        failed_volumes: list[str] = []
        if fail_parallel:
            run = subprocess.run
            injected = {"rows": "--jobs", "split": "split-restore"}[fail_parallel]

            def fail_after_create(command: list[str], **kwargs: Any) -> Any:
                if command[:2] == ["docker", "exec"] and injected in command:
                    name = command[2]
                    attempted.append(name)
                    volumes = docker(
                        "inspect",
                        "--format",
                        '{{range .Mounts}}{{if eq .Type "volume"}}{{println .Name}}{{end}}{{end}}',
                        name,
                        check=True,
                    ).stdout.split()
                    assert volumes, "the partial restore must own a disposable data volume"
                    failed_volumes.extend(volumes)
                    return fail_restore(fail_parallel, name, lambda: run(command, **kwargs))
                if command[:3] == ["docker", "exec", "-i"] and "--exit-on-error" in command:
                    assert attempted and command[3] != attempted[-1]
                    # A fresh volume is required, even when the earlier attempt wrote data.
                    assert docker("inspect", attempted[-1]).returncode != 0
                    assert all(
                        docker("volume", "inspect", volume).returncode != 0
                        for volume in failed_volumes
                    )
                return run(command, **kwargs)

            monkeypatch.setattr(subprocess, "run", fail_after_create)
        rehearsal = backups.verify_and_rehearse(target, point, observed)
        assert rehearsal["status"] == "PASS" and rehearsal["network_isolated"]
        plan = point["timings"]["restore_plan"]
        resources = {
            "host_cpus": host_cpus,
            "docker_cpus": daemon_cpus,
            "configured_jobs": jobs,
            "resource_override": bool(fail_parallel),
            "plan": plan,
        }
        if fail_parallel:
            assert plan["mode"] == "STAGED_PARALLEL" and plan["jobs"] == 2, resources
            assert attempted
            assert rehearsal["mode"] == "STAGED_SERIAL"
            assert rehearsal["jobs"] == 1
            assert "parallel" in rehearsal["fallback"].lower()
        else:
            assert plan["jobs"] == min(jobs, host_cpus or 1, daemon_cpus or 1), resources
            assert rehearsal["mode"] == plan["mode"], resources
            expected_jobs = plan["jobs"] if plan["mode"] == "STAGED_PARALLEL" else 1
            assert rehearsal["jobs"] == expected_jobs, resources
            phases = point["timings"].get("restore_phases", {})
            assert ("split_rows" in phases) == (expected_jobs > 1)
        assert point["toc_entries"] > 6
        assert not list(backups.staging_dir.glob("stage-*"))
        check_targeted_point(backups, target, monkeypatch)
        # A mismatched ledger is detected after a real restore.
        with pytest.raises(Retry, match="differs"):
            backups.verify_and_rehearse(target, point | {"applied_migrations": [1]}, observed)
        # A wrong recorded checksum is rejected before any restore starts.
        with pytest.raises(Retry, match="checksum"):
            backups.verify_and_rehearse(target, point | {"sha256": "0" * 64}, observed)
        if fail_parallel:
            # Verify the actual independently encrypted bytes, then rehearse from the copy.
            copy_dir, copy_password = tmp_path / "copy", tmp_path / "copy.password"
            copy_password.write_text(secrets.token_hex(16))
            copy_password.chmod(0o600)
            restic(copy_dir, copy_password, "init")
            copy_id = json.loads(restic(copy_dir, copy_password, "cat", "config"))["id"]
            copy = ResticDestination(
                "copy", str(copy_dir), {"RESTIC_PASSWORD_FILE": str(copy_password)}, copy_id
            )
            copy_point = point | {"repository_id": identity}
            catalog = {"points": [copy_point], "checks": {}}
            backups.copy_and_verify(catalog, copy, {identity: target}, [copy_point])
            assert copy_point["copies"] == {"copy": "COPIED"}
            snapshots = json.loads(restic(copy_dir, copy_password, "snapshots", "--json"))
            assert len(snapshots) == 1 and snapshots[0]["original"] == snapshot
            monkeypatch.undo()
            monkeypatch.setattr(backups, "rehearsal_image", lambda: IMAGE)
            restored = backups.rehearse(
                copy, copy_point | {"snapshot_id": snapshots[0]["id"]}, observed
            )
            assert restored["status"] == "PASS"
        assert docker("ps", "-aq", "--filter", f"label={backups.rehearsal_label}").stdout == ""
        print(json.dumps(resources | {"bytes": size, **point["timings"]}, sort_keys=True))
    finally:
        docker("rm", "-f", "--volumes", source)


def completed(stdout: str, returncode: int = 0) -> Callable[..., Any]:
    return lambda command, **_: subprocess.CompletedProcess(command, returncode, stdout, "")


def test_capture_refuses_a_dump_source_on_another_cluster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backups, target, _, _ = setup(tmp_path, database_system_identifier="1")
    monkeypatch.setattr(ResticBackups, "require_dump_cluster", REQUIRE_DUMP_CLUSTER)
    monkeypatch.setattr(backups, "compose", lambda program, *args: [program, *args])

    def refuse_dump(*_: Any, **__: Any) -> None:
        raise AssertionError("nothing may be dumped from another cluster")

    monkeypatch.setattr("scripts.release_agent.subprocess.Popen", refuse_dump)
    monkeypatch.setattr("scripts.release_agent.subprocess.run", completed("2\n"))
    with pytest.raises(Block, match="backup connection reaches cluster 2.*Nothing was backed up"):
        backups.capture(target, "football", "p.dump", "r1")
    monkeypatch.setattr("scripts.release_agent.subprocess.run", completed("1\n"))
    backups.require_dump_cluster("football")


def test_rehearsal_refuses_a_container_on_the_operating_cluster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backups, _, _, _ = setup(tmp_path, database_system_identifier="1")
    monkeypatch.setattr("scripts.release_agent.subprocess.run", completed("1\n"))
    with pytest.raises(Block, match="reaches the operating cluster 1"):
        backups.rehearse_migrations("c", "u", "football", [tmp_path / "1_x.sql"])
    monkeypatch.setattr("scripts.release_agent.subprocess.run", completed("", 1))
    with pytest.raises(Retry, match="cluster identity"):
        backups.rehearse_migrations("c", "u", "football", [tmp_path / "1_x.sql"])
    monkeypatch.setattr("scripts.release_agent.subprocess.run", completed("2\n"))
    backups.require_rehearsal_cluster("c", "u", "football")


TARGETED_SEED = """
CREATE SCHEMA football;
CREATE TABLE public.goose_db_version (id serial PRIMARY KEY, version_id bigint,
    is_applied boolean, tstamp timestamp DEFAULT now());
INSERT INTO public.goose_db_version (version_id, is_applied)
    VALUES (0, true), (202611170001, true), (202611170002, true);
CREATE TABLE football.teams (id serial PRIMARY KEY, name text NOT NULL);
CREATE TABLE football.fixtures (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    team_id int NOT NULL REFERENCES football.teams (id), status text);
CREATE TABLE football.audit (id serial PRIMARY KEY, note text);
CREATE FUNCTION football.audit_fixture() RETURNS trigger LANGUAGE plpgsql AS
    $$BEGIN INSERT INTO football.audit (note) VALUES ('fixture'); RETURN NEW; END$$;
CREATE TRIGGER audited AFTER INSERT ON football.fixtures
    FOR EACH ROW EXECUTE FUNCTION football.audit_fixture();
INSERT INTO football.teams (name) SELECT 'team ' || g FROM generate_series(1, 500) g;
INSERT INTO football.fixtures (team_id, status)
    SELECT 1 + g % 500, 'NS' FROM generate_series(1, 20000) g;
CREATE VIEW football.fixture_teams AS
    SELECT f.id, t.name FROM football.fixtures f JOIN football.teams t ON t.id = f.team_id;
CREATE VIEW football.fixture_total AS SELECT count(*) AS n FROM football.fixture_teams;
CREATE MATERIALIZED VIEW football.team_fixtures AS
    SELECT team_id, count(*) AS n FROM football.fixtures GROUP BY team_id;
"""
# Rows keep arriving while the targeted point is taken, as in production.
WRITER = (
    "DO $$ BEGIN FOR i IN 1..400 LOOP"
    " INSERT INTO football.fixtures (team_id, status) VALUES (1 + i % 500, 'NS');"
    " COMMIT; PERFORM pg_sleep(0.01); END LOOP; END $$"
)


def start_source(label: str) -> str:
    source = f"matchforge-release-test-{secrets.token_hex(4)}"
    docker(
        "run", "-d", "--rm", "--network", "none", "--label", label, "--name", source,
        "-e", "POSTGRES_USER=matchforge", "-e", "POSTGRES_DB=football",
        "-e", f"POSTGRES_PASSWORD={secrets.token_hex(8)}", IMAGE, check=True,
    )  # fmt: skip
    for _ in range(60):
        ready = docker(
            "exec", source, "pg_isready", "-h", "127.0.0.1", "-U", "matchforge", "-d", "football"
        )
        if ready.returncode == 0:
            return source
        time.sleep(1)
    pytest.fail("The disposable source database did not become ready.")


@pytest.mark.skipif(not (REAL and RESTIC.exists()), reason="set MATCHFORGE_RELEASE_REAL_TESTS=1")
def test_real_targeted_point_is_recorded_only_after_its_restore_rehearsal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rows, owned sequences, foreign keys and dependent views survive a real targeted
    restore under concurrent writes; every failed rehearsal leaves no verified point."""
    from scripts import release_agent
    from scripts.release_agent import IncompleteTargets

    reap_orphaned_containers()
    source_label, rehearsal_label = (f"{key}={os.getpid()}" for key in TEST_PID_LABELS)
    source = start_source(source_label)
    try:
        psql = ["exec", "-i", source, "psql", "-X", "-v", "ON_ERROR_STOP=1", "-U", "matchforge",
                "-d", "football"]  # fmt: skip
        docker(*psql, input=TARGETED_SEED, check=True)
        backups, _, repo, password = setup(tmp_path, database_system_identifier="1")
        restic(repo, password, "init")
        identity = json.loads(restic(repo, password, "cat", "config"))["id"]
        backups.config.state_dir.mkdir(parents=True)
        target = ResticDestination(
            "local", str(repo), {"RESTIC_PASSWORD_FILE": str(password)}, identity
        )
        monkeypatch.setattr(
            backups,
            "compose",
            lambda program, *args: [
                "docker",
                "exec",
                "-i",
                source,
                program,
                "--username",
                "matchforge",
                *args,
            ],  # fmt: skip
        )
        monkeypatch.setattr(backups, "rehearsal_image", lambda: IMAGE)
        monkeypatch.setattr(type(backups), "rehearsal_label", property(lambda _: rehearsal_label))
        monkeypatch.setattr(backups, "available", lambda: (target, []))
        tables = ["football.audit", "football.fixtures", "football.teams"]
        monkeypatch.setattr(backups, "database", TargetDatabase(tables))

        def targeted_snapshots() -> int:
            listed = restic(repo, password, "snapshots", "--json", "--tag", "scope:targeted")
            return len(json.loads(listed or "[]"))

        def leftovers() -> str:
            return docker("ps", "-aq", "--filter", f"label={rehearsal_label}").stdout

        writer = subprocess.Popen(["docker", *psql, "-c", WRITER])
        try:
            point = backups.create_targeted({"release_id": "r1"}, ["football.fixtures"])
        finally:
            writer.wait(timeout=120)
        rehearsal = point["restore_rehearsal"]
        assert rehearsal["status"] == "PASS" and rehearsal["mode"] == "TARGETED_DATA_INTO_SCHEMA"
        # The trigger did not fire on restore: audit rows equal the snapshot's.
        assert rehearsal["rows"]["football.audit"] == rehearsal["rows"]["football.fixtures"]
        assert rehearsal["rows"]["football.teams"] == 500
        assert rehearsal["sequences_checked"] == 4  # three serial, one identity
        assert rehearsal["foreign_keys_checked"] == 1
        assert rehearsal["views_checked"] == 3
        assert (
            point["verified_at"]
            and backups.catalog()["points"][-1]["snapshot_id"] == point["snapshot_id"]
        )
        assert targeted_snapshots() == 1 and leftovers() == ""
        print(json.dumps({"bytes": point["bytes"], **point["timings"]}, sort_keys=True))

        recorded = backups.catalog()["points"]
        # Rows that differ from the snapshot.
        parse = release_agent.parse_snapshot

        def miscounted(lines: list[str], names: list[str]) -> dict[str, Any]:
            facts = parse(lines, names)
            facts["rows"]["football.teams"] += 1
            return facts

        with monkeypatch.context() as patch:
            patch.setattr(release_agent, "parse_snapshot", miscounted)
            with pytest.raises(IncompleteTargets, match="Restored rows differ"):
                backups.create_targeted({"release_id": "r2"}, ["football.fixtures"])
        # An owned sequence behind its column's values.
        docker(*psql, "-c", "SELECT setval('football.teams_id_seq', 3)", check=True)
        with pytest.raises(IncompleteTargets, match="Sequence football.teams_id_seq"):
            backups.create_targeted({"release_id": "r3"}, ["football.fixtures"])
        docker(*psql, "-c", "SELECT setval('football.teams_id_seq', 500)", check=True)
        # A view the restored schema cannot query.
        docker(*psql, "-c", "CREATE FUNCTION football.boom() RETURNS int LANGUAGE sql"
               " AS 'SELECT 1/0'; CREATE VIEW football.broken AS SELECT football.boom()"
               " FROM football.teams", check=True)  # fmt: skip
        with pytest.raises(IncompleteTargets, match="division by zero"):
            backups.create_targeted({"release_id": "r4"}, ["football.fixtures"])
        docker(*psql, "-c", "DROP VIEW football.broken", check=True)
        # An interrupted restore leaves no container and no point.
        with monkeypatch.context() as patch:

            def interrupted(*_: Any) -> None:
                raise KeyboardInterrupt

            patch.setattr(backups, "restore_targeted", interrupted)
            with pytest.raises(KeyboardInterrupt):
                backups.create_targeted({"release_id": "r5"}, ["football.fixtures"])
        assert leftovers() == ""
        assert backups.catalog()["points"] == recorded
        # Failed rehearsals forget their archive; the interrupted one is left to retention.
        assert targeted_snapshots() == 2
        # The guard refuses a rehearsal server that is the operating cluster.
        operating = docker(
            *psql, "-Atc", "SELECT system_identifier FROM pg_control_system()", check=True
        ).stdout.strip()
        backups.config = dataclasses.replace(backups.config, database_system_identifier=operating)
        with pytest.raises(Block, match="reaches the operating cluster"):
            backups.require_rehearsal_cluster(source, "matchforge", "football")
    finally:
        docker("rm", "-f", "--volumes", source)
