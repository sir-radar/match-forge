"""Physical release points from the standby, behind gates, with the logical point as fallback.

The release agent asks this module for a release point before it takes a logical
one. It answers only when every gate holds:

* ``infrastructure/replica/production.json`` sets ``mode`` to ``GATE``;
* the standby is ``HEALTHY`` (streaming, within the lag limit, same cluster);
* a physical point of this very cluster was restored, recovered, promoted and
  checked with pg_amcheck within ``evidence_days`` (real data, not a test cluster).

Anything else, and any failure while taking the point, returns control to the
logical mechanism, which is unchanged and keeps its own schedule and retention.
A physical point is recorded in the release catalogue only after its isolated
restore passed, so it is copied to the enrolled drive and protected like any other.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from scripts.replica_recovery import (
    LABEL,
    TAG,
    Point,
    Recovery,
    ReplicaConfig,
    ReplicaError,
    health,
    iso,
    repair_standby,
    utcnow,
)

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = ROOT / "infrastructure/replica/production.json"
MODES = ("OFF", "STANDBY", "GATE")
FORMAT = "PHYSICAL_FILES"
# Files every physical point must hold, relative to its root.
REQUIRED_MEMBERS = ("backup_label", "global/pg_control", "matchforge-snapshot.json")
# Where a physical point's files are inside its Restic snapshot.
SNAPSHOT_ROOT = "point"


@dataclass(frozen=True)
class Settings:
    mode: str = "OFF"
    primary_container: str = "football-forecasting-postgres-1"
    standby_container: str = "matchforge-standby"
    standby_volume: str = "matchforge-standby-data"
    slot: str = "matchforge_standby"
    max_slot_wal_keep: str = "16GB"
    image: str = "postgres:18.6-bookworm"
    destination: str = "internal-ssd"
    point_interval_hours: float = 6
    evidence_days: float = 7
    keep_archives: int = 4
    max_lag_bytes: int = 256 * 1024**2

    @classmethod
    def load(cls, path: Path = SETTINGS) -> Settings:
        if not path.exists():
            return cls()
        data = json.loads(path.read_text())
        settings = cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        if settings.mode not in MODES:
            raise ValueError(f"{path}: mode must be one of {', '.join(MODES)}")
        return settings


class PhysicalPoints:
    """The release agent's view of standby points: status, gate, maintenance, capture."""

    def __init__(
        self,
        settings: Settings,
        config: ReplicaConfig,
        operating_identifier: str | None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.settings, self.config, self.clock = settings, config, clock
        self.operating_identifier = operating_identifier
        self.recovery = Recovery(config, clock)

    @classmethod
    def for_agent(
        cls,
        state_dir: Path,
        environment: dict[str, str],
        repository: str,
        password_file: str,
        operating_identifier: str | None,
        settings: Settings | None = None,
        tools: Path = ROOT / ".tools",
    ) -> PhysicalPoints | None:
        settings = settings or Settings.load()
        if settings.mode == "OFF":
            return None
        config = ReplicaConfig(
            primary_container=settings.primary_container,
            standby_container=settings.standby_container,
            standby_volume=settings.standby_volume,
            state_dir=state_dir / "physical",
            restic_repository=repository,
            restic_password_file=Path(password_file),
            restic_binary=str(tools / "bin/restic"),
            restic_vm_binary=str(vm_restic(tools)),
            image=settings.image,
            database=environment.get("POSTGRES_DB", "football"),
            user=environment.get("POSTGRES_USER", "postgres"),
            slot=settings.slot,
            max_slot_wal_keep=settings.max_slot_wal_keep,
            max_lag_bytes=settings.max_lag_bytes,
        )
        return cls(settings, config, operating_identifier)

    # -- evidence and gate -----------------------------------------------------------

    def real_evidence(self) -> dict[str, Any] | None:
        """The newest verified point of the operating cluster within ``evidence_days``."""
        horizon = self.clock() - timedelta(days=self.settings.evidence_days)
        for entry in reversed(self.recovery.catalog.load()["points"]):
            if entry.get("state") != "VERIFIED":
                continue
            checks = entry.get("verification") or {}
            if (
                self.operating_identifier
                and checks.get("system_identifier") == self.operating_identifier
                and checks.get("amcheck") == "PASS"
                and checks.get("reached_target")
                and datetime.fromisoformat(entry["finished_at"].replace("Z", "+00:00")) >= horizon
            ):
                return dict(entry)
        return None

    def gate(self) -> tuple[bool, str]:
        if self.settings.mode != "GATE":
            return False, f"Physical release points are in {self.settings.mode} mode."
        state = health(self.config)["state"]
        if state != "HEALTHY":
            return False, f"Standby is {state}."
        if self.real_evidence() is None:
            return False, (
                "No physical point of the operating cluster has passed an isolated"
                f" restore in the last {self.settings.evidence_days:g} days."
            )
        return True, "Standby healthy; a physical point of this cluster passed restore."

    def status(self) -> dict[str, Any]:
        report = health(self.config)
        points = self.recovery.catalog.load()["points"]
        newest = next((p for p in reversed(points) if p.get("state") == "VERIFIED"), None)
        last = points[-1] if points else None
        opened, reason = self.gate()
        return {
            "mode": self.settings.mode,
            "standby": {
                k: report.get(k)
                for k in ("state", "lag_bytes", "replay_age_seconds", "slot", "observed_at")
            },
            "newest_verified": _summary(newest),
            "last_attempt": _summary(last),
            "real_data_evidence": _summary(self.real_evidence()),
            "gate": {"open": opened, "reason": reason},
        }

    # -- maintenance -------------------------------------------------------------------

    def due(self) -> bool:
        points = self.recovery.catalog.load()["points"]
        attempted = [p for p in points if p.get("state") in {"VERIFIED", "FAILED"}]
        if not attempted:
            return True
        last = datetime.fromisoformat(attempted[-1]["started_at"].replace("Z", "+00:00"))
        return self.clock() - last >= timedelta(hours=self.settings.point_interval_hours)

    def maintain(self, idle: bool, keep: set[str] | None = None) -> dict[str, Any]:
        """Keep the standby running; between releases, take a scheduled point.

        Runs under the release-backups lock, like the logical maintenance. Never
        raises: a problem is reported and the logical mechanism carries on.
        """
        result: dict[str, Any] = {}
        try:
            if idle:
                repair = repair_standby(self.config)
                if repair["action"] != "NONE":
                    result["repair"] = repair
                if self.due():
                    # A standby just started or rebuilt is still recovering to a
                    # consistent state; a point now would fail. Wait for a later cycle.
                    state = health(self.config)["state"]
                    if state == "HEALTHY":
                        result["scheduled_point"] = _summary(self.recovery.run_point())
                    else:
                        result["scheduled_point"] = {
                            "state": "WAITING",
                            "reason": f"Standby is {state}; the point waits until it is healthy.",
                        }
                result["forgotten_ids"] = self.forget_archives(keep or set())
        except (ReplicaError, OSError, subprocess.SubprocessError, ValueError) as error:
            result["error"] = f"{type(error).__name__}: {str(error)[:300]}"
        return result | self.status()

    def forget_archives(self, keep_ids: set[str]) -> list[str]:
        """Keep the newest ``keep_archives`` physical archives and every verified point
        the release catalogue still references; Restic prune runs with the logical one."""
        snapshots = json.loads(
            self.recovery_restic("snapshots", "--json", "--tag", TAG, "--no-lock") or "[]"
        )
        keep = {p.get("snapshot_id") for p in self.protected_points()} | keep_ids
        ordered = sorted(snapshots, key=lambda s: s["time"])
        drop = [
            s["id"]
            for s in ordered[: max(0, len(ordered) - self.settings.keep_archives)]
            if s["id"] not in keep
        ]
        if drop:
            self.recovery_restic("forget", *drop)
        return drop

    def protected_points(self) -> list[dict[str, Any]]:
        points = self.recovery.catalog.load()["points"]
        verified = [p for p in points if p.get("state") == "VERIFIED"]
        return verified[-1:]

    def recovery_restic(self, *args: str) -> str:
        return subprocess.run(
            self.recovery.restic(*args), capture_output=True, text=True, timeout=3600, check=True
        ).stdout

    # -- the release point -----------------------------------------------------------------

    def release_point(
        self,
        record: dict[str, Any],
        applied: list[int],
        rehearse: Callable[[str], dict[str, Any] | None],
        destination: dict[str, Any],
        progress: Callable[[str], None] = lambda _: None,
    ) -> dict[str, Any]:
        """Take, archive and verify a physical point; return it as a release-catalogue point.

        ``rehearse`` applies the release's migrations to the promoted, network-less
        clone, exactly as the logical rehearsal does on its restored copy.
        Raises ReplicaError when the point is not verified: the caller falls back.
        """
        recovery = Recovery(replace(self.config), self.clock)
        recovery.after_verify = lambda name: {"migrations": rehearse(name)}
        started = time.monotonic()
        result = recovery.run_point(progress)
        if result.get("state") != "VERIFIED":
            raise ReplicaError(
                str(result.get("state")), str(result.get("reason") or "not verified")
            )
        point = Point(**{k: v for k, v in result.items() if k in Point.__dataclass_fields__})
        checks = point.verification
        return {
            "kind": "RELEASE",
            "format": FORMAT,
            "destination": destination["name"],
            "destination_kind": destination["kind"],
            "repository_id": destination["repository_id"],
            "skipped_destinations": [],
            "snapshot_id": point.snapshot_id,
            "filename": SNAPSHOT_ROOT,
            # The Restic root tree ID: a SHA-256 binding every file's content.
            "sha256": point.archive_sha256,
            "bytes": point.archive_bytes,
            "archive": point.archive,
            "encrypted": True,
            "scope": "CLUSTER",
            "scope_note": (
                "Physical copy of the whole PostgreSQL cluster from the streaming standby,"
                f" consistent at {point.stop_lsn}; restored, recovered and checked in"
                " isolation before it was recorded."
            ),
            "physical_point_id": point.point_id,
            "applied_migrations": applied,
            "captured_at": point.started_at,
            "verified_at": point.finished_at,
            "toc_entries": checks.get("tables"),
            "restore_rehearsal": {
                "status": "PASS",
                "method": "PHYSICAL_RESTORE",
                "amcheck": checks.get("amcheck"),
                "reached_target": checks.get("reached_target"),
                "migrations": (checks.get("after_verify") or {}).get("migrations"),
            },
            "retention": "POLICY_PROTECTS_NEWEST_VERIFIED",
            "timings": point.timings | {"total_seconds": round(time.monotonic() - started, 1)},
            "release_id": record["release_id"],
        }


def require_isolated_clone(name: str, operating_container: str) -> None:
    """The migration rehearsal target must be this module's network-less verifier.

    A physical clone shares the operating cluster's system identifier by design, so the
    logical rehearsal's identity check cannot tell them apart; isolation can.
    """
    inspected = json.loads(
        subprocess.run(
            ["docker", "inspect", name], capture_output=True, text=True, check=True
        ).stdout
    )[0]
    labels = inspected["Config"].get("Labels") or {}
    if (
        name == operating_container
        or inspected["HostConfig"]["NetworkMode"] != "none"
        or inspected["NetworkSettings"].get("Ports")
        or labels.get(LABEL) != "verifier"
    ):
        raise ReplicaError(
            "NOT_ISOLATED", f"{name} is not an isolated verifier; no migration rehearsed."
        )


def verify_physical_copy(read_back: subprocess.Popen[bytes]) -> int:
    """Read a copied point back in full and list it; returns the number of members.

    Restic checks every blob's hash as it decrypts it, so a dump that completes has
    read every byte intact; the caller has already matched the snapshot's root tree.
    tar's listing goes to a file, never an unread pipe: a cluster has thousands of
    files, and a full pipe would stop tar reading the stream.
    """
    with tempfile.TemporaryFile() as listing:
        tar = subprocess.Popen(["tar", "-tf", "-"], stdin=subprocess.PIPE, stdout=listing)
        assert read_back.stdout is not None and tar.stdin is not None
        with contextlib.suppress(BrokenPipeError):
            while chunk := read_back.stdout.read(1 << 20):
                tar.stdin.write(chunk)
            tar.stdin.close()
        if read_back.wait(timeout=3600) != 0 or tar.wait(timeout=600) != 0:
            raise ValueError("The physical point could not be read back.")
        listing.seek(0)
        names = {n.strip("/").removeprefix("./") for n in listing.read().decode().split()}
    for member in REQUIRED_MEMBERS:
        if not any(n == member or n.endswith(f"/{member}") for n in names):
            raise ValueError(f"The physical point lacks {member}.")
    return len(names)


def vm_restic(tools: Path) -> Path:
    """The Docker VM's Restic, installed by scripts/install_restic.py --docker-vm."""
    found = sorted(tools.glob("linux-*/restic"))
    return found[0] if found else tools / "linux-aarch64/restic"


def _summary(point: dict[str, Any] | None) -> dict[str, Any] | None:
    if not point:
        return None
    keys = ("point_id", "state", "reason", "started_at", "finished_at", "stop_lsn", "timings")
    summary = {k: point.get(k) for k in keys if point.get(k) is not None}
    checks = point.get("verification") or {}
    summary |= {k: checks[k] for k in ("amcheck", "migration_version") if k in checks}
    return summary


__all__ = [
    "FORMAT",
    "PhysicalPoints",
    "Settings",
    "iso",
    "require_isolated_clone",
    "verify_physical_copy",
]
