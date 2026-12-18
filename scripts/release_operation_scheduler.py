"""Conflict-aware operation scheduler and persistent distributed resource locking."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import socket
import uuid
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from scripts import release_operations as operations

SCHEDULER_ADVISORY_KEY = "matchforge_release_op_scheduler"
DEFAULT_LEASE_SECONDS = 180


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso(raw: str) -> datetime:
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


@dataclass(frozen=True)
class AcquisitionResult:
    acquired: bool
    execution_token: str | None
    blocking_operations: list[str] = field(default_factory=list)
    conflicting_resources: list[str] = field(default_factory=list)
    evaluated_at: str = ""
    held_resources: dict[str, list[str]] = field(
        default_factory=lambda: {"read": [], "write": []}
    )


def _normalize_claims(
    read_resources: Collection[str],
    write_resources: Collection[str],
) -> tuple[set[str], set[str]]:
    write_set = set(write_resources)
    # A write claim subsumes a read claim on the same resource.
    read_set = set(read_resources) - write_set
    if not read_set and not write_set:
        write_set = {operations.CONSERVATIVE_WRITE_RESOURCE}
    return read_set, write_set


def _group_claims_by_operation(
    rows: Iterable[tuple[str, str, str, str]],
) -> dict[str, dict[str, Any]]:
    """Group (operation_id, execution_token, resource_name, claim_mode) rows by operation."""
    grouped: dict[str, dict[str, Any]] = {}
    for op_id, token, resource_name, mode in rows:
        entry = grouped.setdefault(
            op_id,
            {"token": str(token), "read": set(), "write": set()},
        )
        if mode == "WRITE":
            entry["write"].add(resource_name)
        else:
            entry["read"].add(resource_name)
    return grouped


def _evaluate_conflicts(
    operation_id: str,
    execution_token: str,
    req_read: set[str],
    req_write: set[str],
    active_by_op: dict[str, dict[str, Any]],
    waiting_queue: list[dict[str, Any]] | None = None,
) -> tuple[list[str], list[str], bool]:
    """Return (blocking_operations, conflicting_resources, already_held_by_self)."""
    if existing := active_by_op.get(operation_id):
        if existing["token"] == execution_token:
            return [], [], True
        # Duplicate concurrent start request for the same operation ID.
        return [operation_id], sorted(req_read | req_write), False

    blockers: list[str] = []
    conflicts: set[str] = set()
    for holder_id, holder in sorted(active_by_op.items()):
        overlap = operations.resources_conflict(
            req_read, req_write, holder["read"], holder["write"]
        )
        if overlap:
            blockers.append(holder_id)
            conflicts.update(overlap)

    if blockers:
        return blockers, sorted(conflicts), False

    # Fairness guard: if an older waiting operation conflicts with this request,
    # defer so the older waiting operation is not starved indefinitely.
    if waiting_queue:
        for waiter in waiting_queue:
            w_id = str(waiter.get("operation_id") or "")
            if not w_id or w_id == operation_id:
                continue
            w_read = set(waiter.get("read") or ())
            w_write = set(waiter.get("write") or ())
            overlap = operations.resources_conflict(req_read, req_write, w_read, w_write)
            if overlap:
                blockers.append(w_id)
                conflicts.update(overlap)
        if blockers:
            return blockers, sorted(conflicts), False

    return [], [], False


class PostgresResourceLockStore:
    """PostgreSQL-backed distributed resource lock store using advisory-locked transactions."""

    def acquire(
        self,
        conn: Any,
        operation_id: str,
        read_resources: Collection[str],
        write_resources: Collection[str],
        *,
        execution_token: str | None = None,
        owner_pid: int | None = None,
        owner_host: str | None = None,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        now: datetime | None = None,
        waiting_queue: list[dict[str, Any]] | None = None,
    ) -> AcquisitionResult:
        current = now or _utcnow()
        token = execution_token or str(uuid.uuid4())
        pid = owner_pid or os.getpid()
        host = owner_host or socket.gethostname() or "localhost"
        req_read, req_write = _normalize_claims(read_resources, write_resources)
        expires_at = current + timedelta(seconds=lease_seconds)

        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (SCHEDULER_ADVISORY_KEY,))
            conn.execute(
                "DELETE FROM football.release_operation_resource_claims WHERE lease_expires_at <= %s",
                (current,),
            )
            rows = conn.execute(
                """
                SELECT operation_id, execution_token::text, resource_name, claim_mode
                FROM football.release_operation_resource_claims
                """
            ).fetchall()
            active = _group_claims_by_operation(rows)
            blockers, conflicts, self_held = _evaluate_conflicts(
                operation_id, token, req_read, req_write, active, waiting_queue=waiting_queue
            )
            if blockers:
                return AcquisitionResult(
                    acquired=False,
                    execution_token=None,
                    blocking_operations=blockers,
                    conflicting_resources=conflicts,
                    evaluated_at=_iso(current),
                )
            if self_held:
                conn.execute(
                    """
                    UPDATE football.release_operation_resource_claims
                    SET heartbeat_at = %s, lease_expires_at = %s, owner_pid = %s, owner_host = %s
                    WHERE operation_id = %s AND execution_token = %s::uuid
                    """,
                    (current, expires_at, pid, host, operation_id, token),
                )
                return AcquisitionResult(
                    acquired=True,
                    execution_token=token,
                    evaluated_at=_iso(current),
                    held_resources={"read": sorted(req_read), "write": sorted(req_write)},
                )
            for resource_name in sorted(req_read):
                conn.execute(
                    """
                    INSERT INTO football.release_operation_resource_claims (
                        resource_name, operation_id, execution_token, claim_mode,
                        owner_pid, owner_host, acquired_at, heartbeat_at, lease_expires_at
                    ) VALUES (%s, %s, %s::uuid, 'READ', %s, %s, %s, %s, %s)
                    """,
                    (resource_name, operation_id, token, pid, host, current, current, expires_at),
                )
            for resource_name in sorted(req_write):
                conn.execute(
                    """
                    INSERT INTO football.release_operation_resource_claims (
                        resource_name, operation_id, execution_token, claim_mode,
                        owner_pid, owner_host, acquired_at, heartbeat_at, lease_expires_at
                    ) VALUES (%s, %s, %s::uuid, 'WRITE', %s, %s, %s, %s, %s)
                    """,
                    (resource_name, operation_id, token, pid, host, current, current, expires_at),
                )
        return AcquisitionResult(
            acquired=True,
            execution_token=token,
            evaluated_at=_iso(current),
            held_resources={"read": sorted(req_read), "write": sorted(req_write)},
        )

    def heartbeat(
        self,
        conn: Any,
        operation_id: str,
        execution_token: str,
        *,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        now: datetime | None = None,
    ) -> bool:
        current = now or _utcnow()
        expires_at = current + timedelta(seconds=lease_seconds)
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (SCHEDULER_ADVISORY_KEY,))
            updated = conn.execute(
                """
                UPDATE football.release_operation_resource_claims
                SET heartbeat_at = %s, lease_expires_at = %s
                WHERE operation_id = %s
                  AND execution_token = %s::uuid
                  AND lease_expires_at > %s
                """,
                (current, expires_at, operation_id, execution_token, current),
            ).rowcount
        return bool(updated and updated > 0)

    def release(self, conn: Any, operation_id: str, execution_token: str) -> int:
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (SCHEDULER_ADVISORY_KEY,))
            deleted = conn.execute(
                """
                DELETE FROM football.release_operation_resource_claims
                WHERE operation_id = %s AND execution_token = %s::uuid
                """,
                (operation_id, execution_token),
            ).rowcount
        return int(deleted or 0)

    def list_active_claims(self, conn: Any, *, now: datetime | None = None) -> list[dict[str, Any]]:
        current = now or _utcnow()
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (SCHEDULER_ADVISORY_KEY,))
            conn.execute(
                "DELETE FROM football.release_operation_resource_claims WHERE lease_expires_at <= %s",
                (current,),
            )
            rows = conn.execute(
                """
                SELECT resource_name, operation_id, execution_token::text, claim_mode,
                       owner_pid, owner_host, acquired_at, heartbeat_at, lease_expires_at
                FROM football.release_operation_resource_claims
                ORDER BY acquired_at, operation_id, resource_name
                """
            ).fetchall()
        return [
            {
                "resource_name": r[0],
                "operation_id": r[1],
                "execution_token": r[2],
                "claim_mode": r[3],
                "owner_pid": r[4],
                "owner_host": r[5],
                "acquired_at": _iso(r[6]),
                "heartbeat_at": _iso(r[7]),
                "lease_expires_at": _iso(r[8]),
            }
            for r in rows
        ]

    def adopt_legacy_claims(
        self,
        conn: Any,
        active_operations: list[dict[str, Any]],
        *,
        owner_pid: int | None = None,
        owner_host: str | None = None,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        now: datetime | None = None,
    ) -> int:
        """Ensure already-running legacy operations hold persistent claims."""
        adopted = 0
        for op in active_operations:
            op_id = str(op.get("id") or "")
            if not op_id:
                continue
            contract = operations.effective_operation_contract(op)
            res = self.acquire(
                conn,
                op_id,
                contract["resources"]["read"],
                contract["resources"]["write"],
                execution_token=op.get("execution_token"),
                owner_pid=owner_pid,
                owner_host=owner_host,
                lease_seconds=lease_seconds,
                now=now,
            )
            if res.acquired:
                adopted += 1
        return adopted


class FileResourceLockStore:
    """File-backed resource lock store using flock for NO_DATABASE or DB-less tests."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.path = state_dir / "operation-resource-claims.json"
        self.lock_path = state_dir / "operation-resource-claims.lock"

    @contextlib.contextmanager
    def _locked_claims(self, current: datetime) -> Any:
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.lock_path.open("a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                claims: list[dict[str, Any]] = []
                if self.path.exists():
                    try:
                        raw = json.loads(self.path.read_text(encoding="utf-8"))
                        if isinstance(raw, list):
                            claims = [
                                c
                                for c in raw
                                if isinstance(c, dict)
                                and _parse_iso(str(c["lease_expires_at"])) > current
                            ]
                    except (OSError, ValueError, KeyError, TypeError):
                        claims = []
                yield claims
                tmp = self.path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(claims, indent=2) + "\n", encoding="utf-8")
                os.chmod(tmp, 0o600)
                os.replace(tmp, self.path)
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def acquire(
        self,
        operation_id: str,
        read_resources: Collection[str],
        write_resources: Collection[str],
        *,
        execution_token: str | None = None,
        owner_pid: int | None = None,
        owner_host: str | None = None,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        now: datetime | None = None,
        waiting_queue: list[dict[str, Any]] | None = None,
    ) -> AcquisitionResult:
        current = now or _utcnow()
        token = execution_token or str(uuid.uuid4())
        pid = owner_pid or os.getpid()
        host = owner_host or socket.gethostname() or "localhost"
        req_read, req_write = _normalize_claims(read_resources, write_resources)
        expires_at = current + timedelta(seconds=lease_seconds)

        with self._locked_claims(current) as claims:
            rows = [
                (c["operation_id"], c["execution_token"], c["resource_name"], c["claim_mode"])
                for c in claims
            ]
            active = _group_claims_by_operation(rows)
            blockers, conflicts, self_held = _evaluate_conflicts(
                operation_id, token, req_read, req_write, active, waiting_queue=waiting_queue
            )
            if blockers:
                return AcquisitionResult(
                    acquired=False,
                    execution_token=None,
                    blocking_operations=blockers,
                    conflicting_resources=conflicts,
                    evaluated_at=_iso(current),
                )
            if self_held:
                for c in claims:
                    if c["operation_id"] == operation_id and c["execution_token"] == token:
                        c["heartbeat_at"] = _iso(current)
                        c["lease_expires_at"] = _iso(expires_at)
                        c["owner_pid"] = pid
                        c["owner_host"] = host
            else:
                for resource_name in sorted(req_read):
                    claims.append(
                        {
                            "resource_name": resource_name,
                            "operation_id": operation_id,
                            "execution_token": token,
                            "claim_mode": "READ",
                            "owner_pid": pid,
                            "owner_host": host,
                            "acquired_at": _iso(current),
                            "heartbeat_at": _iso(current),
                            "lease_expires_at": _iso(expires_at),
                        }
                    )
                for resource_name in sorted(req_write):
                    claims.append(
                        {
                            "resource_name": resource_name,
                            "operation_id": operation_id,
                            "execution_token": token,
                            "claim_mode": "WRITE",
                            "owner_pid": pid,
                            "owner_host": host,
                            "acquired_at": _iso(current),
                            "heartbeat_at": _iso(current),
                            "lease_expires_at": _iso(expires_at),
                        }
                    )
        return AcquisitionResult(
            acquired=True,
            execution_token=token,
            evaluated_at=_iso(current),
            held_resources={"read": sorted(req_read), "write": sorted(req_write)},
        )

    def heartbeat(
        self,
        operation_id: str,
        execution_token: str,
        *,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        now: datetime | None = None,
    ) -> bool:
        current = now or _utcnow()
        expires_at = current + timedelta(seconds=lease_seconds)
        found = False
        with self._locked_claims(current) as claims:
            for c in claims:
                if c["operation_id"] == operation_id and c["execution_token"] == execution_token:
                    c["heartbeat_at"] = _iso(current)
                    c["lease_expires_at"] = _iso(expires_at)
                    found = True
        return found

    def release(
        self, operation_id: str, execution_token: str, *, now: datetime | None = None
    ) -> int:
        current = now or _utcnow()
        with self._locked_claims(current) as claims:
            before = len(claims)
            claims[:] = [
                c
                for c in claims
                if not (
                    c["operation_id"] == operation_id and c["execution_token"] == execution_token
                )
            ]
            return before - len(claims)

    def list_active_claims(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        current = now or _utcnow()
        with self._locked_claims(current) as claims:
            return list(claims)


class OperationScheduler:
    """Unified conflict-aware scheduler coordinating DB and file-backed resource locks."""

    def __init__(
        self,
        state_dir: Path,
        *,
        db_connect: Callable[[], Any] | None = None,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self.state_dir = state_dir
        self.db_connect = db_connect
        self.clock = clock
        self.pg_store = PostgresResourceLockStore()
        self.file_store = FileResourceLockStore(state_dir)

    def _pg_conn(self, operation: dict[str, Any]) -> Any:
        handler = operations.HANDLERS.get(str(operation.get("handler") or ""))
        if handler is not None and handler.execution == "NO_DATABASE":
            return None
        if self.db_connect is None:
            return None
        return self.db_connect()

    def evaluate_and_acquire(
        self,
        operation: dict[str, Any],
        *,
        execution_token: str | None = None,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        waiting_queue: list[dict[str, Any]] | None = None,
    ) -> AcquisitionResult:
        contract = operations.effective_operation_contract(operation)
        read_res = contract["resources"]["read"]
        write_res = contract["resources"]["write"]
        now = self.clock()
        if (conn_ctx := self._pg_conn(operation)) is not None:
            with conn_ctx as conn:
                return self.pg_store.acquire(
                    conn,
                    operation["id"],
                    read_res,
                    write_res,
                    execution_token=execution_token,
                    lease_seconds=lease_seconds,
                    now=now,
                    waiting_queue=waiting_queue,
                )
        return self.file_store.acquire(
            operation["id"],
            read_res,
            write_res,
            execution_token=execution_token,
            lease_seconds=lease_seconds,
            now=now,
            waiting_queue=waiting_queue,
        )

    def verify_lease(
        self,
        operation: dict[str, Any],
        execution_token: str,
        *,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> bool:
        now = self.clock()
        if (conn_ctx := self._pg_conn(operation)) is not None:
            with conn_ctx as conn:
                return self.pg_store.heartbeat(
                    conn, operation["id"], execution_token, lease_seconds=lease_seconds, now=now
                )
        return self.file_store.heartbeat(
            operation["id"], execution_token, lease_seconds=lease_seconds, now=now
        )

    def release_and_wake(self, operation: dict[str, Any], execution_token: str) -> int:
        released = 0
        if (conn_ctx := self._pg_conn(operation)) is not None:
            with conn_ctx as conn:
                released = self.pg_store.release(conn, operation["id"], execution_token)
        else:
            released = self.file_store.release(
                operation["id"], execution_token, now=self.clock()
            )
        if released > 0:
            self.wake_worker()
        return released

    def adopt_legacy_running(
        self,
        active_operations: list[dict[str, Any]],
        *,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> int:
        if not active_operations:
            return 0
        adopted = 0
        now = self.clock()
        for op in active_operations:
            contract = operations.effective_operation_contract(op)
            if (conn_ctx := self._pg_conn(op)) is not None:
                with conn_ctx as conn:
                    adopted += self.pg_store.adopt_legacy_claims(
                        conn, [op], lease_seconds=lease_seconds, now=now
                    )
            else:
                res = self.file_store.acquire(
                    op["id"],
                    contract["resources"]["read"],
                    contract["resources"]["write"],
                    execution_token=op.get("execution_token"),
                    lease_seconds=lease_seconds,
                    now=now,
                )
                if res.acquired:
                    adopted += 1
        return adopted

    def wake_worker(self) -> None:
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        wake_path = self.state_dir / "operation-wake"
        with contextlib.suppress(OSError):
            wake_path.touch()
