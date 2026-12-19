"""Admin backup jobs end to end: the real worker process, database, Restic and S3 server."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from scripts.backup_destination import BackupConfig, BackupError, Restic, destination
from scripts.backup_job import STAGING, JobControl, JobInterrupted
from scripts.backup_pipeline import apply_retention
from scripts.capture_architecture_v2_baseline import ROOT
from tests.integration.object_store import BUCKET, ObjectStoreServer, object_store
from tests.integration.test_team_identity_correction import isolated_database

# Restic sends five 16 MiB packs at once, so more than that is left when the first ones land.
PAYLOAD_BYTES = 112 * 1024 * 1024
SLOW = 8 * 1024 * 1024
PREFIX = "restic"


@dataclass
class Lab:
    """One database with one registered file, backed up to one bucket."""

    url: str
    server: ObjectStoreServer
    environment: dict[str, str] = field(repr=False)
    jobs: list[UUID] = field(default_factory=list)

    def query(self, statement: str, *parameters: Any) -> list[tuple[Any, ...]]:
        with psycopg.connect(self.url, autocommit=True) as connection:
            cursor = connection.execute(statement, parameters)
            return cursor.fetchall() if cursor.description else []

    def job(self) -> UUID:
        identity = uuid4()
        self.query(
            "INSERT INTO football.backup_jobs(job_id, trigger, scope, requested_by) "
            "VALUES (%s, 'MANUAL', 'FULL_RECOVERY', 'test')",
            identity,
        )
        self.jobs.append(identity)
        return identity

    def start(self, job: UUID) -> subprocess.Popen[str]:
        """What the API does for each attempt: name the owning run, then start the worker."""
        run = str(uuid4())
        self.query(
            "UPDATE football.backup_jobs SET state = 'QUEUED', paused_at = NULL, "
            "finished_at = NULL, current_run_id = %s WHERE job_id = %s",
            run,
            job,
        )
        return subprocess.Popen(
            [sys.executable, "-m", "scripts.manual_backup", "run", "--admin"]
            + ["--scope", "FULL_RECOVERY"],
            cwd=ROOT,
            env={**self.environment, "MATCHFORGE_SYNC_RUN_ID": run},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def settle(self, worker: subprocess.Popen[str]) -> dict[str, Any]:
        output, errors = worker.communicate(timeout=240)
        assert self.server.secret not in output + errors
        assert self.environment["TEST_RECOVERY_PASSWORD"] not in output + errors
        assert output, errors[-4000:]
        result: dict[str, Any] = json.loads(output)
        result["private_log"] = errors
        return result

    def state(self, job: UUID) -> dict[str, Any]:
        [(row,)] = self.query(
            "SELECT to_jsonb(j) FROM football.backup_jobs j WHERE job_id = %s", job
        )
        return dict(row)

    def wait(self, job: UUID, ready: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if ready(state := self.state(job)):
                return state
            time.sleep(0.1)
        raise AssertionError(f"the job never got there: {self.state(job)}")

    def request(self, job: UUID, state: str) -> None:
        self.query(
            "UPDATE football.backup_jobs SET state = %s, paused_at = NULL WHERE job_id = %s",
            state,
            job,
        )

    def settle_as(self, job: UUID, state: str) -> None:
        """The API's half of a stop: the worker has exited, so the job changes state."""
        self.query(
            "UPDATE football.backup_jobs SET state = %s, current_run_id = NULL, "
            "paused_at = CASE WHEN %s = 'PAUSED' THEN now() END WHERE job_id = %s",
            state,
            state,
            job,
        )

    def complete(self, job: UUID, summary: dict[str, Any]) -> None:
        self.query(
            "UPDATE football.backup_jobs SET state = 'COMPLETED', overall_progress = 1, "
            "finished_at = now(), snapshot_id = %s, summary = %s WHERE job_id = %s",
            summary["snapshot_id"],
            json.dumps(summary),
            job,
        )

    def packs(self) -> dict[str, int]:
        return self.server.objects(f"{PREFIX}/data/")

    def upload_paused(self) -> tuple[UUID, dict[str, Any]]:
        """A job paused after the bucket holds at least one finished 16 MiB pack of it."""
        self.server.relay.bytes_per_second = SLOW
        job = self.job()
        worker = self.start(job)
        before = sum(self.packs().values())
        self.wait(
            job,
            lambda s: s["stage"] == "UPLOADING" and sum(self.packs().values()) > before + 15e6,
        )
        # A busy host must not finish the rest before the worker sees the request.
        self.server.relay.bytes_per_second = SLOW // 8
        self.request(job, "PAUSING")
        result = self.settle(worker)
        self.server.relay.bytes_per_second = 0
        assert (result["state"], worker.returncode) == ("PAUSED", 1), result
        assert result["stage"] == "UPLOADING"
        self.settle_as(job, "PAUSED")
        return job, self.state(job)


@pytest.fixture(scope="module")
def server() -> Iterator[ObjectStoreServer]:
    with object_store() as running:
        yield running


@pytest.fixture
def lab(
    server: ObjectStoreServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Lab]:
    with isolated_database() as url:
        source = tmp_path / "data"
        source.mkdir()
        payload = secrets.token_bytes(PAYLOAD_BYTES)
        (source / "original.bin").write_bytes(payload)
        with psycopg.connect(url) as connection:
            connection.execute(
                "INSERT INTO football.providers(code, name, source_type) "
                "VALUES ('backup_test', 'Backup test', 'file_download')"
            )
            connection.execute(
                "INSERT INTO football.source_snapshots(provider_id, source_identity, "
                "source_revision, acquired_at, manifest_path, manifest_sha256, status) "
                "SELECT id, 'test', 'v1', now(), 'original.bin', %s, 'validated' "
                "FROM football.providers WHERE code = 'backup_test'",
                (hashlib.sha256(payload).hexdigest(),),
            )
        password, keys = tmp_path / "password", tmp_path / "keys"
        recovery_password = secrets.token_hex(16)
        password.write_text(recovery_password)
        keys.write_text(f"AWS_ACCESS_KEY_ID={server.key}\nAWS_SECRET_ACCESS_KEY={server.secret}\n")
        for path in (password, keys):
            path.chmod(0o600)
        settings = {
            "DATABASE_URL": url,
            "FOOTBALL_DATA_ROOT": str(source),
            "MATCHFORGE_BACKUP_ENABLED": "true",
            "MATCHFORGE_BACKUP_DESTINATION": "S3",
            "MATCHFORGE_BACKUP_SCOPE": "FULL_RECOVERY",
            "MATCHFORGE_BACKUP_RECOVERABLE_INVENTORY": "",
            "MATCHFORGE_BACKUP_RECOVERY_KEY_RETAINED": "true",
            "MATCHFORGE_BACKUP_PASSWORD_FILE": str(password),
            "MATCHFORGE_BACKUP_KEYCHAIN_SERVICE": "",
            "MATCHFORGE_BACKUP_S3_ENDPOINT": server.endpoint,
            "MATCHFORGE_BACKUP_S3_BUCKET": BUCKET,
            "MATCHFORGE_BACKUP_S3_PREFIX": PREFIX,
            "MATCHFORGE_BACKUP_S3_REGION": "us-east-1",
            "MATCHFORGE_BACKUP_S3_CREDENTIALS_FILE": str(keys),
        }
        for name, value in settings.items():
            monkeypatch.setenv(name, value)
        monkeypatch.delenv("MATCHFORGE_SYNC_RUN_ID", raising=False)
        for path in server.objects(""):
            server.request("DELETE", f"{BUCKET}/{path}")
        enrolled = subprocess.run(
            [sys.executable, "-m", "scripts.backup_destination", "--s3", "--recovery-key-retained"]
            + ["--password-file", str(password)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        monkeypatch.setenv(
            "MATCHFORGE_BACKUP_S3_REPOSITORY_ID", json.loads(enrolled.stdout)["repository_id"]
        )
        lab = Lab(url, server, {**os.environ, "TEST_RECOVERY_PASSWORD": recovery_password})
        try:
            yield lab
        finally:
            server.relay.bytes_per_second, server.relay.dropping = 0, False
            for job in lab.jobs:
                subprocess.run(["rm", "-rf", str(STAGING / str(job))], check=True)
                (STAGING / f"{job}.lock").unlink(missing_ok=True)


def repository() -> Restic:
    return destination(BackupConfig.selected())[0]


def test_backup_reports_measured_progress_and_verifies_before_it_finishes(lab: Lab) -> None:
    lab.server.relay.bytes_per_second = 2 * SLOW
    job = lab.job()
    worker = lab.start(job)
    seen: list[dict[str, Any]] = []
    while worker.poll() is None:
        seen.append(lab.state(job))
        time.sleep(0.2)
    result = lab.settle(worker)
    assert (result["status"], worker.returncode) == ("VERIFIED", 0), result

    sequence = [state["sequence"] for state in seen]
    overall = [state["overall_progress"] for state in seen]
    assert sequence == sorted(sequence) and overall == sorted(overall)
    assert max(overall) < 1 and lab.state(job)["state"] == "RUNNING", "only the API completes a job"
    uploads = [state for state in seen if state["stage"] == "UPLOADING"]
    assert len({state["bytes_uploaded"] for state in uploads}) > 2
    # Random data cannot be compressed, so what was sent covers what Restic stored.
    assert lab.state(job)["bytes_uploaded"] >= result["data_added_packed_bytes"] >= PAYLOAD_BYTES
    assert any(state["bytes_per_second"] for state in seen)

    stages = lab.query(
        "SELECT stage FROM football.backup_events WHERE job_id = %s AND kind = 'STAGE_STARTED' "
        "ORDER BY event_id",
        job,
    )
    assert [stage for (stage,) in stages] == [
        *("CAPTURING", "UPLOADING", "VERIFYING", "RESTORING", "FINALISING")
    ]
    assert result["full_operating_restore_drill"]["global_role_restore"]["status"] == "PASS"
    assert result["destination"]["bucket"] == BUCKET
    assert result["volume_uuid"] is None
    assert result["repository_file_bytes"] == pytest.approx(sum(lab.packs().values()), rel=0.02)
    [snapshot] = json.loads(repository().run("snapshots", "--json"))
    assert snapshot["id"] == result["snapshot_id"]
    assert {"matchforge-verified"} <= set(snapshot["tags"])
    left = [path.name for path in (STAGING / str(job)).iterdir()]
    assert left == ["recovery.json"], "no copy of the database stays on this Mac"
    events = lab.query("SELECT detail FROM football.backup_events WHERE job_id = %s", job)
    public = json.dumps([lab.state(job), events])
    for secret in (lab.server.key, lab.server.secret, lab.environment["TEST_RECOVERY_PASSWORD"]):
        assert secret not in public + result["private_log"]


def test_paused_upload_resumes_from_its_snapshot_and_uploaded_data(lab: Lab) -> None:
    job, paused = lab.upload_paused()
    captured = paused["checkpoint"]["captured"]
    uploaded_packs = lab.packs()
    assert sum(uploaded_packs.values()) > 15e6
    assert repository().run("list", "locks").strip() == ""
    assert lab.query(
        "SELECT count(*) FROM pg_stat_activity WHERE application_name ~ 'backup-dump'"
    ) == [(0,)]

    worker = lab.start(job)
    while worker.poll() is None:
        assert lab.state(job)["overall_progress"] >= paused["overall_progress"]
        time.sleep(0.2)
    result = lab.settle(worker)
    assert result["status"] == "VERIFIED", result
    assert result["captured_at"] == captured["captured_at"], "the resumed backup kept its snapshot"
    # Holds whether the pause came during the upload or just after its last pack.
    assert sum(lab.packs().values()) < repository().stored_bytes() + 5e6, "nothing is stored twice"
    assert uploaded_packs.items() <= lab.packs().items()
    [(reused,)] = lab.query(
        "SELECT detail->'reused' FROM football.backup_events "
        "WHERE job_id = %s AND kind = 'CHECKPOINT_REUSED'",
        job,
    )
    assert reused == ["captured"]


def test_killed_worker_recovers_and_a_lost_one_stops_itself(lab: Lab) -> None:
    lab.server.relay.bytes_per_second = SLOW
    job = lab.job()
    worker = lab.start(job)
    lab.wait(job, lambda s: s["stage"] == "UPLOADING" and (s["bytes_uploaded"] or 0) > 5e6)
    worker.kill()
    worker.communicate()

    orphan = lab.start(job)
    lab.wait(job, lambda s: s["stage"] == "UPLOADING" and s["state"] == "RUNNING")
    lab.server.relay.bytes_per_second = 0
    successor = lab.start(job)  # A new owner: the orphan must stop before this one works.
    stopped = lab.settle(orphan)
    assert (stopped["state"], orphan.returncode) == ("INTERRUPTED", 1)
    result = lab.settle(successor)
    assert result["status"] == "VERIFIED", result
    [snapshot] = json.loads(repository().run("snapshots", "--json"))
    assert snapshot["id"] == result["snapshot_id"], "attempts never create a second backup"


def test_cancel_removes_staged_files_and_unfinished_uploads_only(lab: Lab) -> None:
    kept = lab.job()
    summary = lab.settle(lab.start(kept))
    lab.complete(kept, summary)
    before = lab.packs()

    (Path(os.environ["FOOTBALL_DATA_ROOT"]) / "original.bin").write_bytes(
        payload := secrets.token_bytes(PAYLOAD_BYTES)
    )
    lab.query(
        "UPDATE football.source_snapshots SET manifest_sha256 = %s",
        hashlib.sha256(payload).hexdigest(),
    )
    job, _ = lab.upload_paused()
    assert (STAGING / str(job) / "payload").is_dir()
    assert len(lab.packs()) > len(before)
    lab.request(job, "CANCELLING")
    cleaned = subprocess.run(
        [sys.executable, "-m", "scripts.manual_backup", "cleanup", "--admin", "--job", str(job)],
        cwd=ROOT,
        env=lab.environment,
        capture_output=True,
        text=True,
    )
    assert cleaned.returncode == 0, cleaned.stdout + cleaned.stderr
    assert not (STAGING / str(job)).exists()
    assert lab.packs() == before
    [snapshot] = json.loads(repository().run("snapshots", "--json"))
    assert snapshot["id"] == summary["snapshot_id"]


def test_upload_survives_a_network_interruption(lab: Lab) -> None:
    lab.server.relay.bytes_per_second = SLOW
    job = lab.job()
    worker = lab.start(job)
    lab.wait(job, lambda s: s["stage"] == "UPLOADING" and (s["bytes_uploaded"] or 0) > 5e6)
    lab.server.relay.dropping = True
    time.sleep(3)
    lab.server.relay.dropping, lab.server.relay.bytes_per_second = False, 0
    assert lab.settle(worker)["status"] == "VERIFIED"


def test_damaged_upload_fails_verification_and_is_never_reused(lab: Lab) -> None:
    job, _ = lab.upload_paused()
    worker = lab.start(job)
    lab.wait(job, lambda s: "uploaded" in s["checkpoint"])
    lab.request(job, "PAUSING")
    assert lab.settle(worker)["state"] == "PAUSED"
    largest = max(lab.packs(), key=lambda name: lab.packs()[name])
    damaged = Path(os.environ["FOOTBALL_DATA_ROOT"]).parent / "damaged"
    content = bytearray(lab.server.request("GET", f"{BUCKET}/{largest}"))
    content[len(content) // 2] ^= 0xFF
    damaged.write_bytes(content)
    lab.server.request("PUT", f"{BUCKET}/{largest}", damaged)

    worker = lab.start(job)
    result = lab.settle(worker)
    assert (result["state"], worker.returncode) == ("VERIFICATION_FAILED", 1)
    assert result["retryable"] is False
    assert lab.state(job)["checkpoint"] == {}
    assert json.loads(repository().run("snapshots", "--json", "--tag", "matchforge-verified")) == []


def test_credentials_and_endpoint_failures_name_their_cause(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    wrong = tmp_path / "wrong-keys"
    wrong.write_text(f"AWS_ACCESS_KEY_ID={lab.server.key}\nAWS_SECRET_ACCESS_KEY=wrong\n")
    wrong.chmod(0o600)
    # Restic retries for minutes; the messages it prints while it does name the cause.
    monkeypatch.setattr("scripts.backup_destination.ObjectStoreRestic.identity_timeout", 5)
    with monkeypatch.context() as patch:
        patch.setenv("MATCHFORGE_BACKUP_S3_CREDENTIALS_FILE", str(wrong))
        with pytest.raises(BackupError) as refused:
            repository()
    assert refused.value.code == "STORAGE_ACCESS_DENIED"
    with monkeypatch.context() as patch:
        patch.setenv("MATCHFORGE_BACKUP_S3_ENDPOINT", "http://127.0.0.1:9")
        with pytest.raises(BackupError) as unreachable:
            repository()
    assert unreachable.value.code == "STORAGE_UNREACHABLE"


def test_retention_deletes_only_expired_recorded_backups(lab: Lab, tmp_path: Path) -> None:
    restic = repository()
    config = BackupConfig.selected()

    def point(day: int, *, protected: bool = False) -> str:
        source = tmp_path / f"point-{day}"
        source.write_bytes(secrets.token_bytes(1000))
        snapshot = restic.stream("backup", "--json", str(source), on_status=lambda _: None)
        job = lab.job()
        lab.complete(
            job,
            {
                "snapshot_id": snapshot["snapshot_id"],
                "captured_at": f"2026-12-{day:02d}T10:00:00+00:00",
            },
        )
        lab.query(
            "UPDATE football.backup_jobs SET repository_id = %s, protected = %s WHERE job_id = %s",
            config.repository_id,
            protected,
            job,
        )
        return str(snapshot["snapshot_id"])

    protected, expired = point(1, protected=True), point(2)
    newest = [point(3), point(4)]
    (tmp_path / "unrecorded").write_bytes(b"another process")
    other = restic.stream(
        "backup", "--json", str(tmp_path / "unrecorded"), on_status=lambda _: None
    )["snapshot_id"]
    run, current = str(uuid4()), lab.job()
    lab.query("UPDATE football.backup_jobs SET current_run_id = %s WHERE job_id = %s", run, current)

    def present() -> set[str]:
        return {item["id"] for item in json.loads(restic.run("snapshots", "--json"))}

    everything = {protected, expired, other, *newest}
    with JobControl(lab.url, run) as job:
        apply_retention(config, job)
        assert present() == everything, "without a saved policy nothing expires"
        policy = {"enabled": True, "keep_last": 2}
        policy.update(keep_daily=0, keep_weekly=0, keep_monthly=0)
        lab.query("INSERT INTO football.backup_settings(retention) VALUES (%s)", json.dumps(policy))
        apply_retention(config, job)
        assert present() == everything - {expired}
        apply_retention(config, job)
        assert present() == everything - {expired}
    assert lab.query(
        "SELECT detail->>'snapshot_id' FROM football.backup_events WHERE kind = 'RETENTION_EXPIRED'"
    ) == [(expired,)]


def test_job_control_turns_requests_into_one_interrupt(lab: Lab) -> None:
    job, run = lab.job(), str(uuid4())
    lab.query("UPDATE football.backup_jobs SET current_run_id = %s WHERE job_id = %s", run, job)
    with pytest.raises(JobInterrupted) as stop, JobControl(lab.url, run):
        lab.request(job, "PAUSING")
        try:
            time.sleep(10)
        finally:
            os.kill(os.getpid(), signal.SIGTERM)  # Cleanup is not interrupted again.
    assert stop.value.reason == "PAUSING"
    with pytest.raises(psycopg.errors.UniqueViolation):
        lab.job()
    with pytest.raises(BackupError):
        JobControl(lab.url, str(uuid4()))


def test_capture_excludes_post_snapshot_writes_and_does_not_block_on_long_tx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.backup_recovery import WorkMeter, capture_recovery

    with isolated_database() as url:
        monkeypatch.setenv("DATABASE_URL", url)
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO football.backup_events(kind, actor, detail) "
                "VALUES ('PRE_SNAPSHOT', 'test', '{}'::jsonb)"
            )

        # Hold a long-running uncommitted transaction open while capture_recovery runs.
        long_tx = psycopg.connect(url, autocommit=False)
        long_tx.execute(
            "INSERT INTO football.backup_events(kind, actor, detail) "
            "VALUES ('UNCOMMITTED_TX', 'test', '{}'::jsonb)"
        )

        # Commit a post-snapshot row as soon as capture_recovery enters its dump phase.
        class InjectPostSnapshotWrite(WorkMeter):
            def __init__(self) -> None:
                self.injected = False

            def sample(self, sampler: Callable[[], None]):  # type: ignore[override]
                if not self.injected:
                    self.injected = True
                    with psycopg.connect(url, autocommit=True) as writer:
                        writer.execute(
                            "INSERT INTO football.backup_events(kind, actor, detail) "
                            "VALUES ('POST_SNAPSHOT', 'test', '{}'::jsonb)"
                        )
                return super().sample(sampler)

        try:
            report = capture_recovery(
                tmp_path / "capture",
                tmp_path / "data",
                meter=InjectPostSnapshotWrite(),
            )
        finally:
            long_tx.rollback()
            long_tx.close()

        assert report["status"] == "CAPTURED"
        assert report["snapshot_lsn"]
        assert report["snapshot_xid"]
        assert report["relations"]["football.backup_events"]["rows"] == 1
