"""Runs the PITR archive's monitoring, daily full backup and retention, and tells releases
and operations what the archive's state allows. Inactive unless configured.

Nothing here runs until the release agent's configuration has ``"pitr": {"enabled": true}``
(docs/recovery.md, "PITR activation"). Two launchd jobs then call it:

- ``monitor``, every minute, writes ``pitr/status.json``. It is separate from the release
  agent, whose cycle can be busy for an hour, far longer than the recovery point objective.
- ``maintain`` takes the daily full backup when one is due and then runs the guarded
  expiration (``scripts.pitr_storage.expire``). It holds the backup lock the release agent
  and the operations use, so only one backup loads the host at a time.

``gate`` reads that status for the release agent and the operation worker. It can hold back
new work while recovery storage is critical. It never replaces a backup: ``would_cover``
only records whether the archive could have, as evidence for a later owner decision.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from scripts.pitr_storage import (
    LEVELS,
    Cluster,
    backups,
    evaluate,
    expire,
    load_policy,
    observe,
    parse_time,
)

Clock = Callable[[], datetime]
# A reading older than this says nothing about the recovery point any more.
STATUS_MAX_AGE = timedelta(minutes=5)
BACKUP_INTERVAL = timedelta(hours=24)
RETRY_AFTER_FAILURE = timedelta(hours=1)
# Alerts that leave the archive usable as a recovery point.
HARMLESS = frozenset({"STORAGE_NOTICE", "STORAGE_WARNING", "PG_WAL_GROWING", "SLOT_RETAINING_WAL"})


@dataclass(frozen=True)
class Settings:
    policy: dict[str, Any]
    directory: Path
    cluster: Cluster
    data_path: str
    repository_path: str

    @property
    def status(self) -> Path:
        return self.directory / "status.json"

    @property
    def hold(self) -> Path:
        return self.directory / "expiration-hold.json"

    @property
    def evidence(self) -> Path:
        return self.directory / "restore-evidence.json"


def load_settings(value: Mapping[str, Any] | None, state_dir: Path) -> Settings | None:
    """The configured archive, or None unless it is explicitly enabled."""
    if not value or value.get("enabled") is not True:
        return None
    container = str(value.get("container", "football-forecasting-postgres-1"))
    return Settings(
        policy=load_policy(Path(value["policy"])),
        directory=state_dir / "pitr",
        cluster=Cluster(
            ["docker", "exec", "-u", "postgres", container],
            str(value.get("config", "/etc/pgbackrest/pgbackrest.conf")),
            str(value.get("stanza", "operating")),
            ["psql", "-U", str(value["database_user"]), "-d", "postgres"],
        ),
        data_path=str(value.get("data_path", "/var/lib/postgresql")),
        repository_path=str(value.get("repository_path", "/var/lib/pgbackrest")),
    )


def read_json(path: Path) -> dict[str, Any]:
    """The file's object, or an empty one when it is absent or unreadable."""
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def write_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, indent=2, default=str) + "\n")
    temporary.chmod(0o600)
    temporary.replace(path)


def restore_problem(settings: Settings, now: datetime) -> str | None:
    """Why the latest restore from the operating archive does not prove it, if it does not."""
    evidence = read_json(settings.evidence)
    if evidence.get("source") != "ARCHIVE" or evidence.get("status") != "PASS":
        return "No restore from the operating archive has passed."
    finished = parse_time(evidence.get("finished_at"))
    limit = timedelta(days=settings.policy["max_restore_proof_age_days"])
    if finished is None or now - finished > limit:
        return f"The last passing restore is older than {limit.days} days."
    return None


def monitor(settings: Settings, now: datetime) -> dict[str, Any]:
    """Take one reading, judge it and publish it. A failed reading is published as critical."""
    observed_file = settings.directory / "last-observation.json"
    previous = read_json(observed_file)
    try:
        observation = observe(
            settings.cluster, settings.data_path, settings.repository_path, previous
        )
        error = None
    except Exception as failure:  # noqa: BLE001 - an unreadable archive is itself the finding
        observation, error = {}, f"{type(failure).__name__}: {str(failure)[:200]}"
    assessment = evaluate(observation, settings.policy, now)
    codes = {alert.code for alert in assessment.alerts}
    if error is None:
        observation["window_reached"] = observation["window_reached"] or not codes & {
            "WINDOW_BUILDING",
            "WINDOW_SHORT",
            "WINDOW_BROKEN",
            "NO_FULL_BACKUP",
            "OBSERVATION_INCOMPLETE",
        }
        # A failed reading keeps the last one, so archive failures are still counted from it.
        write_json(observed_file, observation)
        if observation.get("archive_mode") == "off":
            assessment.raise_to("ARCHIVING_OFF", "CRITICAL", "PostgreSQL runs with archiving off.")
    else:
        assessment.raise_to("MONITOR_FAILED", "CRITICAL", error)
    if settings.hold.exists():
        assessment.raise_to(
            "EXPIRATION_HELD", "WARNING", "An expiration failed its check; review the hold file."
        )
    maintenance = read_json(settings.directory / "maintenance.json")
    if problem := maintenance.get("error"):
        assessment.raise_to("MAINTENANCE_FAILED", "WARNING", str(problem))
    if problem := restore_problem(settings, now):
        assessment.raise_to("RESTORE_UNPROVEN", "WARNING", problem)

    before = read_json(settings.status)
    status = {"observed_at": now.isoformat(), **assessment.describe()}
    write_json(settings.status, status)
    if [a["code"] for a in before.get("alerts", [])] != [a["code"] for a in status["alerts"]]:
        # One line for each change keeps the launchd log a short history of alerts.
        sys.stdout.write(f"{now.isoformat()} {status['level']} {summary(status) or 'clear'}\n")
    return status


def summary(status: Mapping[str, Any]) -> str:
    """The alerts worth an owner's attention, most severe first."""
    alerts = sorted(
        (a for a in status.get("alerts", []) if a["level"] != "NOTICE"),
        key=lambda a: -LEVELS.index(a["level"]),
    )
    return " ".join(f"[{a['code']}] {a['detail']}" for a in alerts)


def maintain(settings: Settings, clock: Clock) -> str:
    """Take the full backup if it is due, then expire by policy. The caller holds the lock."""
    record_file = settings.directory / "maintenance.json"
    record = read_json(record_file)
    now = clock()
    failed_at = parse_time(record.get("failed_at"))
    if failed_at and now - failed_at < RETRY_AFTER_FAILURE:
        return "BACKING_OFF"
    try:
        status = monitor(settings, now)
        fulls = [
            b for b in backups(settings.cluster.info()) if b["type"] == "full" and not b["error"]
        ]
        outcome = "NOT_DUE"
        if not fulls or now - fulls[-1]["start"] >= BACKUP_INTERVAL:
            if not status["admit"]["SCHEDULED_BACKUP"]:
                raise RuntimeError("The daily full backup does not fit or its space is unknown.")
            settings.cluster.manager("--type=full", "backup")
            record["last_full_at"] = clock().isoformat()
            # Old WAL can expire only once a newer full exists.
            record["expiration_due"] = True
            outcome = "BACKED_UP"
        if record.get("expiration_due"):
            if problems := expire(settings.cluster, settings.policy, settings.hold, clock):
                raise RuntimeError("Expiration: " + " ".join(problems))
            record.update(expiration_due=False, last_expired_at=clock().isoformat())
        record.update(error=None, failed_at=None)
    except Exception as failure:  # noqa: BLE001 - recorded, alerted and retried
        record.update(error=str(failure)[:400], failed_at=clock().isoformat())
        outcome = "FAILED"
    write_json(record_file, record)
    monitor(settings, clock())
    return outcome


@dataclass(frozen=True)
class Gate:
    """What the archive's state means for new work. It never waives an existing backup."""

    enabled: bool
    would_cover: bool
    reasons: tuple[str, ...] = ()
    hold: str | None = None
    message: str = ""

    def describe(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "would_cover": self.would_cover,
            "relied_on": False,
            "reasons": list(self.reasons),
        }


def gate(settings: Settings | None, now: datetime) -> Gate:
    if settings is None:
        return Gate(False, False, ("PITR is not enabled.",))
    status = read_json(settings.status)
    try:
        observed = parse_time(status.get("observed_at"))
        alerts = {str(a["code"]): str(a["detail"]) for a in status.get("alerts", [])}
        message = summary(status)
    except (KeyError, TypeError, ValueError):
        observed, alerts, message = None, {}, ""
    if observed is None or now - observed > STATUS_MAX_AGE:
        # Not a reason to hold work: every existing backup still runs.
        since = observed.isoformat() if observed else "it was enabled"
        stale = f"The PITR monitor has no reading since {since}."
        return Gate(True, False, (stale,), message=f"[MONITOR_STALE] {stale}")
    blocking = tuple(sorted(set(alerts) - HARMLESS))
    hold = None
    if "STORAGE_CRITICAL" in alerts:
        hold = (
            f"Recovery storage is critical: {alerts['STORAGE_CRITICAL']} New backup and"
            " migration work waits until policy expiration or added capacity frees space."
        )
    return Gate(True, not blocking, blocking, hold, message)


def main(argv: list[str] | None = None) -> int:
    from scripts.release_agent import resource_lock

    parser = argparse.ArgumentParser(description="PITR archive monitoring and maintenance.")
    parser.add_argument("command", choices=("monitor", "maintain"))
    parser.add_argument("config", type=Path, help="the release agent's configuration")
    args = parser.parse_args(argv)
    value = json.loads(args.config.read_text())
    state_dir = Path(value["workspace"]) / ".local" / "release-agent"
    settings = load_settings(value.get("pitr"), state_dir)
    if settings is None:
        sys.stdout.write("PITR is not enabled; nothing to do.\n")
        return 0

    def clock() -> datetime:
        return datetime.now(UTC)

    if args.command == "monitor":
        monitor(settings, clock())
        return 0
    with resource_lock(state_dir, "release-backups") as acquired:
        outcome = maintain(settings, clock) if acquired else "BUSY"
    if outcome not in ("NOT_DUE", "BACKING_OFF", "BUSY"):
        sys.stdout.write(f"{clock().isoformat()} {outcome}\n")
    return 1 if outcome == "FAILED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
