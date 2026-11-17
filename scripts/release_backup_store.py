"""Capacity, location and retention rules for release backup repositories.

The release agent keeps its encrypted database points in a primary Restic
repository on the host's internal disk, so a point is always available even
when the optional external drive is disconnected. These rules keep that
repository from exhausting the disk and make retention unable to remove the
newest verified recoverable point. A same-disk repository protects against
database corruption and operational mistakes, not against loss or failure of
the disk itself; copies on the external drive cover that when it is attached.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

GIB = 1024**3
LOCAL_PROTECTS_AGAINST = ("DATABASE_CORRUPTION", "OPERATIONAL_MISTAKE")
LOCAL_DOES_NOT_PROTECT_AGAINST = ("DISK_FAILURE", "DEVICE_LOSS")


@dataclass(frozen=True)
class StorePolicy:
    """Owner-configured limits for one local repository."""

    max_repository_bytes: int
    min_free_bytes: int
    keep_last: int = 7
    keep_daily: int = 14
    keep_weekly: int = 8

    @classmethod
    def from_spec(cls, spec: dict[str, Any]) -> StorePolicy:
        retention = spec.get("retention", {})
        policy = cls(
            max_repository_bytes=int(spec["max_repository_bytes"]),
            min_free_bytes=int(spec["min_free_bytes"]),
            keep_last=int(retention.get("keep_last", 7)),
            keep_daily=int(retention.get("keep_daily", 14)),
            keep_weekly=int(retention.get("keep_weekly", 8)),
        )
        if (
            policy.max_repository_bytes < GIB
            or policy.min_free_bytes < GIB
            or min(policy.keep_last, policy.keep_daily, policy.keep_weekly) < 1
        ):
            raise ValueError(
                "Local backup limits need at least 1 GiB of capacity and free-space floor,"
                " and every retention count must be at least 1."
            )
        return policy

    def describe(self) -> dict[str, int]:
        return {
            "max_repository_bytes": self.max_repository_bytes,
            "min_free_bytes": self.min_free_bytes,
            "keep_last": self.keep_last,
            "keep_daily": self.keep_daily,
            "keep_weekly": self.keep_weekly,
        }


def directory_bytes(path: Path) -> int:
    """Allocated bytes under ``path``; symbolic links are not followed."""
    total = 0
    for directory, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(directory, name)).st_blocks * 512
            except FileNotFoundError:
                continue
    return total


def location_problem(path: Path, protected: Iterable[Path]) -> str | None:
    """Reject a repository inside, or containing, operating data or releases."""
    resolved = path.resolve()
    for root in protected:
        other = root.resolve()
        if resolved == other or other in resolved.parents or resolved in other.parents:
            return f"repository overlaps protected path {other}"
    info = resolved.lstat()
    if not resolved.is_dir() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        return "repository must be an owner-only directory (mode 700)"
    return None


def capacity_problem(
    policy: StorePolicy, repository_bytes: int, free_bytes: int, estimate: int
) -> str | None:
    if repository_bytes + estimate > policy.max_repository_bytes:
        return (
            f"repository would exceed its {policy.max_repository_bytes / GIB:.0f} GiB"
            f" allocation ({repository_bytes / GIB:.1f} GiB used, about"
            f" {estimate / GIB:.1f} GiB needed)"
        )
    if free_bytes - estimate < policy.min_free_bytes:
        return (
            f"writing about {estimate / GIB:.1f} GiB would leave less than the"
            f" {policy.min_free_bytes / GIB:.0f} GiB free-space floor"
            f" ({free_bytes / GIB:.1f} GiB free)"
        )
    return None


_FRACTION = re.compile(r"(\.\d{6})\d+")


def snapshot_time(value: str) -> datetime:
    """Parse Restic's nanosecond timestamps."""
    return datetime.fromisoformat(_FRACTION.sub(r"\1", value.replace("Z", "+00:00")))


def retention_plan(
    snapshots: list[dict[str, Any]], policy: StorePolicy, protected: set[str]
) -> tuple[set[str], list[str]]:
    """Return the snapshot IDs to keep and to forget.

    Nothing is forgotten unless at least one protected (verified) point is
    present in the repository, and protected points are always kept.
    """
    ordered = sorted(snapshots, key=lambda s: snapshot_time(s["time"]), reverse=True)
    ids = {s["id"] for s in ordered}
    if not protected & ids:
        return ids, []
    keep = protected & ids
    keep |= {s["id"] for s in ordered[: policy.keep_last]}
    days: set[Any] = set()
    weeks: set[Any] = set()
    for item in ordered:
        at = snapshot_time(item["time"])
        if at.date() not in days and len(days) < policy.keep_daily:
            days.add(at.date())
            keep.add(item["id"])
        week = at.isocalendar()[:2]
        if week not in weeks and len(weeks) < policy.keep_weekly:
            weeks.add(week)
            keep.add(item["id"])
    return keep, [s["id"] for s in ordered if s["id"] not in keep]
