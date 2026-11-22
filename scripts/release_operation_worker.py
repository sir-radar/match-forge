"""Run one registered operation batch independently of the release lock."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import signal
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from football.product.external_prediction_matching import POLICY_VERSION
from football.product.external_prediction_recovery import (
    contextual_backfill_plan,
    process_contextual_backfill_batch,
)

from scripts import release_operations as operations
from scripts import release_performance_validation as performance
from scripts.backup_recovery import _SELF_AUTHORITATIVE_SQL, require_compose_database
from scripts.release_agent import (
    Agent,
    Block,
    Config,
    ResticBackups,
    Retry,
    build_agent,
    iso,
    load_environment,
    owner_only,
    parse_time,
    remove_tree,
    resource_lock,
    terminate,
    write_private,
)
from scripts.release_risk import migration_blobs

TRANSIENT_SQLSTATES = {"40001", "40P01", "55P03", "57014", "57P01", "57P03"}
V4_POLICY = "EXTERNAL_PREDICTION_CONTEXTUAL_MATCHING_V4"


class Prerequisite(Block):
    """A recoverable gate outside the operation's control."""


def operating_identity(connection: psycopg.Connection[Any]) -> dict[str, Any]:
    if connection.execute("SELECT current_database(),pg_is_in_recovery()").fetchone() != (
        "football",
        False,
    ):
        raise Block("The operation connection is outside the operating primary database.")
    identity = require_compose_database(connection, "football")
    if connection.execute(_SELF_AUTHORITATIVE_SQL, (identity["system_identifier"],)).fetchone() != (
        True,
    ):
        raise Block("The database identity is absent from operating storage protection.")
    return identity


def check_v4_protections(connection: psycopg.Connection[Any]) -> None:
    protected = connection.execute("""
        SELECT count(*)
        FROM pg_trigger
        WHERE tgname='external_immutable' AND tgenabled IN ('O','A')
          AND tgrelid IN ('football.external_prediction_bindings'::regclass,
                         'football.external_prediction_context_matches'::regclass,
                         'football.external_prediction_result_revisions'::regclass)
    """).fetchone()
    if protected != (3,):
        raise Block("V4 binding, review or result immutability protection is unavailable.")


def retryable(error: psycopg.Error) -> bool:
    code = error.sqlstate or ""
    return (
        code in TRANSIENT_SQLSTATES
        or code.startswith("08")
        or (not code and isinstance(error, psycopg.OperationalError))
    )


def declaration_digest(operation: dict[str, Any], activation: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps({"operation": operation, "activation": activation}, sort_keys=True).encode()
    ).hexdigest()


class Worker:
    def __init__(self, agent: Agent, environment: dict[str, str]) -> None:
        self.agent = agent
        self.environment = environment
        self.directory = agent.config.state_dir
        self.now = agent.clock

    def save(self, key: str, progress: dict[str, Any]) -> None:
        directory = self.directory / "operation-status"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(directory / f"{key}.json", progress | {"updated_at": iso(self.now())})

    def cycle(self) -> None:
        with resource_lock(self.directory, "operating-operation") as acquired:
            if acquired:
                self.run_next(self.agent.load())

    def run_next(self, state: dict[str, Any]) -> None:
        running = state.get("running")
        if not running or not running.get("verified"):
            return
        if (
            self.agent.release_dir(running["sha"])
            != (self.agent.config.releases_root / "current").resolve()
        ):
            return
        self.agent.state = state
        definitions = state.get("operations", {})
        previous = state.get("operation_progress", {})
        if self.defer_to_cutover(state):
            # Say why activated work has not started instead of a silent PENDING.
            # Started operations keep their own checkpoint status.
            for key in definitions:
                if (
                    key in state.get("operation_activation", {})
                    and not (self.directory / "operation-status" / f"{key}.json").exists()
                ):
                    self.save(
                        key,
                        {
                            "status": "WAITING_FOR_CUTOVER",
                            "reason": "A release that conflicts with post-deployment"
                            " operations is cutting over; the worker resumes after it.",
                        },
                    )
            return
        candidates = sorted(
            definitions, key=lambda key: previous.get(key, {}).get("updated_at", "")
        )
        for key in candidates:
            activation = state.get("operation_activation", {}).get(key)
            if activation is None or previous.get(key, {}).get("status") == "COMPLETED":
                continue
            progress = operations.read_status(self.directory, key)
            if self.run_operation(definitions[key], activation, progress, running):
                return

    @staticmethod
    def defer_to_cutover(state: dict[str, Any]) -> bool:
        return any(
            record.get("operation_conflict")
            and record["state"] not in {"SUCCEEDED", "FAILED", "ROLLED_BACK", "SUPERSEDED"}
            and record["step"] in {"MIGRATE", "DEPLOY", "VERIFY"}
            for record in state["releases"]
        )

    def run_operation(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        key = operation["id"]
        if progress.get("invalid_checkpoint"):
            return False
        try:
            if self.reconcile_disposition(operation, activation, progress):
                return True
            self.accept_retry(key, progress)
            if progress["status"] in operations.TERMINAL:
                return False
            if (
                progress.get("next_attempt_at")
                and parse_time(progress["next_attempt_at"]) > self.now()
            ):
                return False
            if any(
                operations.read_status(self.directory, dep)["status"] != "COMPLETED"
                for dep in operation["depends_on"]
            ):
                raise Prerequisite("Waiting for successful verification of operation dependencies.")
            if not self.compatible(operation, activation, running):
                raise Block("The serving release changed this handler's code or schema dependency.")
            progress.pop("next_attempt_at", None)
            return self.execute(operation, activation, progress, running)
        except (
            Block,
            Retry,
            psycopg.Error,
            OSError,
            ValueError,
            subprocess.SubprocessError,
        ) as error:
            self.record_failure(key, progress, error)
            return progress["status"] in {"RETRY_SCHEDULED", "FAILED"}

    def reconcile_disposition(
        self, operation: dict[str, Any], activation: dict[str, Any], progress: dict[str, Any]
    ) -> bool:
        if progress["status"] in {"COMPLETED", "CANCELLED", "SUPERSEDED"}:
            return False
        directory = self.agent.config.runtime_env.parent / "operation-dispositions"
        path = directory / f"{operation['id']}.json"
        try:
            record = json.loads(
                owner_only(path).read_text(), object_pairs_hook=operations.unique_object
            )
        except FileNotFoundError:
            return False
        if record.get("declaration_sha256") != declaration_digest(operation, activation):
            raise Block("The operation disposition does not match this declaration.")
        reference = record.get("reference")
        status = record.get("status")
        if not isinstance(reference, str) or not reference.strip() or len(reference) > 250:
            raise Block("The operation disposition needs a decision reference.")
        if status not in ("CANCELLED", "SUPERSEDED"):
            raise Block("Unsupported owner disposition.")
        if status == "SUPERSEDED":
            newer = record.get("superseded_by")
            if (
                not isinstance(newer, str)
                or newer == operation["id"]
                or newer not in self.agent.state["operations"]
            ):
                raise Block("The operation disposition needs a registered successor.")
            progress["superseded_by"] = newer
        progress.update(status=status, reason=reference, disposed_at=iso(self.now()))
        progress.pop("retry_token", None)
        self.save(operation["id"], progress)
        return True

    def accept_retry(self, key: str, progress: dict[str, Any]) -> None:
        if (
            progress["status"] == "FAILED"
            and progress.get("reason") == "TimeoutExpired"
            and "retry_token" not in progress
            and "retry_attempts" not in progress
        ):
            # Earlier workers recorded a timeout as a final failure without a
            # retry token (#465), which left the operation stuck. Retry it.
            self.schedule_retry(progress, "TimeoutExpired")
            self.save(key, progress)
            return
        token = progress.get("retry_token")
        if progress["status"] != "FAILED" or not isinstance(token, str):
            return
        path = self.directory / "requests" / f"operation-retry-{token}.json"
        try:
            form = json.loads(owner_only(path).read_text())
        except FileNotFoundError:
            return
        if form.get("request_id") == token and form.get("operation_id") == key:
            progress.pop("retry_token")
            progress.update(
                status="PENDING",
                reason=None,
                retry_attempts=0,
                next_attempt_at=None,
                last_retry=token,
            )
            self.save(key, progress)
        path.unlink(missing_ok=True)

    def compatible(
        self, operation: dict[str, Any], activation: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        handler = operations.HANDLERS[operation["handler"]]
        base, live = activation["serving_sha"], running["sha"]
        if base == live or not handler.conflict_paths:
            return True
        return not self.agent.git.run(
            "diff",
            "--name-only",
            base,
            live,
            "--",
            "infrastructure/migrations",
            *handler.conflict_paths,
        )

    def record_failure(self, key: str, progress: dict[str, Any], error: Exception) -> None:
        reason = str(error) if isinstance(error, (Block, Retry)) else type(error).__name__
        if isinstance(error, psycopg.Error) and error.sqlstate:
            reason += f" ({error.sqlstate})"
        if isinstance(error, Prerequisite):
            progress.update(status="WAITING_FOR_PREREQUISITES", reason=reason)
        elif isinstance(error, Block):
            progress.update(status="BLOCKED", reason=reason)
        elif isinstance(error, (Retry, subprocess.TimeoutExpired)) or (
            isinstance(error, psycopg.Error) and retryable(error)
        ):
            # A timeout under host load is transient: retry with bounded backoff.
            self.schedule_retry(progress, reason)
        else:
            progress.update(status="FAILED", reason=reason)
        self.save(key, progress)

    def schedule_retry(self, progress: dict[str, Any], reason: str) -> None:
        attempts = progress.get("retry_attempts", 0) + 1
        progress.update(retry_attempts=attempts, reason=reason)
        if attempts >= self.agent.config.max_attempts:
            progress.update(
                status="FAILED", next_attempt_at=None, retry_token=secrets.token_hex(16)
            )
        else:
            delay = self.agent.config.retry_seconds * 2 ** (attempts - 1)
            progress.update(
                status="RETRY_SCHEDULED", next_attempt_at=iso(self.now() + timedelta(seconds=delay))
            )

    def connect(self, *, read_only: bool = True) -> psycopg.Connection[Any]:
        return psycopg.connect(
            self.environment["DATABASE_URL"],
            connect_timeout=5,
            options=(
                "-c statement_timeout=15000 -c lock_timeout=1000 "
                f"-c default_transaction_read_only={'on' if read_only else 'off'}"
            ),
            application_name="matchforge-release-operations",
        )

    def approval(
        self, operation: dict[str, Any], activation: dict[str, Any], identity: dict[str, Any]
    ) -> str | None:
        path = (
            self.agent.config.runtime_env.parent / "operation-approvals" / f"{operation['id']}.json"
        )
        try:
            receipt = json.loads(
                owner_only(path).read_text(), object_pairs_hook=operations.unique_object
            )
        except FileNotFoundError:
            return None
        expected = {
            "operation": (
                "VERIFY_MANUAL_POST_DEPLOYMENT_OPERATION"
                if operation["classification"] == "MANUAL"
                else "EXECUTE_POST_DEPLOYMENT_OPERATION"
            ),
            "declaration_sha256": declaration_digest(operation, activation),
            "database": identity,
        }
        if any(receipt.get(key) != value for key, value in expected.items()):
            raise Block("Owner authorization does not cover the operation and database identity.")
        expiry = receipt.get("expires_at")
        if not isinstance(expiry, str):
            raise Block("Owner authorization needs an explicit expiry.")
        expires = parse_time(expiry)
        if expires.utcoffset() is None or expires <= self.now():
            raise Block("Owner authorization is expired or has no timezone.")
        reference = receipt.get("reference")
        if not isinstance(reference, str) or not reference.strip() or len(reference) > 250:
            raise Block("Owner authorization needs a decision reference.")
        return reference

    def require_approval(
        self, operation: dict[str, Any], activation: dict[str, Any], identity: dict[str, Any]
    ) -> None:
        if not self.approval(operation, activation, identity):
            raise Block("Owner authorization was revoked before a prediction transaction.")

    def check_migrations(self, running: dict[str, Any], operation: dict[str, Any]) -> None:
        applied = set(self.agent.database.applied())
        if not {int(version) for version in operation["migrations"]} <= applied:
            raise Prerequisite("A required Goose migration is missing from the operating database.")
        expected = set(migration_blobs(self.agent.git.mirror, running["sha"]))
        self.agent.check_ledger(running["sha"])
        if expected - applied:
            raise Block("The serving commit and applied schema disagree.")

    def await_manual_verification(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        identity: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        key = operation["id"]
        if reference := self.approval(operation, activation, identity):
            progress["approval_reference"] = reference
            return self.complete(
                key,
                progress,
                running,
                "Manual verification confirmed against the operating ledger.",
            )
        # The ledger check is all this handler can prove. The declared manual
        # work (the operation's purpose) is not done by it, so it stays open.
        progress.update(
            status="BLOCKED",
            migrations_verified_at=iso(self.now()),
            reason="Migrations verified. The declared manual work is not done by this"
            " handler and stays open until it is carried out and confirmed.",
        )
        self.save(key, progress)
        return False

    def execute(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
    ) -> bool:
        key = operation["id"]
        if operation["handler"] == performance.HANDLER:
            return self.validate_performance(operation, progress, running)
        self.check_migrations(running, operation)
        if self.agent.probe_all(running["sha"], running["release_id"]) is None:
            raise Prerequisite("Waiting for verified API and frontend readiness.")
        reference = declaration_digest(operation, activation)
        progress["declaration_sha256"] = reference
        progress["cutoff"] = activation["cutoff"]
        with self.connect() as db:
            identity = operating_identity(db)
            if operation["handler"] == "verify-migration-ledger@1":
                if operation["classification"] == "MANUAL":
                    return self.await_manual_verification(
                        operation, activation, identity, progress, running
                    )
                return self.complete(
                    key, progress, running, "Operating identity and migrations verified."
                )
            if POLICY_VERSION != V4_POLICY:
                raise Block("This build does not run the registered V4 policy.")
            check_v4_protections(db)
            cutoff = parse_time(activation["cutoff"])
            limit = operations.HANDLERS[operation["handler"]].batch_limit
            selected, remaining = contextual_backfill_plan(db, cutoff, limit=limit)
        progress["remaining"] = remaining
        if not remaining:
            if batch := progress.get("batch"):
                self.record_batch(key, progress, batch, {}, 0, 0)
            self.record_existing_verification(key, cutoff, progress)
            result = "No eligible predictions remain. Operating database verified read-only."
            return self.complete(key, progress, running, result)
        if operation["classification"] == "MANUAL":
            progress.update(
                status="BLOCKED", reason="Waiting for operator execution and verification."
            )
        elif approval := self.approval(operation, activation, identity):
            progress["approval_reference"] = approval
            return self.run_v4(operation, activation, progress, running, identity, selected)
        else:
            progress.update(
                status="WAITING_FOR_APPROVAL", reason="Exact owner authorization required."
            )
        self.save(key, progress)
        return False

    def validate_performance(
        self, operation: dict[str, Any], progress: dict[str, Any], running: dict[str, Any]
    ) -> bool:
        """Benchmark the release path only on an idle host; never delay a release."""
        key = operation["id"]
        now = self.now()
        waiting_since = progress.setdefault("waiting_since", iso(now))
        if reason := performance.busy_reason(self.agent.load(), performance.host_snapshot()):
            if (now - parse_time(waiting_since)).total_seconds() > performance.MAX_WAIT_SECONDS:
                progress.pop("waiting_since")
                progress.update(
                    status="FAILED",
                    reason=f"No idle host window within 7 days. {reason}",
                    next_attempt_at=None,
                    retry_token=secrets.token_hex(16),
                )
            else:
                self.wait_for_resources(progress, reason)
            self.save(key, progress)
            return False
        progress.update(
            status="RUNNING", started_at=iso(now), executing_sha=running["sha"], reason=None
        )
        self.save(key, progress)
        scratch = self.directory / "performance-validation" / "scratch"
        try:
            result = performance.validate(
                release_dir=self.agent.release_dir(running["sha"]),
                mirror=self.agent.git.mirror,
                commits=performance.benchmark_commits(self.agent.git.run, running["sha"]),
                scratch=scratch,
                should_stop=lambda: performance.release_activity(self.agent.load()),
            )
        except performance.Interrupted as stop:
            progress["interruptions"] = progress.get("interruptions", 0) + 1
            self.wait_for_resources(progress, f"Stopped for a release: {stop}")
            self.save(key, progress)
            return True
        except (TimeoutError, RuntimeError, ValueError, KeyError) as error:
            raise Retry(f"Performance validation: {error}") from error
        finally:
            if scratch.exists():
                remove_tree(scratch)
        evidence = self.directory / "performance-validation" / f"{running['release_id']}.json"
        write_private(
            evidence, result | {"serving_sha": running["sha"], "measured_at": iso(self.now())}
        )
        progress["checkpoint"] = f"performance-validation/{evidence.name}"
        progress.pop("waiting_since", None)
        return self.complete(key, progress, running, performance.summary(result))

    def wait_for_resources(self, progress: dict[str, Any], reason: str) -> None:
        later = self.now() + timedelta(seconds=performance.RECHECK_SECONDS)
        progress.update(status="WAITING_FOR_RESOURCES", reason=reason, next_attempt_at=iso(later))

    def record_existing_verification(
        self, key: str, cutoff: datetime, progress: dict[str, Any]
    ) -> None:
        with self.connect() as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            check_v4_protections(db)
            _, remaining = contextual_backfill_plan(db, cutoff, limit=1)
            if remaining:
                raise Prerequisite("The frozen V4 cohort changed during completion verification.")
            rows = db.execute(
                """
                SELECT context.classification, count(*)
                FROM football.external_prediction_context_current context
                JOIN football.external_predictions ep USING (prediction_id)
                WHERE context.basis='POLICY' AND context.policy_version=%s AND ep.collected_at<=%s
                GROUP BY context.classification ORDER BY context.classification
            """,
                (V4_POLICY, cutoff),
            ).fetchall()
        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        name = "read-only-verification.json"
        write_private(
            audit / name,
            {
                "policy": V4_POLICY,
                "observed_at": iso(self.now()),
                "cutoff": iso(cutoff),
                "eligible": 0,
                "current_decisions": dict(rows),
                "verified_immutability_guards": ["bindings", "context_reviews", "results"],
            },
        )
        if not progress.get("checkpoint"):
            progress["checkpoint"] = f"{key}/{name}"
        progress["verified_decisions"] = sum(count for _, count in rows)

    def complete(
        self, key: str, progress: dict[str, Any], running: dict[str, Any], result: str
    ) -> bool:
        progress.update(
            status="COMPLETED",
            completed_at=iso(self.now()),
            verified_sha=running["sha"],
            verification=result,
            reason=None,
            next_attempt_at=None,
        )
        self.save(key, progress)
        return True

    def backup(
        self, key: str, identity: dict[str, Any], progress: dict[str, Any]
    ) -> dict[str, Any]:
        backups = self.agent.backups
        assert isinstance(backups, ResticBackups)
        if self.environment.get("POSTGRES_DB", "football") != identity["name"]:
            raise Block("The backup target differs from the protected database.")
        with resource_lock(self.directory, "release-backups") as acquired:
            if not acquired:
                raise Prerequisite("Waiting for the release backup repository.")
            # Reuse a still-retained, prior verified operation point only for the same database.
            previous = progress.get("backup_evidence") or {}
            if previous:
                return self.retained_backup(backups, previous, identity)
            point = backups.create(
                {"release_id": f"op-{key}-{self.now():%Y%m%dT%H%M%S}"},
                "VERIFIED_RESTORE",
                "OPERATION",
            )
            if (
                not point.get("verified_at")
                or (point.get("restore_rehearsal") or {}).get("status") != "PASS"
            ):
                raise Block("The operation point lacks a verified checksum or isolated restore.")
            evidence = {
                "snapshot_id": point["snapshot_id"],
                "repository_id": point["repository_id"],
                "verified_at": point["verified_at"],
                "sha256": point["sha256"],
                "restore": "PASS",
                "database": identity,
            }
            progress["backup_evidence"] = evidence
            self.save(key, progress)
            return evidence

    @staticmethod
    def retained_backup(
        backups: ResticBackups, previous: dict[str, Any], identity: dict[str, Any]
    ) -> dict[str, Any]:
        point = next(
            (
                point
                for point in backups.catalog()["points"]
                if (point["snapshot_id"], point["repository_id"])
                == (previous["snapshot_id"], previous["repository_id"])
            ),
            None,
        )
        if (
            not point
            or point.get("forgotten_at")
            or previous["database"] != identity
            or point.get("sha256") != previous["sha256"]
            or (point.get("restore_rehearsal") or {}).get("status") != "PASS"
        ):
            raise Block("The approved operation recovery point is no longer verified and retained.")
        spec = next(
            (
                entry
                for entry in backups.config.backup_destinations
                if entry["name"] == point["destination"]
            ),
            None,
        )
        if spec is None:
            raise Block("The operation recovery repository is absent from configuration.")
        target = backups.resolve(spec)
        snapshots = json.loads(
            backups.run(target, "snapshots", "--json", previous["snapshot_id"], timeout=15)
        )
        if target.repository_id != previous["repository_id"] or not any(
            entry.get("id") == previous["snapshot_id"] for entry in snapshots
        ):
            raise Block("The verified operation snapshot is absent from its repository.")
        return previous

    def run_v4(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
        identity: dict[str, Any],
        selected: list[UUID],
    ) -> bool:
        key = operation["id"]
        progress.setdefault("started_at", iso(self.now()))
        progress.update(status="RUNNING", reason=None, executing_sha=running["sha"])
        self.save(key, progress)
        self.backup(key, identity, progress)
        serving = self.agent.load().get("running") or {}
        if not serving or self.agent.probe_all(serving["sha"], serving["release_id"]) is None:
            raise Prerequisite("Waiting for verified services after backup.")
        self.require_approval(operation, activation, identity)
        batch = progress.setdefault(
            "batch",
            {
                "number": progress.get("batches", 0) + 1,
                "prediction_ids": [str(prediction) for prediction in selected],
                "started_at": iso(self.now()),
            },
        )
        self.save(key, progress)
        return self.finish_batch(operation, activation, progress, running, identity, batch)

    def finish_batch(
        self,
        operation: dict[str, Any],
        activation: dict[str, Any],
        progress: dict[str, Any],
        running: dict[str, Any],
        identity: dict[str, Any],
        batch: dict[str, Any],
    ) -> bool:
        key = operation["id"]
        ids = [UUID(value) for value in batch["prediction_ids"]]
        started = time.monotonic()
        with self.connect(read_only=False) as db:
            with db.transaction():
                if operating_identity(db) != identity:
                    raise Block("The operating database changed before the batch.")
                check_v4_protections(db)
            counts, _ = process_contextual_backfill_batch(
                db,
                self.now(),
                ids,
                before_each=lambda: self.require_approval(operation, activation, identity),
            )
        with self.connect() as db:
            _, remaining = contextual_backfill_plan(db, parse_time(activation["cutoff"]), limit=1)
        self.record_batch(key, progress, batch, counts, remaining, time.monotonic() - started)
        if counts["DEFERRED"]:
            self.schedule_retry(progress, "One or more prediction locks were busy.")
        elif remaining:
            progress.update(status="PENDING", retry_attempts=0)
        else:
            return self.complete(
                key,
                progress,
                running,
                "V4 cohort exhausted. Verified binding, review and result immutability guards.",
            )
        self.save(key, progress)
        return True

    def record_batch(
        self,
        key: str,
        progress: dict[str, Any],
        batch: dict[str, Any],
        counts: dict[str, int],
        remaining: int,
        seconds: float,
    ) -> None:
        with self.connect() as db:
            rows = db.execute(
                """SELECT prediction_id::text, context_match_id::text, classification
                   FROM football.external_prediction_context_matches
                   WHERE prediction_id=ANY(%s::uuid[]) AND basis='POLICY'
                     AND policy_version=%s AND decided_at >= %s
                   ORDER BY prediction_id, context_match_id""",
                (batch["prediction_ids"], V4_POLICY, parse_time(batch["started_at"])),
            ).fetchall()
        self.checkpoint(key, progress, batch, counts, rows, remaining, seconds)

    def checkpoint(
        self,
        key: str,
        progress: dict[str, Any],
        batch: dict[str, Any],
        counts: dict[str, int],
        rows: list[tuple[str, str, str]],
        remaining: int,
        seconds: float,
    ) -> None:
        audit = self.directory / "operation-evidence" / key
        audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        name = f"batch-{batch['number']:06d}.json"
        path = audit / name
        if not path.exists():
            write_private(
                path,
                batch
                | {
                    "decisions": rows,
                    "outcomes": dict(counts),
                    "remaining": remaining,
                    "seconds": round(seconds, 3),
                    "code_sha": progress["executing_sha"],
                },
            )
        else:
            evidence = json.loads(owner_only(path).read_text())
            rows = evidence["decisions"]
            counts = evidence["outcomes"]
        progress.pop("batch")
        progress.update(
            batches=batch["number"],
            remaining=remaining,
            changed=progress.get("changed", 0) + len({row[0] for row in rows}),
            processed=progress.get("processed", 0)
            + len(batch["prediction_ids"])
            - counts.get("DEFERRED", 0),
            checkpoint=f"{key}/{name}",
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    config = Config.load(parser.parse_args().config)
    signal.signal(signal.SIGTERM, terminate)
    environment = load_environment(config.runtime_env)
    os.environ.update(environment)
    Worker(build_agent(config), environment).cycle()


if __name__ == "__main__":
    main()
