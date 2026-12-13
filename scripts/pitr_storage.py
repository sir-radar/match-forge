"""Storage and recovery-point guard for the proposed pgBackRest PITR archive (inactive).

``evaluate`` turns one observation of PostgreSQL's WAL state, the pgBackRest
repository and the free space of both volumes into alerts, a single level, the
workloads that may start, and safe responses. It never proposes deleting recovery
data: space comes only from policy expiration, added capacity or less WAL.

``expire`` runs pgBackRest's own retention and nothing else. It refuses unless the newest
full backup is valid with continuous WAL, compares the repository before and after, and
on any finding writes a hold that refuses later expirations until a person clears it.
It never uses ``pgbackrest stop``, which would also stop WAL archiving. WAL continuity is
checked here because ``pgbackrest verify`` reports ``ok`` when a whole segment is missing.

PITR is not enabled. The thresholds, recovery window and allocations come from
``infrastructure/pitr/storage-policy.example.json``.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

LEVELS = ("OK", "NOTICE", "WARNING", "CRITICAL")
POLICY_PATH = (
    Path(__file__).resolve().parents[1] / "infrastructure/pitr/storage-policy.example.json"
)

# Workloads the guard admits. WAL archiving and policy expiration are never refused:
# refusing them would lose recovery points or keep space that policy may reclaim.
ESSENTIAL = ("WAL_ARCHIVING", "POLICY_EXPIRATION")
WORKLOADS = (*ESSENTIAL, "SCHEDULED_BACKUP", "NONESSENTIAL")

# 16 MiB segments: timeline, log and segment numbers, 256 segments to a log.
SEGMENT = re.compile(r"(?:^|/)([0-9A-F]{8})([0-9A-F]{8})([0-9A-F]{8})-[0-9a-f]{40}")
# Share of the filesystem a scheduled backup must leave free.
BACKUP_RESERVE = 0.05


@dataclass(frozen=True)
class Alert:
    code: str
    level: str
    detail: str


@dataclass
class Assessment:
    level: str = "OK"
    alerts: list[Alert] = field(default_factory=list)
    admit: dict[str, bool] = field(default_factory=dict)
    responses: list[str] = field(default_factory=list)

    def raise_to(self, code: str, level: str, detail: str) -> None:
        self.alerts.append(Alert(code, level, detail))
        if LEVELS.index(level) > LEVELS.index(self.level):
            self.level = level

    def describe(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "alerts": [alert.__dict__ for alert in self.alerts],
            "admit": self.admit,
            "responses": self.responses,
        }


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if at.tzinfo is None:
        raise ValueError(f"timestamp without UTC offset: {value}")
    return at


def load_policy(path: Path = POLICY_PATH) -> dict[str, Any]:
    policy: dict[str, Any] = json.loads(path.read_text())
    thresholds = policy["thresholds_percent"]
    if not 0 < thresholds["notice"] < thresholds["warning"] < thresholds["critical"] < 100:
        raise ValueError("thresholds must rise strictly between 0 and 100 percent")
    if policy["recovery_window_days"] < 1 or policy["rpo_seconds"] < 1:
        raise ValueError("recovery window and RPO must be positive")
    return policy


def usage_percent(volume: Mapping[str, Any], allocation: int | None) -> float:
    """The higher of filesystem use and use of the recovery data's own allocation."""
    total, free = int(volume["total_bytes"]), int(volume["free_bytes"])
    if total <= 0 or free < 0 or free > total:
        raise ValueError("volume sizes are inconsistent")
    percent = 100.0 * (total - free) / total
    if allocation:
        percent = max(percent, 100.0 * int(volume.get("recovery_bytes", 0)) / allocation)
    return percent


def threshold_level(percent: float, thresholds: Mapping[str, float]) -> str:
    for level in ("critical", "warning", "notice"):
        if percent >= thresholds[level]:
            return level.upper()
    return "OK"


def backups(info: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Backups of the single stanza in ``pgbackrest info --output=json``, oldest first."""
    if len(info) != 1:
        raise ValueError("expected exactly one stanza in pgbackrest info")
    found = []
    for backup in info[0].get("backup", []):
        found.append(
            {
                "label": backup["label"],
                "type": backup["type"],
                "prior": backup.get("prior"),
                "start": datetime.fromtimestamp(backup["timestamp"]["start"], UTC),
                "stop": datetime.fromtimestamp(backup["timestamp"]["stop"], UTC),
                "archive_start": backup["archive"]["start"],
                "repo_bytes": int(backup["info"]["repository"].get("delta", 0)),
                "error": bool(backup.get("error")),
            }
        )
    return sorted(found, key=lambda b: b["start"])


def segment_number(name: str) -> int:
    """Position of a WAL segment name in the WAL stream, whatever its timeline."""
    return int(name[8:16], 16) * 256 + int(name[16:24], 16)


def archived_segments(paths: Iterable[str]) -> set[int]:
    """Segments in a ``pgbackrest repo-ls`` listing; history and partial files are ignored."""
    return {int(m[2], 16) * 256 + int(m[3], 16) for p in paths if (m := SEGMENT.search(p))}


def missing_segments(segments: set[int], start: int) -> int:
    """Segments absent between ``start`` and the newest archived one."""
    if not segments or start > max(segments):
        return 1
    return sum(number not in segments for number in range(start, max(segments) + 1))


def oldest_recoverable(info: Sequence[Mapping[str, Any]], segments: set[int]) -> datetime | None:
    """Earliest moment from which every later one is restorable; None when there is none."""
    usable = [b for b in backups(info) if not b["error"]]
    for backup in usable:
        if not missing_segments(segments, segment_number(backup["archive_start"])):
            stop: datetime = backup["stop"]
            return stop
    return None


def evaluate(  # noqa: C901, PLR0912 - one ordered list of independent checks
    observation: Mapping[str, Any], policy: Mapping[str, Any], now: datetime
) -> Assessment:
    result = Assessment()
    thresholds = policy["thresholds_percent"]
    volume_levels: dict[str, str] = {}
    for name in ("repository", "database"):
        volume = (observation.get("volumes") or {}).get(name)
        if volume is None:
            result.raise_to(
                "OBSERVATION_INCOMPLETE",
                "CRITICAL",
                f"No free-space reading for the {name} volume.",
            )
            volume_levels[name] = "CRITICAL"
            continue
        allocation = policy["volumes"][name].get("allocation_bytes")
        percent = usage_percent(volume, allocation)
        level = threshold_level(percent, thresholds)
        volume_levels[name] = level
        if level != "OK":
            result.raise_to(f"STORAGE_{level}", level, f"The {name} volume is {percent:.1f}% used.")

    archiver = observation.get("archiver")
    if archiver is None:
        result.raise_to("OBSERVATION_INCOMPLETE", "CRITICAL", "No pg_stat_archiver reading.")
    else:
        last_archived = parse_time(archiver.get("last_archived_at"))
        last_failed = parse_time(archiver.get("last_failed_at"))
        previous = observation.get("previous_failed_count")
        if (previous is not None and archiver["failed_count"] > previous) or (
            last_failed and (last_archived is None or last_failed > last_archived)
        ):
            result.raise_to(
                "ARCHIVE_FAILING", "CRITICAL", "archive_command failed since the last reading."
            )
        ready = int(observation.get("ready_segments", 0))
        lag = (now - last_archived).total_seconds() if last_archived else None
        # WAL in a segment PostgreSQL has not finished is unprotected too.
        waiting = ready or int(observation.get("unarchived_bytes", 0)) > 0
        if waiting and (lag is None or lag > policy["rpo_seconds"]):
            result.raise_to(
                "RPO_AT_RISK",
                "CRITICAL",
                f"{ready} finished WAL segment(s) wait to be archived. Last archived: "
                + ("never" if lag is None else f"{lag:.0f} s ago")
                + f"; the objective is {policy['rpo_seconds']} s.",
            )
    if int(observation.get("pg_wal_bytes", 0)) > policy["pg_wal_warning_bytes"]:
        result.raise_to(
            "PG_WAL_GROWING",
            "WARNING",
            f"pg_wal holds {observation['pg_wal_bytes']} bytes; archiving or a slot retains WAL.",
        )
    for slot in observation.get("slots") or []:
        if slot.get("wal_status") in ("unreserved", "lost"):
            result.raise_to(
                "SLOT_WAL_LOST",
                "CRITICAL",
                f"Replication slot {slot['name']} is {slot['wal_status']}.",
            )
        elif (
            not slot.get("active")
            and int(slot.get("retained_bytes") or 0) > policy["slot_retained_warning_bytes"]
        ):
            result.raise_to(
                "SLOT_RETAINING_WAL",
                "WARNING",
                f"Inactive slot {slot['name']} retains {slot['retained_bytes']} bytes of WAL.",
            )

    info = observation.get("pgbackrest_info")
    segments = observation.get("archived_segments")
    fulls: list[dict[str, Any]] = []
    if info is None or segments is None:
        result.raise_to("OBSERVATION_INCOMPLETE", "CRITICAL", "No pgBackRest repository reading.")
    else:
        fulls = [b for b in backups(info) if not b["error"] and b["type"] == "full"]
        if not fulls:
            result.raise_to("NO_FULL_BACKUP", "CRITICAL", "The repository holds no usable full.")
        else:
            if now - fulls[-1]["stop"] > timedelta(hours=policy["max_full_age_hours"]):
                result.raise_to("BACKUP_STALE", "WARNING", "The newest full backup is overdue.")
            present = set(segments)
            if gap := missing_segments(present, segment_number(fulls[0]["archive_start"])):
                result.raise_to(
                    "WAL_GAP",
                    "CRITICAL",
                    f"{gap} WAL segment(s) are missing after the oldest full backup.",
                )
            window = timedelta(days=policy["recovery_window_days"])
            oldest = oldest_recoverable(info, present)
            if oldest is None:
                result.raise_to(
                    "WINDOW_BROKEN", "CRITICAL", "No backup has continuous WAL to the archive end."
                )
            elif oldest > now - window:
                # A repository younger than the window is still building it.
                building = fulls[0]["stop"] == oldest and not observation.get("window_reached")
                result.raise_to(
                    "WINDOW_BUILDING" if building else "WINDOW_SHORT",
                    "NOTICE" if building else "CRITICAL",
                    f"Recovery reaches back to {oldest.isoformat()}, not {window.days} days.",
                )

    repository_level = volume_levels.get("repository", "CRITICAL")
    database_level = volume_levels.get("database", "CRITICAL")
    critical = "CRITICAL" in (repository_level, database_level) or any(
        alert.code == "OBSERVATION_INCOMPLETE" for alert in result.alerts
    )
    result.admit = {
        "WAL_ARCHIVING": True,
        "POLICY_EXPIRATION": True,
        # Old WAL can expire only after a newer full exists, so a full filesystem is the
        # only reason to refuse one; a threshold alone would make growth permanent.
        "SCHEDULED_BACKUP": backup_fits(observation, fulls),
        "NONESSENTIAL": not critical,
    }
    if not result.admit["SCHEDULED_BACKUP"]:
        result.raise_to(
            "BACKUP_DOES_NOT_FIT", "CRITICAL", "The next full backup has no room in the repository."
        )
    result.responses = responses(result)
    return result


def backup_fits(observation: Mapping[str, Any], fulls: Sequence[Mapping[str, Any]]) -> bool:
    """Whether a full 20% larger than the newest one leaves the filesystem its reserve."""
    volume = (observation.get("volumes") or {}).get("repository")
    if volume is None:
        return False
    needed = 1.2 * fulls[-1]["repo_bytes"] if fulls else 0.0
    return bool(volume["free_bytes"] - needed >= BACKUP_RESERVE * volume["total_bytes"])


def responses(result: Assessment) -> list[str]:
    codes = {alert.code for alert in result.alerts}
    found = []
    if codes & {"STORAGE_NOTICE", "STORAGE_WARNING"}:
        found.append(
            "Run policy expiration if it is due; compare growth with the measured WAL rate."
        )
    if codes & {"STORAGE_WARNING", "STORAGE_CRITICAL", "PG_WAL_GROWING"}:
        found.append(
            "Reduce WAL volume (wal_compression, checkpoint spacing) and add or move capacity."
        )
    if "STORAGE_CRITICAL" in codes or not result.admit.get("NONESSENTIAL", True):
        found.append(
            "Refuse new nonessential work: logical dumps beyond policy, restore rehearsals,"
            " benchmarks and disposable clusters."
        )
    if codes & {"ARCHIVE_FAILING", "RPO_AT_RISK"}:
        found.append(
            "Restore archiving (pgbackrest check); pg_wal keeps every unarchived segment."
            " After a gap, take a full backup to start a new chain."
        )
    if codes & {"WAL_GAP", "WINDOW_SHORT", "WINDOW_BROKEN", "NO_FULL_BACKUP"}:
        found.append(
            "Take a full backup now and keep every existing one until the window is whole again."
        )
    found.append("Never delete archived WAL or backup sets by hand to make room.")
    return found


def verify_expiration(
    before: tuple[Sequence[Mapping[str, Any]], set[int]],
    after: tuple[Sequence[Mapping[str, Any]], set[int]],
    policy: Mapping[str, Any],
    now: datetime,
) -> list[str]:
    """Problems with an expiration; empty when the recovery window survived it.

    Each side is ``pgbackrest info`` and the archived segments read with it. Segments
    archived, but not backups taken, while it ran are expected.
    """
    problems: list[str] = []
    kept = [b for b in backups(after[0]) if not b["error"]]
    if not any(b["type"] == "full" for b in kept):
        problems.append("No usable full backup remains.")
    labels = {b["label"] for b in kept}
    for backup in kept:
        if backup["prior"] and backup["prior"] not in labels:
            problems.append(f"{backup['label']} lost the backup it depends on ({backup['prior']}).")
        if missing_segments(after[1], segment_number(backup["archive_start"])):
            problems.append(f"{backup['label']} no longer has continuous WAL.")
    window_start = now - timedelta(days=policy["recovery_window_days"])
    reached_before, reached_after = oldest_recoverable(*before), oldest_recoverable(*after)
    # The reach may shrink only down to the window, never into it.
    if reached_before and (
        reached_after is None or reached_after > max(reached_before, window_start)
    ):
        problems.append(
            f"Recovery now reaches back to {reached_after and reached_after.isoformat()},"
            f" inside the {policy['recovery_window_days']}-day window."
        )
    return problems


class Cluster:
    """Runs the tools where PostgreSQL runs, for example through ``docker exec``."""

    def __init__(self, prefix: Sequence[str], config: str, stanza: str, psql: Sequence[str]):
        self.prefix, self.psql = list(prefix), list(psql)
        self.backrest = ["pgbackrest", f"--config={config}", f"--stanza={stanza}"]
        self.stanza = stanza

    def run(self, *command: str) -> str:
        done = subprocess.run(
            [*self.prefix, *command], capture_output=True, text=True, check=False, timeout=7200
        )
        if done.returncode:
            detail = (done.stderr or done.stdout).strip().splitlines()
            raise RuntimeError(
                f"{command[0]} failed: {detail[-1][:300] if detail else 'no output'}"
            )
        return done.stdout

    def manager(self, *arguments: str) -> str:
        return self.run(*self.backrest, *arguments)

    def info(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = json.loads(self.manager("--output=json", "info"))
        return found

    def segments(self) -> set[int]:
        return archived_segments(
            self.manager("repo-ls", "--recurse", f"archive/{self.stanza}").splitlines()
        )

    def volume(self, path: str) -> dict[str, int]:
        _, blocks, _, free = self.run("df", "-Pk", path).splitlines()[-1].split()[:4]
        return {"total_bytes": int(blocks) * 1024, "free_bytes": int(free) * 1024}

    def database(self) -> dict[str, Any]:
        found: dict[str, Any] = json.loads(self.run(*self.psql, "-XAtqc", DATABASE_SQL))
        return found


# Read-only. Needs pg_monitor for the WAL directories.
DATABASE_SQL = """
SELECT json_build_object(
  'archive_mode', current_setting('archive_mode'),
  'pg_wal_bytes', (SELECT coalesce(sum(size), 0) FROM pg_ls_waldir()),
  'ready_segments', (SELECT count(*) FROM pg_ls_archive_statusdir() WHERE name LIKE '%.ready'),
  'unarchived_bytes', CASE WHEN a.last_archived_wal IS NULL
      OR left(pg_walfile_name(pg_current_wal_insert_lsn()), 24) > a.last_archived_wal
      THEN (SELECT file_offset FROM pg_walfile_name_offset(pg_current_wal_insert_lsn()))
      ELSE 0 END,
  'archiver', json_build_object('archived_count', a.archived_count,
      'failed_count', a.failed_count, 'last_archived_at', a.last_archived_time,
      'last_failed_at', a.last_failed_time),
  'slots', (SELECT coalesce(json_agg(json_build_object('name', slot_name, 'active', active,
      'wal_status', wal_status, 'retained_bytes',
      pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn))), '[]') FROM pg_replication_slots))
FROM pg_stat_archiver a
"""


def observe(
    cluster: Cluster, data_path: str, repository_path: str, previous: Mapping[str, Any]
) -> dict[str, Any]:
    """Read everything ``evaluate`` needs. An unreadable repository is left out, not guessed."""
    found = cluster.database()
    found["volumes"] = {
        "database": cluster.volume(data_path),
        "repository": {
            **cluster.volume(repository_path),
            "recovery_bytes": int(cluster.run("du", "-sk", repository_path).split()[0]) * 1024,
        },
    }
    try:
        found["pgbackrest_info"] = cluster.info()
        found["archived_segments"] = sorted(cluster.segments())
    except (RuntimeError, ValueError):
        found["pgbackrest_info"] = found["archived_segments"] = None
    if "archiver" in previous:
        found["previous_failed_count"] = previous["archiver"]["failed_count"]
    found["window_reached"] = bool(previous.get("window_reached"))
    return found


def expire(
    cluster: Cluster, policy: Mapping[str, Any], hold: Path, clock: Callable[[], datetime]
) -> list[str]:
    """Run the retention policy once; return problems. A failed check leaves ``hold``.

    ``clock`` is read after pgBackRest ran: it keeps the newest full that is older than
    the window by its own clock, so an earlier reading would put that backup inside it.
    """
    if hold.exists():
        return [f"An earlier expiration failed its check; review {hold} before retrying."]
    before = cluster.info(), cluster.segments()
    fulls = [b for b in backups(before[0]) if b["type"] == "full" and not b["error"]]
    if not fulls:
        return ["Refused: the repository holds no usable full backup."]
    newest = fulls[-1]
    if missing_segments(before[1], segment_number(newest["archive_start"])):
        return [f"Refused: WAL after the newest full backup {newest['label']} has a gap."]
    report = cluster.manager("--output=text", "--verbose", f"--set={newest['label']}", "verify")
    if f"backup: {newest['label']}, status: valid" not in report:
        return [f"Refused: the newest full backup {newest['label']} did not verify."]
    cluster.manager("expire")
    now = clock()
    after = cluster.info(), cluster.segments()
    problems = verify_expiration(before, after, policy, now)
    if problems:
        hold.write_text(json.dumps({"at": now.isoformat(), "problems": problems}, indent=2) + "\n")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Guard the PITR archive's storage and window.")
    parser.add_argument("command", choices=("status", "expire"))
    parser.add_argument("--exec", default="", help="prefix, e.g. 'docker exec -u postgres NAME'")
    parser.add_argument("--psql", default="psql -d postgres", help="psql command and connection")
    parser.add_argument("--config", default="/etc/pgbackrest/pgbackrest.conf")
    parser.add_argument("--stanza", default="operating")
    parser.add_argument("--data-path", default="/var/lib/postgresql")
    parser.add_argument("--repository-path", default="/var/lib/pgbackrest")
    parser.add_argument("--policy", type=Path, default=POLICY_PATH)
    parser.add_argument("--state", type=Path, required=True, help="directory for the last reading")
    args = parser.parse_args(argv)
    policy = load_policy(args.policy)
    cluster = Cluster(shlex.split(args.exec), args.config, args.stanza, shlex.split(args.psql))
    args.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    now = datetime.now(UTC)
    if args.command == "expire":
        problems = expire(
            cluster, policy, args.state / "expiration-hold.json", lambda: datetime.now(UTC)
        )
        sys.stdout.write(json.dumps({"problems": problems}, indent=2) + "\n")
        return 1 if problems else 0
    last = args.state / "last-observation.json"
    previous = json.loads(last.read_text()) if last.exists() else {}
    observation = observe(cluster, args.data_path, args.repository_path, previous)
    assessment = evaluate(observation, policy, now)
    codes = {alert.code for alert in assessment.alerts}
    observation["window_reached"] = observation["window_reached"] or not codes & {
        "WINDOW_BUILDING",
        "WINDOW_SHORT",
        "WINDOW_BROKEN",
        "NO_FULL_BACKUP",
        "OBSERVATION_INCOMPLETE",
    }
    last.write_text(json.dumps(observation) + "\n")
    sys.stdout.write(json.dumps(assessment.describe(), indent=2) + "\n")
    return 0 if assessment.level in ("OK", "NOTICE") else 1


if __name__ == "__main__":
    raise SystemExit(main())
