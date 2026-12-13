"""Rehearse physical recovery at full size in containers that cannot reach anything.

``clone`` runs before PITR is enabled. It copies the operating cluster once with
``pg_basebackup`` (read-only; needs no restart and no archiving), then works only on the
copy: it turns archiving on there with the proposed configuration, takes a full backup,
writes WAL at a chosen rate, kills the copy without warning and recovers from the archive
alone, first to the end and then to a point in time.

``archive`` runs after activation. It restores the newest state of the operating archive,
mounted read-only.

A physical restore keeps the operating cluster's ``system_identifier``, so identity cannot
tell the copy from the original. Isolation does: every server this module starts has no
network, no published port and only its own volumes, which ``isolation_problems`` checks on
the created container before it starts. Restored servers also run with archiving off.

Containers and volumes are labelled and removed at the end, also after a failure.
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.pitr_archive import write_json
from scripts.pitr_storage import backups, load_policy

ROOT = Path(__file__).resolve().parents[1]
LABEL = "matchforge.pitr-rehearsal"
PGDATA = "/var/lib/postgresql/18/docker"
REPOSITORY = "/var/lib/pgbackrest"
SETTINGS = "/etc/pgbackrest"
# The clone and then one restored copy, the repository, and room for generated WAL.
SPACE_FACTOR = 2.5
SPACE_EXTRA = 10_000_000_000
VM_LIMIT_PERCENT = 85
MARKER_SECONDS = 5


class RehearsalError(RuntimeError):
    """The rehearsal could not run or did not prove what it must."""


def docker(*arguments: str, timeout: int = 7200, check: bool = True) -> str:
    done = subprocess.run(
        ["docker", *arguments], capture_output=True, text=True, timeout=timeout, check=False
    )
    if check and done.returncode:
        lines = (done.stderr or done.stdout).strip().splitlines()
        raise RehearsalError(f"docker {arguments[0]}: {' | '.join(lines[-3:])[:600]}")
    return done.stdout


def isolation_problems(inspected: Mapping[str, Any], writable: Iterable[str]) -> list[str]:
    """Why a created container could reach anything but its own volumes; empty when it cannot.

    ``writable`` names the volumes this rehearsal created. Every other mount must be
    read-only, so a wrong volume name can never hand the operating data to a second server.
    """
    host = inspected["HostConfig"]
    problems = []
    if host.get("NetworkMode") != "none":
        problems.append(f"network is {host.get('NetworkMode')}, not none")
    if host.get("PortBindings"):
        problems.append("a port is published")
    if host.get("Privileged") or host.get("CapAdd"):
        problems.append("it has extra privileges")
    if host.get("VolumesFrom"):
        problems.append("it inherits another container's volumes")
    own = set(writable)
    for mount in inspected.get("Mounts") or []:
        name = mount.get("Name") if mount.get("Type") == "volume" else None
        if name not in own and mount.get("RW", True):
            problems.append(f"{mount.get('Destination')} is writable and not its own volume")
    return problems


def disposable_settings(example: str, cipher: str) -> str:
    """The proposed pgBackRest configuration with a throwaway key; everything else is as is."""
    return example.replace(
        "repo1-cipher-type=aes-256-cbc\n",
        f"repo1-cipher-type=aes-256-cbc\nrepo1-cipher-pass={cipher}\nstart-fast=y\n",
    )


def worst_case_seconds(
    restore: float, replay: float, replayed_bytes: int, validation: float, daily_wal: int
) -> float | None:
    """Recovery time when a whole day of WAL must be replayed, the most daily fulls leave."""
    if replay <= 0 or replayed_bytes <= 0:
        return None
    return restore + validation + daily_wal / (replayed_bytes / replay)


def verdict(report: Mapping[str, Any], policy: Mapping[str, Any]) -> list[str]:
    """What the measurements fail to prove; empty when the rehearsal passed."""
    problems = []
    for name, found in report["restores"].items():
        if found["problems"]:
            problems.append(f"{name}: {'; '.join(found['problems'])}")
        if found["total_seconds"] > policy["rto_seconds"]:
            problems.append(f"{name} took {found['total_seconds']:.0f} s, over the RTO.")
    worst = report.get("worst_case_rto_seconds")
    if report["source"] == "CLONE" and (worst is None or worst > policy["rto_seconds"]):
        problems.append(f"The projected worst-case recovery is {worst} s, over the RTO.")
    lost = report["lost_seconds"]
    if lost is None or lost > policy["rpo_seconds"]:
        problems.append(f"{lost} s of writes were not recovered, over the RPO.")
    return problems


@dataclass
class Rehearsal:
    image: str
    user: str
    directory: Path
    cpus: str = "4"
    memory: str = "4g"
    name: str = field(default_factory=lambda: f"matchforge-pitr-{secrets.token_hex(4)}")
    volumes: list[str] = field(default_factory=list)
    keep: bool = False

    def volume(self, role: str) -> str:
        name = f"{self.name}-{role}"
        docker("volume", "create", "--label", LABEL, name)
        self.volumes.append(name)
        return name

    def discard(self, container: str, volume: str) -> None:
        """Drop one finished server and its data, so the next copy has room."""
        if not self.keep:
            docker("rm", "-f", container)
            docker("volume", "rm", volume)

    def remove(self) -> None:
        if self.keep:
            return
        for name in docker("ps", "-aq", "--filter", f"name={self.name}", check=False).split():
            docker("rm", "-f", name, check=False)
        for name in self.volumes:
            docker("volume", "rm", "-f", name, check=False)

    def start(self, role: str, mounts: Sequence[str], command: Sequence[str]) -> str:
        """Create a container, prove it is isolated, and only then start it."""
        name = f"{self.name}-{role}"
        docker(
            *("create", "--init", "--name", name, "--label", LABEL, "--network", "none"),
            *("--user", "postgres", "--cpus", self.cpus, "--memory", self.memory),
            *("--shm-size", "1g", "--security-opt", "no-new-privileges"),
            *(part for mount in mounts for part in ("--volume", mount)),
            *("--entrypoint", command[0], self.image, *command[1:]),
        )
        inspected = json.loads(docker("inspect", name))[0]
        if problems := isolation_problems(inspected, self.volumes):
            raise RehearsalError(f"{role} is not isolated: {'; '.join(problems)}")
        docker("start", name)
        return name

    def run(self, name: str, *command: str, check: bool = True) -> str:
        return docker("exec", "-u", "postgres", name, *command, check=check)

    def sql(self, name: str, statement: str, database: str = "postgres") -> str:
        return self.run(
            name,
            *("psql", "-U", self.user, "-d", database, "-v", "ON_ERROR_STOP=1", "-XAtqc"),
            statement,
        ).strip()

    def server(self, *settings: str) -> list[str]:
        """PostgreSQL with no listener and an access file of its own, whatever was copied."""
        options = ("listen_addresses=", f"hba_file={SETTINGS}/pg_hba.conf", *settings)
        return ["postgres", "-D", PGDATA, *(part for option in options for part in ("-c", option))]

    def wait(self, name: str, limit: int) -> None:
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            state = docker("inspect", "--format", "{{.State.Running}}", name, check=False).strip()
            if state != "true":
                raise RehearsalError(
                    f"{name} stopped: {docker('logs', '--tail', '5', name, check=False)[-600:]}"
                )
            with_recovery = subprocess.run(
                ["docker", "exec", "-u", "postgres", name, "psql", "-U", self.user]
                + ["-d", "postgres", "-XAtqc", "SELECT pg_is_in_recovery()"],
                capture_output=True,
                text=True,
                check=False,
            )
            if with_recovery.stdout.strip() == "f":
                return
            time.sleep(1)
        raise RehearsalError(f"{name} did not finish recovery within {limit} s.")


# Every row of every ordinary table is read, so a damaged page fails the comparison.
CONTENT_SQL = """
SELECT json_object_agg(n.nspname || '.' || c.relname, (xpath('/row/c/text()', query_to_xml(
    format('SELECT count(*) AS c FROM %I.%I', n.nspname, c.relname), false, true, '')))[1]::text)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind = 'r' AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pitr_rehearsal')
    AND n.nspname !~ '^pg_'
"""
IDENTITY_SQL = "SELECT system_identifier::text FROM pg_control_system()"


def content(rehearsal: Rehearsal, name: str, database: str) -> dict[str, Any]:
    found = rehearsal.sql(name, CONTENT_SQL, database)
    return {
        "system_identifier": rehearsal.sql(name, IDENTITY_SQL),
        "rows": json.loads(found) if found else {},
    }


def differences(expected: Mapping[str, Any], found: Mapping[str, Any]) -> list[str]:
    problems = []
    if found["system_identifier"] != expected["system_identifier"]:
        problems.append("the restored cluster has another identity")
    names = sorted(set(expected["rows"]) | set(found["rows"]))
    wrong = [n for n in names if expected["rows"].get(n) != found["rows"].get(n)]
    if wrong:
        problems.append(f"{len(wrong)} table(s) differ, first {wrong[0]}")
    if not names:
        problems.append("no table was compared")
    return problems


def restore(
    rehearsal: Rehearsal, mounts: Sequence[str], role: str, target: datetime | None, limit: int
) -> tuple[str, dict[str, Any]]:
    """Restore into a new volume and start it isolated. Returns the container and timings."""
    data = rehearsal.volume(role)
    select = ["--type=default"]
    if target is not None:
        select = ["--type=time", f"--target={target:%Y-%m-%d %H:%M:%S.%f+00}"]
        select.append("--target-action=promote")
    # The container's own command restores, then becomes the server.
    script = (
        f"mkdir -p -m 700 {PGDATA} && "
        + shlex.join(
            ["pgbackrest", "--stanza=operating", "--process-max=4", "--log-level-file=off"]
            + [*select, "restore"]
        )
        + " && touch /tmp/restored && exec "
        + shlex.join(rehearsal.server("archive_mode=off", "archive_command="))
    )
    begun = time.monotonic()
    name = rehearsal.start(role, [f"{data}:/var/lib/postgresql", *mounts], ["sh", "-euc", script])
    copied = None
    while copied is None:
        if docker("inspect", "--format", "{{.State.Running}}", name).strip() != "true":
            raise RehearsalError(f"{role}: {docker('logs', '--tail', '5', name)[-600:]}")
        if rehearsal.run(name, "sh", "-c", "test -e /tmp/restored && echo yes || true").strip():
            copied = time.monotonic()
        elif time.monotonic() - begun > limit:
            raise RehearsalError(f"{role}: files were not restored within {limit} s.")
        else:
            time.sleep(0.5)
    rehearsal.wait(name, limit)
    ready = time.monotonic()
    return name, {"restore_seconds": copied - begun, "replay_seconds": ready - copied}


def copy_operating(rehearsal: Rehearsal, source: str, data: str, rate: str) -> None:
    """One physical copy over the source's own loopback. This helper runs no server.

    ``pg_basebackup`` only reads. Its replication slot is temporary: PostgreSQL drops it
    when the connection ends, so a failed copy cannot make Production retain WAL.
    """
    docker(
        *("run", "--name", f"{rehearsal.name}-copy", "--label", LABEL),
        *("--network", f"container:{source}", "--user", "postgres", "--cpus", "2"),
        *("--volume", f"{data}:/var/lib/postgresql", "--entrypoint", "pg_basebackup"),
        *(rehearsal.image, "--host=127.0.0.1", f"--username={rehearsal.user}", "--no-password"),
        *(f"--pgdata={PGDATA}", "--wal-method=stream", "--checkpoint=spread"),
        f"--max-rate={rate}",
        timeout=10800,
    )


def require_space(image: str, source: str) -> int:
    """Refuse before copying when Docker's disk could not hold the rehearsal safely."""
    used = int(docker("exec", source, "du", "-sk", PGDATA).split()[0]) * 1024
    line = docker("run", "--rm", "--network", "none", "--entrypoint", "df", image, "-Pk", "/")
    total, _, free = (int(v) * 1024 for v in line.splitlines()[-1].split()[1:4])
    needed = int(SPACE_FACTOR * used) + SPACE_EXTRA
    if (total - free + needed) / total * 100 > VM_LIMIT_PERCENT:
        raise RehearsalError(
            f"The rehearsal needs about {needed} bytes; Docker's disk has {free} free and must"
            f" stay under {VM_LIMIT_PERCENT}%."
        )
    return used


def write_load(
    rehearsal: Rehearsal, name: str, minutes: float, megabytes_per_second: float
) -> tuple[list[datetime], float]:
    """Write markers and filler; return the marker times and the longest archive delay seen."""
    rows = max(1, int(megabytes_per_second * MARKER_SECONDS * 125))  # 8 KB of WAL a row
    rehearsal.sql(
        name,
        "CREATE SCHEMA pitr_rehearsal; CREATE TABLE pitr_rehearsal.marker(at timestamptz);"
        " CREATE TABLE pitr_rehearsal.filler(body text);"
        " ALTER TABLE pitr_rehearsal.filler ALTER body SET STORAGE EXTERNAL",
    )
    markers: list[datetime] = []
    delay = 0.0
    end = time.monotonic() + minutes * 60
    while time.monotonic() < end:
        begun = time.monotonic()
        rehearsal.sql(
            name,
            "TRUNCATE pitr_rehearsal.filler; INSERT INTO pitr_rehearsal.filler"
            " SELECT string_agg(md5(random()::text), '') FROM generate_series(1, 250) s,"
            f" generate_series(1, {rows}) r GROUP BY r",
        )
        # Its own transaction, so the clock is read after the filler's commit.
        at, waited = rehearsal.sql(
            name,
            "INSERT INTO pitr_rehearsal.marker VALUES (clock_timestamp()) RETURNING"
            " extract(epoch FROM at) || ' ' || (SELECT coalesce(extract(epoch FROM"
            " clock_timestamp() - last_archived_time), 0) FROM pg_stat_archiver)",
        ).split()
        markers.append(datetime.fromtimestamp(float(at), UTC))
        delay = max(delay, float(waited))
        time.sleep(max(0.0, MARKER_SECONDS - (time.monotonic() - begun)))
    return markers, delay


def newest_marker(rehearsal: Rehearsal, name: str) -> datetime:
    found = rehearsal.sql(name, "SELECT extract(epoch FROM max(at)) FROM pitr_rehearsal.marker")
    if not found:
        raise RehearsalError("The restored copy holds no marker.")
    return datetime.fromtimestamp(float(found), UTC)


def clone(rehearsal: Rehearsal, args: argparse.Namespace, policy: Mapping[str, Any]) -> Any:
    used = require_space(args.image, args.source)
    data, repository = rehearsal.volume("clone"), rehearsal.volume("repository")
    begun = time.monotonic()
    copy_operating(rehearsal, args.source, data, args.max_rate)
    copied = time.monotonic() - begun
    mounts = [f"{rehearsal.directory}:{SETTINGS}:ro"]
    archive = "archive_command=pgbackrest --stanza=operating archive-push %p"
    server = rehearsal.start(
        "clone",
        [f"{data}:/var/lib/postgresql", f"{repository}:{REPOSITORY}", *mounts],
        rehearsal.server("archive_mode=on", archive, "archive_timeout=60s"),
    )
    rehearsal.wait(server, 1800)
    expected = content(rehearsal, server, args.database)
    manager = ("pgbackrest", "--stanza=operating")
    rehearsal.run(server, *manager, "stanza-create")
    rehearsal.run(server, *manager, "check")
    begun = time.monotonic()
    rehearsal.run(server, *manager, "--type=full", "backup")
    full_seconds = time.monotonic() - begun
    full = backups(json.loads(rehearsal.run(server, *manager, "--output=json", "info")))[-1]
    lsn = "SELECT pg_current_wal_lsn() - '0/0'"
    first = int(rehearsal.sql(server, lsn))
    markers, delay = write_load(rehearsal, server, args.minutes, args.wal_mb_per_second)
    written = int(rehearsal.sql(server, lsn)) - first
    # No shutdown, no final archive push: what the archive lacks is lost, as with the disk.
    docker("kill", "--signal", "KILL", server)
    rehearsal.discard(server, data)

    read_only = [f"{repository}:{REPOSITORY}:ro", *mounts]
    restores: dict[str, Any] = {}
    middle = markers[len(markers) // 2]
    lost = 0.0
    for role, target in (("latest", None), ("point-in-time", middle)):
        name, found = restore(rehearsal, read_only, role, target, policy["rto_seconds"])
        begun = time.monotonic()
        found["problems"] = differences(expected, content(rehearsal, name, args.database))
        found["validation_seconds"] = time.monotonic() - begun
        found["total_seconds"] = sum(v for k, v in found.items() if k.endswith("_seconds"))
        reached = newest_marker(rehearsal, name)
        found["newest_write"] = reached.isoformat()
        if target is None:
            lost = (markers[-1] - reached).total_seconds()
        # The target is a marker's own clock reading, taken just before its commit.
        elif not markers[len(markers) // 2 - 1] <= reached <= target:
            found["problems"].append(f"recovered to {reached}, not just before {target}")
        restores[role] = found
        docker("stop", "--time", "30", name)
        rehearsal.discard(name, f"{rehearsal.name}-{role}")
    latest = restores["latest"]
    return {
        "source": "CLONE",
        "cluster_bytes": used,
        "copy_seconds": copied,
        "full_backup_seconds": full_seconds,
        "full_backup_repository_bytes": full["repo_bytes"],
        "wal_written_bytes": written,
        "longest_archive_delay_seconds": delay,
        "lost_seconds": lost,
        "tables_compared": len(expected["rows"]),
        "restores": restores,
        "worst_case_rto_seconds": worst_case_seconds(
            latest["restore_seconds"],
            latest["replay_seconds"],
            written,
            latest["validation_seconds"],
            args.daily_wal_bytes,
        ),
        "not_proven": [
            f"The {policy['recovery_window_days']}-day window: only that many days of"
            " archiving on the operating cluster can show it."
        ],
    }


def archive_restore(
    rehearsal: Rehearsal, args: argparse.Namespace, policy: Mapping[str, Any]
) -> Any:
    """Restore the operating archive's newest state, read-only, and compare what is stable."""
    require_space(args.image, args.source)
    mounts = [f"{args.repository}:{REPOSITORY}:ro", f"{rehearsal.directory}:{SETTINGS}:ro"]
    started = datetime.now(UTC)
    name, found = restore(rehearsal, mounts, "latest", None, policy["rto_seconds"])
    begun = time.monotonic()
    restored = content(rehearsal, name, args.database)
    found["problems"] = []
    live = docker(
        *("exec", "-u", "postgres", args.source, "psql", "-U", args.user, "-d", "postgres"),
        *("-XAtqc", IDENTITY_SQL),
    ).strip()
    if restored["system_identifier"] != live:
        found["problems"].append("the archive belongs to another cluster")
    if not restored["rows"]:
        found["problems"].append("no table was read")
    # The operating database writes constantly, so its newest recovered commit shows the RPO.
    last = rehearsal.sql(name, "SELECT extract(epoch FROM pg_last_xact_replay_timestamp())")
    found["validation_seconds"] = time.monotonic() - begun
    found["total_seconds"] = sum(v for k, v in found.items() if k.endswith("_seconds"))
    return {
        "source": "ARCHIVE",
        "started_at": started.isoformat(),
        "lost_seconds": max(0.0, started.timestamp() - float(last)) if last else None,
        "tables_read": len(restored["rows"]),
        "restores": {"latest": found},
    }


@contextmanager
def settings_directory(text: str) -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="matchforge-pitr-") as name:
        directory = Path(name)
        (directory / "pgbackrest.conf").write_text(text)
        (directory / "pg_hba.conf").write_text("local all all trust\n")
        for path in directory.iterdir():
            path.chmod(0o600)
        yield directory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Full-size, isolated PITR restore rehearsal.")
    parser.add_argument("command", choices=("clone", "archive"))
    parser.add_argument("--image", required=True, help="built by `make pitr-image`")
    parser.add_argument("--source", default="football-forecasting-postgres-1")
    parser.add_argument("--user", default="football")
    parser.add_argument("--database", default="football")
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument(
        "--policy", type=Path, default=ROOT / "infrastructure/pitr/storage-policy.example.json"
    )
    parser.add_argument("--minutes", type=float, default=15.0, help="clone: how long to write")
    parser.add_argument("--wal-mb-per-second", type=float, default=2.0)
    parser.add_argument("--max-rate", default="100M", help="clone: pg_basebackup's read limit")
    parser.add_argument("--keep", action="store_true", help="leave the copies for inspection")
    parser.add_argument("--daily-wal-bytes", type=int, default=15_100_000_000)
    parser.add_argument("--repository", type=Path, help="archive: the repository directory")
    parser.add_argument("--settings", type=Path, help="archive: the active pgbackrest.conf")
    args = parser.parse_args(argv)
    if args.command == "archive" and not (args.repository and args.settings):
        parser.error("archive needs --repository and --settings")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", args.user):
        parser.error("--user must be a plain role name")
    policy = load_policy(args.policy)
    if args.command == "clone":
        example = (ROOT / "infrastructure/pitr/pgbackrest.conf.example").read_text()
        example = example.replace("pg1-user=football", f"pg1-user={args.user}")
        text = disposable_settings(example, secrets.token_hex(24))
    else:
        text = args.settings.read_text()
    # Turn a stop request into an exception, so the copies are removed.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    begun = datetime.now(UTC)
    with settings_directory(text) as directory:
        rehearsal = Rehearsal(args.image, args.user, directory, keep=args.keep)
        try:
            run = clone if args.command == "clone" else archive_restore
            report = run(rehearsal, args, policy)
        except RehearsalError as error:
            report = {"source": args.command.upper(), "error": str(error)}
        finally:
            rehearsal.remove()
    problems = [report["error"]] if "error" in report else verdict(report, policy)
    report |= {
        "status": "FAIL" if problems else "PASS",
        "problems": problems,
        "began_at": begun.isoformat(),
        "finished_at": datetime.now(UTC).isoformat(),
    }
    write_json(args.evidence, report)
    sys.stdout.write(json.dumps(report, indent=2) + "\n")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
