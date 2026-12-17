"""Disposable acceptance tests for the unattended release agent.

Real Git repositories stand in for GitHub's main branch; GitHub checks, the
database, service supervisor and backup destinations are in-memory fakes, so
no operating service, database or network is touched.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import secrets
import subprocess
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts.release_agent import (
    DEPLOYMENT_PAUSE,
    Agent,
    Block,
    CIResult,
    Config,
    Git,
    GitHubCLI,
    PostgresDatabase,
    Retry,
    ScriptBuilder,
    check_outcome,
    launchd_jobs,
    load_environment,
    wal_rate,
    write_private,
)
from scripts.release_environment import fingerprint
from scripts.release_schema_guard import problem


@pytest.mark.parametrize("scoped_url", ["", "postgresql://matchforge_read@database/football"])
def test_release_observations_use_read_only_credentials(
    monkeypatch: pytest.MonkeyPatch, scoped_url: str
) -> None:
    bootstrap_url = "postgresql://football@database/football"
    database = PostgresDatabase(
        {"DATABASE_URL": bootstrap_url, "MATCHFORGE_RELEASE_READ_DATABASE_URL": scoped_url},
        Path(".tools"),
    )
    expected = object()

    def connect(url: str, **settings: Any) -> object:
        assert url == (scoped_url or bootstrap_url)
        assert settings["application_name"] == "matchforge-release-agent"
        assert "default_transaction_read_only=on" in settings["options"]
        return expected

    monkeypatch.setattr("psycopg.connect", connect)
    assert database.connect() is expected


ADDITIVE = (
    '-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", '
    '"previous_build_compatible": true, "reason": "Adds a reporting table."}\n'
    "-- +goose Up\nCREATE TABLE football.example (id integer);\n"
    "-- +goose Down\nDROP TABLE football.example;\n"
)
INCOMPATIBLE = (
    '-- matchforge-release: {"effect": "DATA_MUTATION", '
    '"previous_build_compatible": false, "reason": "Rewrites a status column."}\n'
    "-- +goose Up\nUPDATE football.example SET id = id + 1;\n"
    "-- +goose Down\nSELECT 1;\n"
)
UNDECLARED = "-- +goose Up\nUPDATE football.example SET id = 0;\n-- +goose Down\nSELECT 1;\n"


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


class Origin:
    """The remote main branch; each ``merge`` is one first-parent commit."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir()
        git(root, "init", "--quiet", "--initial-branch=main")
        git(root, "config", "user.name", "Release Test")
        git(root, "config", "user.email", "release@example.invalid")
        self.baseline = self.commit({"README.md": "baseline\n"})

    def commit(self, files: dict[str, str]) -> str:
        for path, contents in files.items():
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(contents)
        git(self.root, "add", "-A")
        git(self.root, "commit", "--quiet", "--allow-empty", "-m", "change")
        return git(self.root, "rev-parse", "HEAD")

    def merge(self, files: dict[str, str]) -> str:
        """GitHub's merge commit of a PR branch, as the owner's manual merge creates."""
        git(self.root, "switch", "--quiet", "-C", "topic")
        self.commit(files)
        git(self.root, "switch", "--quiet", "main")
        git(self.root, "merge", "--quiet", "--no-ff", "-m", "Merge pull request", "topic")
        return git(self.root, "rev-parse", "HEAD")


class FakeGitHub:
    def __init__(self, origin: Origin) -> None:
        self.origin = origin
        self.status: dict[str, str] = {}  # Advisory CI; never consulted for release (#448).
        self.available = True
        self.attempts: dict[str, int] = {}
        self.pulls_unavailable: set[str] = set()
        self.unmerged: set[str] = set()  # GitHub does not yet report the merged PR.
        self.pull_overrides: dict[str, dict[str, Any]] = {}

    def checks(self, sha: str) -> CIResult:
        if not self.available:
            raise Retry("GitHub is unavailable; CI status will be checked again.")
        status = self.status.get(sha, "PENDING")
        return CIResult(
            status, f"Deterministic checks: {status.lower()}", 1, self.attempts.get(sha, 1)
        )

    def pull_request(self, sha: str) -> dict[str, Any] | None:
        if not self.available or sha in self.pulls_unavailable:
            raise Retry("GitHub is unavailable; CI status will be checked again.")
        if sha in self.unmerged:
            return None
        return {
            "number": 300,
            "merged_at": "2026-11-17T10:00:00Z",
            "url": f"https://github.com/example/repo/pull/{sha[:4]}",
            "head_ref": f"ft/{sha[:8]}",
            "head_sha": git(self.origin.root, "rev-parse", f"{sha}^2"),
        } | self.pull_overrides.get(sha, {})


class FakeBuilder:
    def __init__(self, releases: Path, mirror: Path) -> None:
        self.releases, self.mirror = releases, mirror
        self.failures: dict[str, int] = {}
        self.calls: list[str] = []
        self.build_envs: list[dict[str, str]] = []

    def prepare(self, sha: str, log: Path, build_env: dict[str, str]) -> Path:
        self.calls.append(sha)
        self.build_envs.append(dict(build_env))
        log.write_text("build log\n")
        if self.failures.get(sha, 0) > 0:
            self.failures[sha] -= 1
            raise Retry("Build failed with exit status 2; see the build log.")
        release = self.releases / sha
        release.mkdir()
        archive = subprocess.run(
            ["git", "--git-dir", str(self.mirror), "archive", sha], capture_output=True, check=True
        ).stdout
        subprocess.run(["tar", "-x", "-C", str(release)], input=archive, check=True)
        (release / ".build/bin").mkdir(parents=True)
        (release / ".build/bin/football-api").write_text(sha)
        digest = hashlib.sha256(sha.encode()).hexdigest()
        (release / ".build/sha256").write_text(f"{digest}  .build/bin/football-api\n")
        (release / ".build/preparation.tsv").write_text("checkout\t1\nnext_build\t42\n")
        (release / ".build/web-build-cache").write_text("WARM\n")
        return release


OPERATING_CLUSTER = "7679328148388241450"


class FakeDatabase:
    def __init__(self) -> None:
        self.versions: list[int] = []
        self.fail = False
        self.busy_now = False
        # When set, the running API keeps scheduled work active, as on the operating host.
        self.api_writes = False
        self.services: Any = None
        self.migrations: list[str] = []
        self.grant_drift: dict[str, Any] = {}
        self.grant_releases: list[str] = []
        self.problems: list[str] = []
        self.identifiers = {"read": OPERATING_CLUSTER, "migration": OPERATING_CLUSTER}
        self.holders: list[str] = []
        self.holder_queries: list[list[str] | None] = []

    def applied(self) -> list[int]:
        return sorted(self.versions)

    def system_identifiers(self) -> dict[str, str]:
        return dict(self.identifiers)

    def lock_holders(self, tables: list[str] | None) -> list[str]:
        self.holder_queries.append(tables)
        return list(self.holders)

    def busy(self) -> bool:
        if self.api_writes and self.services is not None and self.services.serving["api"]:
            return True
        return self.busy_now

    def migrate(self, release: Path) -> None:
        from scripts.release_agent import Fail

        self.migrations.append(release.name)
        if self.fail:
            raise Fail("Migration failed: ERROR: injected failure (SQLSTATE 42601)")
        for path in sorted((release / "infrastructure/migrations").glob("*.sql")):
            version = int(path.name.split("_", 1)[0])
            if version not in self.versions:
                self.versions.append(version)

    def object_problems(self, release: Path | None = None) -> list[str]:
        return list(self.problems)

    def reconcile_grants(self, release: Path) -> dict[str, Any]:
        self.grant_releases.append(release.name)
        drift, self.grant_drift = self.grant_drift, {}
        return drift

    def observe(self) -> dict[str, Any]:
        return {
            "wal": {
                "lsn_bytes": 1000,
                "archive_mode": "off",
                "archived_count": 0,
                "failed_count": 0,
                "last_failed_at": None,
            },
            "database_bytes": 10,
            "football_tables": 1,
            "governed_point": {"snapshot_id": "g" * 64, "excluded_dependencies": 159},
        }


class FakeServices:
    """A supervisor that starts whatever ``current`` points at."""

    def __init__(self, releases: Path) -> None:
        self.releases = releases
        self.serving: dict[str, str | None] = {"api": None, "web": None}
        self.broken: set[tuple[str, str]] = set()
        self.release_ids: dict[tuple[str, str], str | None] = {}
        self.log: list[tuple[str, str]] = []
        self.crash_next_restart = False

    def restart(self, name: str) -> None:
        if self.crash_next_restart:
            self.crash_next_restart = False
            raise RuntimeError("host lost power")
        sha = (self.releases / "current").resolve().name
        self.log.append(("restart", name))
        self.serving[name] = None if (name, sha) in self.broken else sha

    def stop(self, name: str) -> None:
        self.log.append(("stop", name))
        self.serving[name] = None

    def probe(self, name: str) -> dict[str, Any] | None:
        sha = self.serving[name]
        if sha is None:
            return None
        authorization = json.loads((self.releases / sha / ".build/authorization.json").read_text())
        return {
            "code_commit_sha": sha,
            "release_id": self.release_ids.get((name, sha), authorization["release_id"]),
            "deployed_at": "2026-11-17T10:00:00Z",
        }


class FakeBackups:
    def __init__(self) -> None:
        self.available = True
        self.phases: list[str] = []
        self.on_phase: Callable[[str], None] = lambda _: None
        self.created: list[tuple[str, str]] = []
        self.maintained: list[bool] = []
        self.rehearsed: list[str] = []
        self.migration_rehearsal: dict[str, Any] | None = None

    def create(
        self,
        record: dict[str, Any],
        requirement: str,
        kind: str = "RELEASE",
        progress: Callable[[str], None] | None = None,
        migrations: list[Path] | None = None,
    ) -> dict[str, Any]:
        self.rehearsed = [p.name for p in migrations or []]
        for phase in self.phases:
            assert progress is not None
            progress(phase)
            self.on_phase(phase)
        if not self.available:
            raise Block(
                "No independent backup destination is available (ntc: DISCONNECTED)."
                " Releases without migrations continue."
            )
        self.created.append((record["sha"], requirement))
        point: dict[str, Any] = {
            "destination": "offsite",
            "snapshot_id": "f" * 64,
            "scope": "DATABASE_ONLY",
        }
        if self.migration_rehearsal is not None:
            point["restore_rehearsal"] = {"migrations": self.migration_rehearsal}
        return point

    def maintain(self, idle: bool, publish: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        self.maintained.append(idle)
        return {"destinations": [], "message": ""}


class Harness:
    def __init__(self, tmp_path: Path) -> None:
        self.origin = Origin(tmp_path / "origin")
        workspace = tmp_path / "workspace"
        (workspace / ".local").mkdir(parents=True)
        releases = tmp_path / "releases"
        releases.mkdir()
        self.config = Config(
            repository="example/repo",
            remote_url=str(self.origin.root),
            workspace=workspace,
            releases_root=releases,
            runtime_env=tmp_path / "runtime.env",
            services={"api": {}, "web": {}},
            verify_timeout_seconds=0,
            retry_seconds=60,
            database_system_identifier=OPERATING_CLUSTER,
        )
        mirror = self.config.state_dir / "mirror.git"
        self.now = datetime(2026, 11, 17, 10, 0, tzinfo=UTC)
        self.github = FakeGitHub(self.origin)
        self.builder = FakeBuilder(releases, mirror)
        self.database = FakeDatabase()
        self.services = FakeServices(releases)
        self.backups = FakeBackups()
        self.git = Git(mirror, self.config.remote_url, "main")
        self.environment: dict[str, str] = {}
        self.github.status[self.origin.baseline] = "SUCCESS"
        self.agent().install(self.origin.baseline)
        # One-time setup: the supervisor starts the adopted baseline.
        self.services.restart("api")
        self.services.restart("web")

    def agent(self) -> Agent:
        return Agent(
            config=self.config,
            github=self.github,
            git=self.git,
            builder=self.builder,
            database=self.database,
            services=self.services,
            backups=self.backups,
            clock=lambda: self.now,
            sleep=lambda _: None,
        )

    def cycle(self) -> dict[str, Any]:
        self.now += timedelta(seconds=61)
        assert self.agent().cycle() == "OK"
        return self.state()

    def state(self) -> dict[str, Any]:
        state: dict[str, Any] = json.loads((self.config.state_dir / "state.json").read_text())
        return state

    def record(self, sha: str) -> dict[str, Any]:
        return next(r for r in self.state()["releases"] if r["sha"] == sha)

    def merge(
        self, files: dict[str, str] | None = None, ci: str = "SUCCESS", *, merged: bool = True
    ) -> str:
        sha = self.origin.merge(files or {f"go/{len(self.state()['releases'])}.go": "package x\n"})
        self.github.status[sha] = ci
        if not merged:
            self.github.unmerged.add(sha)
        return sha


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("web/components/example.tsx", "export const example = 1;\n"),
        ("go/api/example.go", "package example\n"),
        ("rust/simulation-core/src/example.rs", "const EXAMPLE: u32 = 1;\n"),
        ("python/football/example.py", "EXAMPLE = 1\n"),
        ("docs/example.md", "# Example\n"),
        ("schemas/contracts/example.schema.json", '{"type": "object"}\n'),
    ],
)
def test_merge_releases_automatically_and_reports_the_running_commit(
    harness: Harness, path: str, content: str
) -> None:
    sha = harness.merge({path: content})
    state = harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "SUCCEEDED"
    assert record["build_preparation"] == {
        "reused": False,
        "stages_seconds": {"checkout": 1, "next_build": 42},
        "web_build_cache": "WARM",
    }
    assert record["gates"] == {
        "ci": "PASS",
        "backup": "NOT_REQUIRED",
        "migration": "NOT_REQUIRED",
        "service": "PASS",
        "recovery": "PENDING",
    }
    assert state["running"]["sha"] == sha
    for svc in record["restarted_services"]:
        assert harness.services.serving[svc] == sha
    for svc in record["kept_services"]:
        assert harness.services.serving[svc] == harness.origin.baseline
    assert state["previous"]["sha"] == harness.origin.baseline
    authorization = json.loads(
        (harness.config.releases_root / sha / ".build/authorization.json").read_text()
    )
    assert (
        authorization["authorized_by"] == "MERGE_TO_MAIN" and authorization["candidate_sha"] == sha
    )
    assert (
        harness.config.releases_root / sha / ".build/authorization.json"
    ).stat().st_mode & 0o077 == 0
    ledger = (harness.config.state_dir / "ledger.jsonl").read_text().splitlines()
    assert [json.loads(line)["event"] for line in ledger if sha in line][-1] == "SUCCEEDED"
    assert harness.backups.created == [] and harness.database.migrations == []

    (harness.origin.root / "README.md").write_text("Uncommitted checkout edit\n")
    assert (harness.config.releases_root / sha / "README.md").read_text() == "baseline\n"
    assert harness.cycle()["running"] == state["running"]
    assert harness.builder.calls.count(sha) == 1


@pytest.mark.parametrize("ci", ["FAILURE", "PENDING", "SUCCESS"])
def test_manual_merge_deploys_whatever_the_optional_ci_reports(harness: Harness, ci: str) -> None:
    """Issue #448: the verified manual merge authorizes release; CI is advisory."""
    sha = harness.merge(ci=ci)
    assert harness.cycle()["running"]["sha"] == sha
    record = harness.record(sha)
    assert record["state"] == "SUCCEEDED" and record["gates"]["ci"] == "PASS"
    assert record["ci_workflow"]["run_id"] is None
    assert "no test result is claimed" in record["ci_detail"]
    authorization = json.loads(
        (harness.config.releases_root / sha / ".build/authorization.json").read_text()
    )
    assert authorization["ci"] == "NOT_REQUIRED"
    assert authorization["ci_source"] == "owner_manual_merge"
    assert authorization["ci_policy"] == "OWNER_MANUAL_MERGE issue-448/v1"
    assert authorization["tree"] == git(harness.origin.root, "rev-parse", f"{sha}^{{tree}}")


def test_waits_for_the_merged_pr_and_never_releases_an_unverified_merge(harness: Harness) -> None:
    sha = harness.merge(merged=False)
    assert harness.cycle()["running"]["sha"] == harness.origin.baseline
    assert harness.record(sha)["state"] == "CI_PENDING"
    assert harness.builder.calls == [harness.origin.baseline]
    harness.github.unmerged.clear()
    assert harness.cycle()["running"]["sha"] == sha


@pytest.mark.parametrize("state", ["CI_FAILED", "CI_PENDING"])
def test_commit_held_by_the_retired_ci_gate_releases_as_the_same_record(
    harness: Harness, state: str
) -> None:
    sha = harness.merge(merged=False)
    harness.cycle()
    agent = harness.agent()
    saved = agent.load()
    record = next(r for r in saved["releases"] if r["sha"] == sha)
    record["state"] = state
    if state == "CI_FAILED":
        record["gates"]["ci"] = "FAIL"
        record["ci_failed_at"] = record["updated_at"]
    write_private(agent.state_path, saved)
    harness.github.unmerged.clear()
    assert harness.cycle()["running"]["sha"] == sha
    assert harness.record(sha)["release_id"] == record["release_id"]
    assert [r["sha"] for r in harness.state()["releases"]].count(sha) == 1
    harness.cycle()
    assert harness.builder.calls.count(sha) == 1
    assert [p["merge_sha"] for p in released_pulls(harness)] == [sha]


@pytest.mark.parametrize("pending_rerun", [False, True])
def test_newer_merge_waits_for_intermediate_merge_identity_before_coalescing(
    harness: Harness, pending_rerun: bool
) -> None:
    first = harness.merge(merged=False)
    harness.cycle()
    if pending_rerun:
        harness.cycle()
    second = harness.merge()
    assert harness.cycle()["running"]["sha"] == harness.origin.baseline
    assert harness.builder.calls == [harness.origin.baseline]

    harness.github.unmerged.clear()
    assert harness.cycle()["running"]["sha"] == second
    assert harness.record(first)["state"] == "SUPERSEDED"
    assert first not in harness.builder.calls
    assert [p["merge_sha"] for p in released_pulls(harness)] == [second, first]
    included = harness.record(second)["included_merges"]
    assert [entry["sha"] for entry in included] == [first, second]
    ledger = (harness.config.state_dir / "ledger.jsonl").read_text().splitlines()
    recorded = [
        event for line in ledger if (event := json.loads(line))["event"] == "MERGES_VERIFIED"
    ]
    assert [event["included_merges"] for event in recorded] == [included]


def test_reselects_after_prepare_and_backs_up_only_the_combined_target(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = harness.merge({"infrastructure/migrations/202611200100_example.sql": ADDITIVE})
    prepare = harness.builder.prepare
    commits = []

    def merge_during_prepare(sha: str, log: Path, env: dict[str, str]) -> Path:
        if sha == first:
            commits.append(harness.merge({"README.md": "new docs\n"}))
            commits.append(
                harness.merge({"infrastructure/migrations/202611200200_example.sql": INCOMPATIBLE})
            )
        return prepare(sha, log, env)

    monkeypatch.setattr(harness.builder, "prepare", merge_during_prepare)
    state = harness.cycle()
    middle, target = commits
    assert state["running"]["sha"] == target
    assert harness.builder.calls == [harness.origin.baseline, first, target]
    assert harness.backups.created == [(target, "VERIFIED_RESTORE")]
    assert harness.database.migrations == [target]
    assert harness.database.versions == [202611200100, 202611200200]
    assert [entry["sha"] for entry in harness.record(target)["included_merges"]] == [
        first,
        middle,
        target,
    ]


def test_prepared_code_only_release_deploys_before_a_merge_that_arrived_during_its_build(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#465: a newer merge no longer discards a finished build at DEPLOY; it follows."""
    first = harness.merge({"web/app/page.tsx": "export default null\n"})
    prepare = harness.builder.prepare
    later = []

    def merge_during_prepare(sha: str, log: Path, env: dict[str, str]) -> Path:
        if sha == first:
            later.append(harness.merge({"go/api/example.go": "package example\n"}))
        return prepare(sha, log, env)

    monkeypatch.setattr(harness.builder, "prepare", merge_during_prepare)
    state = harness.cycle()
    (newer,) = later
    assert harness.record(first)["state"] == "SUCCEEDED"
    assert "NEWER_MERGE_FOLLOWS" in [e["event"] for e in harness.record(first)["events"]]
    assert [m["sha"] for m in harness.record(first)["included_merges"]] == [first]
    # Each commit is built once; the newer merge deploys right after.
    assert harness.builder.calls == [harness.origin.baseline, first, newer]
    assert state["running"]["sha"] == newer
    assert [m["sha"] for m in harness.record(newer)["included_merges"]] == [newer]


def test_reselects_before_backup_when_known_head_is_verified_during_prepare(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = harness.merge({"infrastructure/migrations/202611200100_example.sql": ADDITIVE})
    target = harness.merge({"README.md": "Already queued\n"}, merged=False)
    original = harness.builder.prepare

    def verify_during_prepare(sha: str, log: Path, env: dict[str, str]) -> Path:
        if sha == first:
            harness.github.unmerged.discard(target)
        return original(sha, log, env)

    monkeypatch.setattr(harness.builder, "prepare", verify_during_prepare)
    assert harness.cycle()["running"]["sha"] == target
    assert harness.backups.created == [(target, "VERIFIED_CHECKSUM")]
    assert harness.database.migrations == [target]


def queue_admin_retry(harness: Harness, sha: str, token: str) -> None:
    requests = harness.config.state_dir / "requests"
    requests.mkdir(exist_ok=True)
    write_private(
        requests / f"release-retry-{token}.json",
        {
            "sha": sha,
            "release_id": harness.record(sha)["release_id"],
            "request_id": token,
            "requested_at": harness.now.isoformat(),
        },
    )


def test_admin_retry_survives_restart_and_revalidates_the_merge(harness: Harness) -> None:
    sha = harness.merge()
    harness.builder.failures[sha] = harness.config.max_attempts
    for _ in range(harness.config.max_attempts):
        harness.now += timedelta(hours=1)
        harness.cycle()
    failed = harness.record(sha)
    assert failed["state"] == "FAILED"
    token = failed["retry_action"]["token"]
    queue_admin_retry(harness, sha, token)

    harness.github.available = False
    assert harness.cycle()["running"]["sha"] == harness.origin.baseline
    assert harness.record(sha)["state"] == "RETRYING"
    queue_admin_retry(harness, sha, token)  # Replay after the write and before acknowledgement.
    harness.github.available = True
    harness.github.unmerged.add(sha)
    harness.cycle()
    assert harness.record(sha)["state"] == "CI_PENDING"
    harness.github.unmerged.clear()
    assert harness.cycle()["running"]["sha"] == sha
    deployed = harness.record(sha)
    assert deployed["release_id"] == failed["release_id"]
    assert deployed["retry"]["request_id"] == token
    assert [e["event"] for e in deployed["events"]].count("RETRY_REQUESTED") == 1


def test_admin_retry_after_verified_code_only_rollback(harness: Harness) -> None:
    sha = harness.merge()
    harness.services.broken.add(("api", sha))
    harness.cycle()
    rolled_back = harness.record(sha)
    assert rolled_back["state"] == "ROLLED_BACK"
    queue_admin_retry(harness, sha, rolled_back["retry_action"]["token"])
    harness.services.broken.clear()
    assert harness.cycle()["running"]["sha"] == sha
    assert harness.record(sha)["gates"]["migration"] == "NOT_REQUIRED"
    assert harness.database.migrations == []


def test_optional_ci_never_bypasses_backup_or_restore(harness: Harness) -> None:
    sha = harness.merge(
        {"infrastructure/migrations/202611200100_example.sql": INCOMPATIBLE}, ci="FAILURE"
    )
    harness.backups.available = False
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "BLOCKED"
    assert record["gates"]["ci"] == "PASS"
    assert record["gates"]["backup"] == "BLOCKED"
    assert "token" not in record["retry_action"]
    queue_admin_retry(harness, sha, "a" * 32)
    assert harness.cycle()["running"]["sha"] == harness.origin.baseline
    assert harness.database.migrations == []


def test_merge_is_rechecked_after_build_before_any_deployment(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = harness.merge()
    prepare = harness.builder.prepare

    def lose_identity(*args: Any) -> Path:
        release = prepare(*args)
        harness.github.unmerged.add(sha)
        return release

    monkeypatch.setattr(harness.builder, "prepare", lose_identity)
    assert harness.cycle()["running"]["sha"] == harness.origin.baseline
    assert harness.record(sha)["state"] == "CI_PENDING"
    harness.github.unmerged.clear()
    assert harness.cycle()["running"]["sha"] == sha
    assert harness.builder.calls.count(sha) == 1


def test_interrupted_migration_with_pending_ledger_never_replays(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = harness.merge({"infrastructure/migrations/202611200100_example.sql": INCOMPATIBLE})
    called = []

    def interrupt(release: Path) -> None:
        called.append(release)
        raise RuntimeError("host interrupted during Goose")

    monkeypatch.setattr(harness.database, "migrate", interrupt)
    with pytest.raises(RuntimeError, match="host interrupted"):
        harness.agent().cycle()
    assert harness.cycle()["running"]["sha"] == harness.origin.baseline
    record = harness.record(sha)
    assert record["state"] == "FAILED"
    assert record["gates"]["migration"] == "FAIL"
    assert "pending versions" in record["outcome"]
    assert "token" not in record["retry_action"]
    assert len(called) == 1


def test_restart_after_applied_migration_uses_ledger_without_repeating(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = harness.merge({"infrastructure/migrations/202611200100_example.sql": INCOMPATIBLE})
    migrate = harness.database.migrate

    def crash_after_commit(release: Path) -> None:
        migrate(release)
        raise RuntimeError("host interrupted after Goose")

    monkeypatch.setattr(harness.database, "migrate", crash_after_commit)
    with pytest.raises(RuntimeError, match="host interrupted"):
        harness.agent().cycle()
    harness.github.available = False
    (harness.config.state_dir / DEPLOYMENT_PAUSE).touch()
    assert harness.cycle()["running"]["sha"] == sha
    assert harness.database.migrations == [sha]
    assert harness.record(sha)["gates"]["migration"] == "PASS"


def test_every_release_reconciles_runtime_grants_and_records_repairs(harness: Harness) -> None:
    harness.database.grant_drift = {
        "provider_history_requalification": {"grant:matchforge_worker": ["INSERT"]}
    }
    sha = harness.merge()
    harness.cycle()
    assert harness.database.grant_releases == [sha]
    events = [e for e in harness.record(sha)["events"] if e["event"] == "GRANTS_RECONCILED"]
    assert len(events) == 1 and "provider_history_requalification" in events[0]["detail"]


def test_ungoverned_objects_block_a_release_while_the_api_serves(harness: Harness) -> None:
    """canonical_team_aliases (11 December): a disposition admitted a migration applied by
    hand, and its table had no owner role or grants. The catalogue itself must pass."""
    before = harness.state()["running"]["sha"]
    harness.database.problems = ["football.canonical_team_aliases is owned by football"]
    sha = harness.merge()
    harness.cycle()
    record = harness.record(sha)
    assert harness.state()["running"]["sha"] == before
    assert harness.database.migrations == []
    assert "canonical_team_aliases is owned by football" in json.dumps(record)
    harness.database.problems = []
    assert harness.cycle()["running"]["sha"] == sha


def released_pulls(harness: Harness) -> list[dict[str, Any]]:
    path = harness.config.state_dir / "released-pulls.json"
    return json.loads(path.read_text()) if path.exists() else []


def test_released_pulls_list_every_merge_in_a_verified_release(harness: Harness) -> None:
    first, second = harness.merge(), harness.merge()
    failed = harness.merge(merged=False)
    harness.cycle()
    assert harness.record(first)["state"] == "SUPERSEDED"
    release_id = harness.record(second)["release_id"]
    pulls = released_pulls(harness)
    # The superseded merge ships with the later one; the unverified merge never ran.
    assert [(p["merge_sha"], p["release_id"]) for p in pulls] == [
        (second, release_id),
        (first, release_id),
    ]
    assert pulls[0]["head_ref"] == f"ft/{second[:8]}" and pulls[0]["head_sha"] == git(
        harness.origin.root, "rev-parse", f"{second}^2"
    )
    assert failed not in {p["merge_sha"] for p in pulls}
    harness.cycle()
    assert len(released_pulls(harness)) == 2, "a published pull request is listed once"
    assert (harness.config.state_dir / "released-pulls.json").stat().st_mode & 0o777 == 0o600


def test_coalesced_release_waits_for_all_pull_request_identities(harness: Harness) -> None:
    older, latest = harness.merge(), harness.merge()
    harness.github.pulls_unavailable.add(older)
    assert harness.cycle()["running"]["sha"] == harness.origin.baseline
    assert released_pulls(harness) == []
    harness.github.pulls_unavailable.clear()
    assert harness.cycle()["running"]["sha"] == latest
    assert [p["merge_sha"] for p in released_pulls(harness)] == [latest, older]


def test_merge_identity_must_be_available_before_deployment(harness: Harness) -> None:
    sha = harness.merge()
    harness.github.pulls_unavailable.add(sha)
    assert harness.cycle()["running"]["sha"] == harness.origin.baseline
    assert released_pulls(harness) == []
    harness.github.pulls_unavailable.clear()
    assert harness.cycle()["running"]["sha"] == sha
    assert [p["merge_sha"] for p in released_pulls(harness)] == [sha]


def test_concurrent_merges_release_latest_validated_commit_and_keep_history(
    harness: Harness,
) -> None:
    first, second = harness.merge(), harness.merge()
    third = harness.merge(merged=False)
    state = harness.cycle()
    assert state["running"]["sha"] == second
    assert harness.record(first)["state"] == "SUPERSEDED"
    assert harness.record(third)["state"] == "CI_PENDING"
    harness.github.unmerged.clear()
    assert harness.cycle()["running"]["sha"] == third
    assert [r["sha"] for r in harness.state()["releases"]] == [
        harness.origin.baseline,
        first,
        second,
        third,
    ]


def test_overlapping_cycle_cannot_change_state(harness: Harness) -> None:
    harness.merge()
    before = harness.state()
    with (harness.config.state_dir / "agent.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert harness.agent().cycle() == "BUSY"
    assert harness.state() == before


def test_failed_build_retries_then_fails_without_marking_success(harness: Harness) -> None:
    sha = harness.merge()
    harness.builder.failures[sha] = 1
    harness.cycle()
    assert harness.record(sha)["state"] == "PREPARING" and harness.record(sha)["attempts"] == 1
    harness.now += timedelta(minutes=5)
    assert harness.cycle()["running"]["sha"] == sha
    flaky = harness.merge()
    harness.builder.failures[flaky] = 5
    for _ in range(4):
        harness.now += timedelta(hours=1)
        harness.cycle()
    record = harness.record(flaky)
    assert record["state"] == "FAILED" and "Gave up after 3 attempts" in record["outcome"]
    assert harness.state()["running"]["sha"] == sha


def test_missing_backup_destination_blocks_only_migration_releases(harness: Harness) -> None:
    harness.backups.available = False
    code_only = harness.merge()
    assert harness.cycle()["running"]["sha"] == code_only
    migration = harness.merge({"infrastructure/migrations/202611200100_example.sql": ADDITIVE})
    harness.cycle()
    record = harness.record(migration)
    assert record["state"] == "BLOCKED" and record["gates"]["backup"] == "BLOCKED"
    assert "No independent backup destination" in record["blocked_reason"]
    assert harness.database.versions == [] and harness.state()["running"]["sha"] == code_only
    harness.backups.available = True
    state = harness.cycle()
    assert state["running"]["sha"] == migration
    assert harness.backups.created == [(migration, "VERIFIED_CHECKSUM")]
    assert harness.database.versions == [202611200100]
    assert harness.record(migration)["migration_version"] == 202611200100
    allowances = json.loads((harness.config.state_dir / "schema-allowances.json").read_text())
    assert allowances[code_only] == [202611200100]


def test_failed_migration_keeps_previous_release_serving(harness: Harness) -> None:
    harness.database.fail = True
    sha = harness.merge({"infrastructure/migrations/202611200100_example.sql": ADDITIVE})
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "FAILED" and record["gates"]["migration"] == "FAIL"
    assert record["gates"]["recovery"] == "PREVIOUS_RELEASE_SERVING"
    assert "injected failure" in record["outcome"]
    assert harness.services.serving["api"] == harness.origin.baseline
    assert harness.state()["running"]["sha"] == harness.origin.baseline


@pytest.mark.parametrize("service", ["api", "web"])
def test_unhealthy_release_rolls_back_automatically(harness: Harness, service: str) -> None:
    files = {"infrastructure/migrations/202611200100_example.sql": ADDITIVE}
    if service == "web":
        files["web/app/example.tsx"] = "export const x = 1;\n"
    sha = harness.merge(files)
    harness.services.broken.add((service, sha))
    state = harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "ROLLED_BACK" and record["gates"]["recovery"] == "ROLLED_BACK"
    assert state["running"]["sha"] == harness.origin.baseline == harness.services.serving["api"]
    assert harness.database.versions == [202611200100]  # compatible schema and writes are kept


@pytest.mark.parametrize(("service", "release_id"), [("api", None), ("web", "wrong-release")])
def test_matching_sha_with_wrong_release_id_rolls_back(
    harness: Harness, service: str, release_id: str | None
) -> None:
    files = {"web/app/example.tsx": "export const x = 1;\n"} if service == "web" else None
    sha = harness.merge(files)
    harness.services.release_ids[service, sha] = release_id
    state = harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "ROLLED_BACK"
    assert record["gates"]["service"] == "FAIL"
    assert record["gates"]["recovery"] == "ROLLED_BACK"
    assert state["running"]["sha"] == harness.origin.baseline
    assert set(harness.services.serving.values()) == {harness.origin.baseline}


def test_incompatible_migration_fences_writers_and_recovers_forward(harness: Harness) -> None:
    sha = harness.merge({"infrastructure/migrations/202611200100_example.sql": INCOMPATIBLE})
    harness.services.broken.add(("api", sha))
    harness.cycle()
    record = harness.record(sha)
    assert harness.backups.created == [(sha, "VERIFIED_RESTORE")]
    assert ("stop", "api") in harness.services.log
    assert (
        record["state"] == "FAILED" and record["gates"]["recovery"] == "FORWARD_RECOVERY_REQUIRED"
    )
    fix = harness.merge()
    state = harness.cycle()
    assert state["running"]["sha"] == fix == harness.services.serving["api"]
    assert harness.database.migrations == [sha]


def test_interrupted_release_resumes_after_host_restart(harness: Harness) -> None:
    sha = harness.merge()
    harness.services.crash_next_restart = True
    with pytest.raises(RuntimeError):
        harness.agent().cycle()
    assert harness.record(sha)["state"] == "DEPLOYING"
    assert harness.cycle()["running"]["sha"] == sha
    assert harness.builder.calls.count(sha) == 1


@pytest.mark.parametrize("damage", ["none", "binary", "stale_commit"])
def test_only_reuses_a_verified_build_for_the_same_commit(harness: Harness, damage: str) -> None:
    harness.backups.available = False
    sha = harness.merge({"infrastructure/migrations/202611200100_example.sql": ADDITIVE})
    harness.cycle()
    candidate = harness.config.releases_root / sha
    if damage == "binary":
        (candidate / ".build/bin/football-api").write_text("wrong artifact")
    if damage == "stale_commit":
        marker = candidate / ".build/prepared.json"
        marker.write_text(json.dumps({"sha": harness.origin.baseline}))

    agent = harness.agent()
    agent.state = harness.state()
    record = harness.record(sha)
    agent.step_prepare(record)
    assert record["build_preparation"]["reused"] is (damage == "none")
    assert harness.builder.calls.count(sha) == (1 if damage == "none" else 2)
    assert harness.database.migrations == []
    assert harness.services.serving["api"] == harness.origin.baseline
    assert (candidate / ".build/bin/football-api").read_text() == sha


def test_undeclared_data_change_fails_closed_with_an_actionable_reason(harness: Harness) -> None:
    sha = harness.merge({"infrastructure/migrations/202611200100_example.sql": UNDECLARED})
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "FAILED"
    assert "matchforge-release declaration" in record["outcome"]
    assert harness.database.versions == [] and harness.backups.created == []


def test_unexplained_applied_migration_blocks_until_a_reviewed_disposition(
    harness: Harness,
) -> None:
    harness.database.versions = [202610220100]
    sha = harness.merge()
    harness.cycle()
    assert harness.record(sha)["state"] == "BLOCKED"
    assert "202610220100" in harness.record(sha)["blocked_reason"]
    disposition = json.dumps(
        [{"version": 202610220100, "reason": "Original SQL reviewed.", "reference": "PR"}]
    )
    fix = harness.merge({"infrastructure/release/applied-only-migrations.json": disposition})
    assert harness.cycle()["running"]["sha"] == fix
    assert harness.record(sha)["state"] == "SUPERSEDED"


def test_cutover_github_outage_keeps_migration_writers_serving(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = harness.merge({"infrastructure/migrations/202611200100_example.sql": INCOMPATIBLE})
    original = harness.backups.create

    def backup_then_outage(record: dict[str, Any], requirement: str, **_: Any) -> dict[str, Any]:
        point = original(record, requirement)
        harness.github.available = False
        return point

    monkeypatch.setattr(harness.backups, "create", backup_then_outage)
    assert harness.cycle()["running"]["sha"] == harness.origin.baseline
    assert harness.record(sha)["gates"]["backup"] == "PASS"
    assert harness.database.migrations == []
    assert ("stop", "api") not in harness.services.log

    harness.github.available = True
    assert harness.cycle()["running"]["sha"] == sha
    assert harness.backups.created == [(sha, "VERIFIED_RESTORE")]


def test_github_outage_is_recorded_and_retried(harness: Harness) -> None:
    sha = harness.merge()
    harness.github.available = False
    state = harness.cycle()
    assert (
        state["agent"]["remote"] == "UNAVAILABLE"
        and state["running"]["sha"] == harness.origin.baseline
    )
    harness.github.available = True
    assert harness.cycle()["running"]["sha"] == sha


def test_baseline_must_be_served_before_releases_continue(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.services.serving = {"api": None, "web": None}
    state = json.loads((harness.config.state_dir / "state.json").read_text())
    state["running"]["verified"] = False
    (harness.config.state_dir / "state.json").write_text(json.dumps(state))
    sha = harness.merge()
    state = harness.cycle()
    assert "one-time service setup" in state["agent"]["message"]
    assert all(r["sha"] != sha for r in state["releases"])


def test_github_cli_retries_dropped_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def flaky(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        if len(calls) < 3:
            raise subprocess.TimeoutExpired(command, 15)
        return subprocess.CompletedProcess(command, 0, stdout='{"ok": true}')

    monkeypatch.setattr(subprocess, "run", flaky)
    github = GitHubCLI("owner/repo", ())
    assert github.api("repos/owner/repo") == {"ok": True} and len(calls) == 3

    def down(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        raise subprocess.CalledProcessError(1, command)

    calls.clear()
    monkeypatch.setattr(subprocess, "run", down)
    with pytest.raises(Retry):
        github.api("repos/owner/repo")
    assert len(calls) == GitHubCLI.attempts


def test_github_uses_latest_push_run_and_jobs_from_its_exact_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sha = "a" * 40
    workflow = {
        "id": 44214588113,
        "run_number": 42,
        "run_attempt": 2,
        "status": "queued",
        "head_sha": sha,
        "head_branch": "main",
        "event": "push",
    }
    other = {**workflow, "id": 44214588114, "run_number": 43, "event": "pull_request"}
    check = {
        "id": 1,
        "name": "Deterministic checks",
        "status": "completed",
        "conclusion": "success",
        "head_sha": sha,
        "run_id": workflow["id"],
    }
    jobs = [{**check, "head_sha": "b" * 40}]
    calls = []

    def api(path: str) -> dict[str, Any]:
        calls.append(path)
        if "/workflows/ci.yml/runs?" in path:
            return {"workflow_runs": [other, workflow]}
        if "/jobs?" in path:
            assert f"/runs/{workflow['id']}/attempts/2/jobs?" in path
            return {"jobs": jobs}
        return workflow

    github = GitHubCLI("owner/repo", ("Deterministic checks",))
    monkeypatch.setattr(github, "api", api)
    assert github.checks(sha).status == "PENDING"
    assert len(calls) == 1
    workflow["status"] = "completed"
    assert github.checks(sha).status == "PENDING"
    jobs.append(check)
    assert github.checks(sha) == CIResult(
        "SUCCESS", "1 required check(s) passed.", workflow["id"], 2
    )
    calls.clear()
    assert github.checks(sha).status == "SUCCESS"
    assert len(calls) == 1 and "/workflows/ci.yml/runs?" in calls[0]
    workflow.update(run_attempt=3, status="in_progress")
    assert github.checks(sha).status == "PENDING"


def test_github_budget_refusal_waits_for_current_success(monkeypatch: pytest.MonkeyPatch) -> None:
    sha = "a" * 40
    workflow = {
        "id": 12,
        "run_number": 4,
        "run_attempt": 1,
        "head_sha": sha,
        "head_branch": "main",
        "event": "push",
        "status": "completed",
        "conclusion": "failure",
    }
    job = {
        "id": 34,
        "name": "Deterministic checks",
        "head_sha": sha,
        "run_id": 12,
        "status": "completed",
        "conclusion": "failure",
        "steps": [],
    }

    def api(path: str) -> Any:
        if "/workflows/ci.yml/runs?" in path:
            return {"workflow_runs": [workflow]}
        if "/jobs?" in path:
            assert f"/attempts/{workflow['run_attempt']}/" in path
            return {"jobs": [job]}
        if "/annotations?" in path:
            return [
                {
                    "annotation_level": "failure",
                    "message": (
                        "The job was not started because recent account payments have failed "
                        "or your spending limit needs to be increased."
                    ),
                }
            ]
        return workflow

    github = GitHubCLI("owner/repo", ("Deterministic checks",))
    monkeypatch.setattr(github, "api", api)
    pending = github.checks(sha)
    assert pending.status == "PENDING"
    assert pending.detail.startswith("CI_BUDGET_BLOCKED:")
    workflow.update(run_attempt=2, conclusion="success")
    job.update(conclusion="success", steps=[{"name": "Verify required jobs"}])
    assert github.checks(sha).status == "SUCCESS"


def test_followup_merge_deploys_without_waiting_for_launchd(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = harness.merge({"go/api/first.go": "package first\n"})
    restart = harness.services.restart
    followup = []

    def merge_on_restart(name: str) -> None:
        if not followup:
            followup.append(harness.merge({"go/api/second.go": "package second\n"}))
        restart(name)

    monkeypatch.setattr(harness.services, "restart", merge_on_restart)
    state = harness.cycle()
    assert state["running"]["sha"] == followup[0]
    assert state["previous"]["sha"] == first
    assert harness.record(first)["state"] == "SUCCEEDED"
    assert harness.builder.calls == [harness.origin.baseline, first, followup[0]]


def test_verified_successor_can_include_a_failed_build(harness: Harness) -> None:
    first = harness.merge({"README.md": "Build failure\n"})
    harness.builder.failures[first] = harness.config.max_attempts
    for _ in range(harness.config.max_attempts):
        harness.now += timedelta(minutes=10)
        harness.cycle()
    assert harness.record(first)["state"] == "FAILED"
    newer = harness.merge({"README.md": "Corrected build\n"})
    assert harness.cycle()["running"]["sha"] == newer
    assert harness.record(first)["state"] == "FAILED"
    assert harness.record(first)["superseded_by"] == newer
    assert [p["merge_sha"] for p in released_pulls(harness)] == [newer, first]


def test_github_pull_identity_includes_cleanup_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    sha = "1" * 40
    head = "2" * 40
    pull = {
        "number": 359,
        "html_url": "https://github.com/owner/repo/pull/359",
        "merged_at": "2026-11-18T09:00:00Z",
        "base": {"ref": "main"},
        "merge_commit_sha": sha,
        "head": {"ref": "ft/release-ci-rerun-retry", "sha": head},
    }
    other = [
        {**pull, "merged_at": None},
        {**pull, "base": {"ref": "other"}},
        {**pull, "merge_commit_sha": head},
    ]
    github = GitHubCLI("owner/repo", ("Deterministic checks",))
    monkeypatch.setattr(github, "api", lambda _: other)
    assert github.pull_request(sha) is None
    other.append(pull)
    assert github.pull_request(sha) == {
        "number": 359,
        "merged_at": pull["merged_at"],
        "url": pull["html_url"],
        "head_ref": "ft/release-ci-rerun-retry",
        "head_sha": head,
    }


def test_check_outcome_uses_latest_run_and_required_names() -> None:
    runs = [
        {"id": 1, "name": "Deterministic checks", "status": "completed", "conclusion": "failure"},
        {"id": 2, "name": "Deterministic checks", "status": "completed", "conclusion": "success"},
        {"id": 3, "name": "Build", "status": "completed", "conclusion": "skipped"},
    ]
    assert check_outcome(runs, ("Deterministic checks",))[0] == "SUCCESS"
    assert check_outcome(runs, ())[0] == "SUCCESS"
    assert check_outcome(runs, ("Build",))[0] == "FAILURE"
    assert check_outcome(runs, ("Missing",))[0] == "PENDING"
    assert check_outcome([], ())[0] == "PENDING"


def test_wal_rate_and_launchd_jobs(harness: Harness) -> None:
    samples = [
        {"at": "2026-11-17T00:00:00Z", "lsn_bytes": 0},
        {"at": "2026-11-17T12:00:00Z", "lsn_bytes": 500},
    ]
    assert wal_rate(samples) == 1000 and wal_rate(samples[:1]) is None
    jobs = launchd_jobs(harness.config, harness.config.workspace / "config.json")
    assert jobs["agent"]["StartInterval"] == 60 and jobs["api"]["KeepAlive"] is True
    assert jobs["web"]["ProgramArguments"][-2].endswith("releases/current")
    # Serving runs at standard priority; the agent and operations stay in the background band.
    assert {name: job["ProcessType"] for name, job in jobs.items()} == {
        "agent": "Background",
        "operations": "Background",
        "api": "Standard",
        "web": "Standard",
    }


def test_schema_guard_rejects_pending_and_unknown_migrations() -> None:
    assert problem({1, 2}, {1, 2}, set()) is None
    assert "pending" in (problem({1}, {1, 2}, set()) or "")
    assert "not compatible" in (problem({1, 2, 3}, {1, 2}, set()) or "")
    assert problem({1, 2, 3}, {1, 2}, {3}) is None


def test_backup_maintenance_runs_only_between_releases(harness: Harness) -> None:
    sha = harness.merge(merged=False)
    harness.cycle()
    assert harness.record(sha)["state"] == "CI_PENDING" and harness.backups.maintained == [False]
    harness.github.unmerged.clear()
    harness.cycle()
    harness.cycle()
    assert harness.record(sha)["state"] == "SUCCEEDED"
    assert harness.backups.maintained[-1] is True
    assert harness.state()["backups"]["activity"] == "IDLE"


def test_the_pitr_archive_informs_releases_but_never_replaces_their_backup(
    harness: Harness, tmp_path: Path
) -> None:
    """Enabled, healthy or not, the release's own backup is still taken; only critical
    recovery storage makes a migration wait, and never a code-only release."""
    policy = Path("infrastructure/pitr/storage-policy.example.json").resolve()
    off = launchd_jobs(harness.config, tmp_path / "agent.json")
    assert not [name for name in off if name.startswith("pitr")]
    harness.config = replace(
        harness.config, pitr={"enabled": True, "policy": str(policy), "database_user": "football"}
    )
    jobs = launchd_jobs(harness.config, tmp_path / "agent.json")
    assert jobs["pitr-monitor"]["StartInterval"] == 60
    assert jobs["pitr-maintain"]["ProgramArguments"][-2:] == [
        "maintain",
        str(tmp_path / "agent.json"),
    ]
    status = harness.config.state_dir / "pitr" / "status.json"
    status.parent.mkdir(parents=True)

    def publish(*alerts: dict[str, str]) -> None:
        # Cycles advance this clock by a minute; the reading stays fresh for both.
        status.write_text(
            json.dumps({"observed_at": harness.now.isoformat(), "alerts": list(alerts)})
        )

    full = {"code": "STORAGE_CRITICAL", "level": "CRITICAL", "detail": "The volume is 90% used."}
    publish(full)
    migration = harness.merge({"infrastructure/migrations/20261210010000_add_col.sql": ADDITIVE})
    state = harness.cycle()
    assert state["running"]["sha"] == harness.origin.baseline
    assert "Recovery storage is critical" in harness.record(migration)["blocked_reason"]
    assert harness.backups.created == [] and "STORAGE_CRITICAL" in state["backups"]["message"]

    harness.now += timedelta(hours=1)
    publish()
    assert harness.cycle()["running"]["sha"] == migration
    assert [sha for sha, _ in harness.backups.created] == [migration]
    decision = harness.record(migration)["backup_decision"]["pitr"]
    assert decision["would_cover"] is True and decision["relied_on"] is False

    publish(full)
    code = harness.merge({"docs/example.md": "# Example\n"})
    assert harness.cycle()["running"]["sha"] == code


def test_launchd_setup_refuses_privacy_protected_folders(harness: Harness, tmp_path: Path) -> None:
    from scripts.release_agent import privacy_problem

    home = harness.config.workspace.parent
    assert privacy_problem(harness.config, home=tmp_path / "elsewhere") is None
    (home / "Desktop").mkdir(exist_ok=True)
    moved = replace(harness.config, workspace=home / "Desktop" / "workspace")
    assert "privacy protection" in (privacy_problem(moved, home=home) or "")


def test_config_rejects_whitespace_in_build_paths(tmp_path: Path) -> None:
    from scripts.release_agent import Config

    config = tmp_path / "agent.json"
    value = {
        "repository": "o/r",
        "remote_url": "https://example.invalid/o/r.git",
        "workspace": str(tmp_path / "workspace"),
        "releases_root": str(tmp_path / "Application Support" / "releases"),
        "runtime_env": str(tmp_path / "runtime.env"),
        "services": {"api": {}, "web": {}},
    }
    config.write_text(json.dumps(value))
    config.chmod(0o600)
    with pytest.raises(ValueError, match="whitespace"):
        Config.load(config)


def write_cache_request(harness: Harness, caches: list[str]) -> Path:
    path = harness.config.state_dir / "requests" / "build-cache-prune.json"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"request_id": "req-1", "requested_at": "2026-11-17T14:00:00Z", "caches": caches}
        )
    )
    path.chmod(0o600)
    return path


def test_build_cache_prune_waits_for_releases_and_clears_only_requested_caches(
    harness: Harness,
) -> None:
    cache = harness.config.releases_root / ".cache"
    modules = cache / "go-mod-cache" / "example.com" / "m@v1"
    modules.mkdir(parents=True)
    (modules / "go.mod").write_text("module m\n")
    (modules / "go.mod").chmod(0o444)
    modules.chmod(0o555)
    (cache / "uv-cache").mkdir()
    (cache / "uv-cache" / "wheel").write_bytes(b"x" * 4096)
    request = write_cache_request(harness, ["go-modules"])

    sha = harness.merge(merged=False)
    state = harness.cycle()
    assert state["build_cache"]["pending"]["waiting_for"] == "the release in progress"
    assert modules.exists() and request.exists()

    harness.github.unmerged.discard(sha)
    harness.cycle()
    state = harness.cycle()
    result = state["build_cache"]["last_prune"]
    assert result["status"] == "SUCCEEDED" and result["cleared"] == ["go-modules"]
    assert result["freed_bytes"] > 0 and state["build_cache"]["pending"] is None
    assert not (cache / "go-mod-cache").exists() and (cache / "uv-cache" / "wheel").exists()
    assert not request.exists()
    sizes = {e["name"]: e["bytes"] for e in state["build_cache"]["entries"]}
    assert sizes["go-modules"] == 0 and sizes["uv"] > 0
    ledger = (harness.config.state_dir / "ledger.jsonl").read_text()
    assert "BUILD_CACHE_PRUNED" in ledger


def test_invalid_build_cache_request_is_discarded(harness: Harness) -> None:
    request = write_cache_request(harness, ["uv", "../../workspace"])
    state = harness.cycle()
    assert state["build_cache"]["pending"] is None and "last_prune" not in state["build_cache"]
    assert not request.exists()
    assert "BUILD_CACHE_REQUEST_REJECTED" in (harness.config.state_dir / "ledger.jsonl").read_text()


def test_migration_pauses_api_work_instead_of_waiting_for_a_quiet_moment(harness: Harness) -> None:
    harness.database.services = harness.services
    harness.database.api_writes = True
    sha = harness.merge({"infrastructure/migrations/202611200100_example.sql": ADDITIVE})
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "SUCCEEDED" and harness.database.versions == [202611200100]
    events = [e["event"] for e in record["events"]]
    assert events.index("WRITERS_PAUSED") < events.index("MIGRATED") < events.index("DEPLOYED")
    assert harness.services.serving["api"] == sha
    assert harness.services.serving["web"] == harness.origin.baseline


def test_drain_timeout_restarts_the_api_and_retries(harness: Harness) -> None:
    harness.database.busy_now = True
    sha = harness.merge({"infrastructure/migrations/202611200100_example.sql": ADDITIVE})
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "BLOCKED" and "still active" in record["blocked_reason"]
    assert harness.database.versions == [] and record["api_stopped"] is False
    assert harness.services.serving["api"] == harness.origin.baseline
    harness.database.busy_now = False
    harness.cycle()
    assert harness.record(sha)["state"] == "SUCCEEDED"
    assert harness.database.versions == [202611200100]


def test_failed_migration_after_pausing_restarts_the_previous_api(harness: Harness) -> None:
    harness.database.services = harness.services
    harness.database.api_writes = True
    harness.database.fail = True
    sha = harness.merge({"infrastructure/migrations/202611200100_example.sql": ADDITIVE})
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "FAILED" and record["gates"]["recovery"] == "PREVIOUS_RELEASE_SERVING"
    assert harness.services.serving["api"] == harness.origin.baseline


def test_undeclared_merge_blocks_after_pausing_and_restarts_the_previous_api(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #448: a block before migrating never leaves the API stopped."""
    from scripts import release_operations

    harness.database.services = harness.services
    harness.database.api_writes = True
    sha = harness.merge(
        {
            "scripts/release_operations.py": "# enables operations\n",
            "infrastructure/migrations/202611200100_example.sql": ADDITIVE,
        }
    )
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "BLOCKED" and "operation declaration" in record["blocked_reason"]
    assert "WRITERS_PAUSED" in [e["event"] for e in record["events"]]
    assert harness.database.versions == [] and record["api_stopped"] is False
    assert harness.services.serving["api"] == harness.origin.baseline

    # An exemption naming another PR is refused.
    monkeypatch.setitem(release_operations.UNDECLARED_MERGES, sha, 451)
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "BLOCKED" and "names PR #451" in record["blocked_reason"]
    assert harness.services.serving["api"] == harness.origin.baseline

    # A reviewed exemption releases the same record without a declaration.
    monkeypatch.setitem(release_operations.UNDECLARED_MERGES, sha, 300)
    harness.cycle()
    assert harness.record(sha)["state"] == "SUCCEEDED"
    assert harness.database.versions == [202611200100]
    assert harness.services.serving["api"] == sha


def exemptions(*merges: tuple[str, int]) -> str:
    entries = [{"sha": sha, "pull_request": pull, "reason": "Reviewed."} for sha, pull in merges]
    return json.dumps({"version": 1, "merges": entries})


NONE_DECLARATION = '{"version":1,"classification":"NONE","operations":[]}'


def test_candidate_exemptions_release_an_undeclared_merge_without_new_agent_code(
    harness: Harness,
) -> None:
    """Issue #441: the reviewed list ships in the candidate, not in agent code."""
    from scripts import release_operations

    undeclared = harness.merge({"scripts/release_operations.py": "# enables operations\n"})
    harness.cycle()
    assert harness.record(undeclared)["state"] == "BLOCKED"
    assert undeclared not in release_operations.UNDECLARED_MERGES

    fix = harness.merge(
        {
            release_operations.UNDECLARED_PATH: exemptions((undeclared, 300)),
            "infrastructure/release/operations/exempt-undeclared.json": NONE_DECLARATION,
        }
    )
    harness.cycle()
    assert harness.record(fix)["state"] == "SUCCEEDED"
    assert harness.record(undeclared)["state"] == "SUPERSEDED"
    assert harness.services.serving["api"] == fix


@pytest.mark.parametrize(
    "contents",
    [
        "not json",
        json.dumps({"version": 2, "merges": []}),
        json.dumps({"version": 1, "merges": [{"sha": "abc", "pull_request": 300, "reason": "x"}]}),
    ],
)
def test_invalid_candidate_exemptions_block_the_release(harness: Harness, contents: str) -> None:
    from scripts import release_operations

    sha = harness.merge(
        {
            "scripts/release_operations.py": "# enables operations\n",
            release_operations.UNDECLARED_PATH: contents,
            "infrastructure/release/operations/bad-exemptions.json": NONE_DECLARATION,
        }
    )
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "BLOCKED"
    assert "undeclared-merge exemptions" in record["blocked_reason"]
    assert harness.services.serving["api"] == harness.origin.baseline


def test_reviewed_undeclared_merge_is_the_only_exemption() -> None:
    from scripts.release_operations import UNDECLARED_MERGES

    assert UNDECLARED_MERGES == {
        "8dc1d3542d03b3ae903c8747d4d379cc3b95cc8a": 451,
        "a9c607d6e4ccecf4264bf4051602c61fffa6cde7": 453,
        "e3108fb54177340a794864e9fe6b03c81d93a930": 449,
        # PR #473 merged without a declaration; #475 added this reviewed entry.
        "6f3269b3d3217f2f3e284e7fe26c4e6f14caaab1": 473,
        "81a14f9be952ec785e3e1a5b40c750e855991114": 632,
        # PR #731 declared a handler it introduced; its operation is adopted instead.
        "13df4f970f8cbc0b6ebdc8c3eacebccac5b11e90": 731,
        # GitHub revert of the undeployed PR #736; it adds no declaration.
        "638491ea71abf7bfbdd58841294eefffb8aa5e2c": 737,
        # Mother PR #813 added 21 declarations; its REQUIRED operations are adopted.
        "3e30a65e6bed37cabd03bf9803116cb014bef17c": 813,
        "5b6d463d0997c9c3ce36ea890afaa8444d9a2222": 1006,
        "95b6d1dd3f7143a049e333e2b153729e2f75ebba": 1036,
        "91dac7e1ebbd9112d3499a8c242a4d85b7973386": 1055,
        "4b1f26eb1220148e7dbc6acd6151f831834de50c": 1059,
        "bdc0c904e80368fcffb28f59a4c95b11e43e9c9d": 1066,
        "add066ab08f420c3611af66f6f4c74b7c06f3f21": 1072,
        "7302146b66372f5edda9d526d77c7be9824025b5": 1123,
        "c03dd81f05522ae5c6377d1796769c80069855b8": 1125,
    }


def test_every_merge_after_the_serving_release_has_a_declaration_or_exemption() -> None:
    """Issue #441: a merge with neither blocks every later release at MIGRATE."""
    from scripts import release_operations

    root = Path(__file__).resolve().parents[1]
    serving = "cd45c0fe4208de6bd623f601399355af37147522"

    def run(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()

    if subprocess.run(
        ["git", "-C", str(root), "cat-file", "-e", f"{serving}^{{commit}}"]
    ).returncode:
        pytest.skip("The serving release commit is unavailable in this clone.")
    # Merges only: the branch's own commits are covered by its PR's declaration.
    for sha in run("rev-list", "--first-parent", "--merges", f"{serving}..HEAD").split():
        if sha in release_operations.UNDECLARED_MERGES:
            continue
        for path in release_operations.changed_manifests(run, f"{sha}^1", sha):
            raw = run("show", f"{sha}:{path}")
            # Only declared operations name migrations; reading the tree for every
            # merge made this test grow with history (63 s at 359 merges).
            listed = json.loads(raw).get("operations") if raw.lstrip().startswith("{") else 1
            migrations = release_operations.git_migrations(run, sha) if listed else set()
            release_operations.parse_manifest(raw, migrations)


# -- environment validation ---------------------------------------------------------

CONTRACT = json.dumps(
    {
        "version": 1,
        "variables": {
            "DATABASE_URL": {
                "scope": "runtime",
                "requirement": "required",
                "services": ["api"],
                "format": "postgres_url",
                "secret": True,
            },
            "PITCH_API_TOKEN": {
                "scope": "runtime",
                "requirement": "conditional",
                "required_when": {"MATCHFORGE_PITCHAPI_ENABLED": "true"},
                "services": ["workers"],
                "secret": True,
            },
            "MATCHFORGE_PITCHAPI_ENABLED": {"scope": "runtime", "requirement": "optional"},
            "NEXT_PUBLIC_API_BASE_URL": {
                "scope": "build",
                "requirement": "required",
                "services": ["web"],
                "format": "http_url",
            },
        },
    }
)
SECRET = "postgresql://matchforge:do-not-display@127.0.0.1/football"


def configured(harness: Harness, **values: str) -> dict[str, str]:
    environment = {"DATABASE_URL": SECRET, "NEXT_PUBLIC_API_BASE_URL": "http://127.0.0.1:8080"}
    environment.update(values)
    harness.environment = environment
    return environment


def env_agent(harness: Harness) -> None:
    original = harness.agent

    def agent() -> Agent:
        built = original()
        built.read_environment = lambda: dict(harness.environment)
        return built

    harness.agent = agent  # type: ignore[method-assign]


def test_missing_build_variable_blocks_before_building_and_resumes_when_fixed(
    harness: Harness,
) -> None:
    env_agent(harness)
    environment = configured(harness)
    del environment["NEXT_PUBLIC_API_BASE_URL"]
    sha = harness.merge({"infrastructure/release/environment-contract.json": CONTRACT})
    for _ in range(3):
        harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "BLOCKED_ENVIRONMENT" and record["step"] == "PREPARE"
    assert record["environment"]["problems"] == [
        {
            "name": "NEXT_PUBLIC_API_BASE_URL",
            "scope": "build",
            "problem": "MISSING",
            "services": ["web"],
            "instruction": "Set NEXT_PUBLIC_API_BASE_URL.",
        }
    ]
    assert sha not in harness.builder.calls  # nothing built, migrated or restarted
    assert harness.state()["running"]["sha"] == harness.origin.baseline
    assert harness.services.serving["api"] == harness.origin.baseline
    ledger = (harness.config.state_dir / "ledger.jsonl").read_text()
    assert ledger.count('"ENVIRONMENT_BLOCKED"') == 1  # repeated checks are not re-logged
    assert record["gates"]["ci"] == "PASS" and record.get("outcome") is None

    environment["NEXT_PUBLIC_API_BASE_URL"] = "http://127.0.0.1:8080"
    state = harness.cycle()  # no new merge, PR or restart needed
    assert state["running"]["sha"] == sha
    assert harness.builder.build_envs[-1] == {"NEXT_PUBLIC_API_BASE_URL": "http://127.0.0.1:8080"}
    events = [e["event"] for e in harness.record(sha)["events"]]
    assert "ENVIRONMENT_READY" in events and events[-1] == "SUCCEEDED"
    assert SECRET not in (harness.config.state_dir / "state.json").read_text()
    assert SECRET not in ledger


def test_missing_runtime_variable_blocks_before_backup_and_migration(harness: Harness) -> None:
    env_agent(harness)
    environment = configured(harness, DATABASE_URL="")
    sha = harness.merge(
        {
            "infrastructure/release/environment-contract.json": CONTRACT,
            "infrastructure/migrations/202611200100_example.sql": ADDITIVE,
        }
    )
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "BLOCKED_ENVIRONMENT" and record["step"] == "ASSESS"
    assert record["environment"]["problems"][0]["problem"] == "EMPTY"
    assert harness.backups.created == [] and harness.database.migrations == []
    assert harness.services.serving["api"] == harness.origin.baseline
    environment["DATABASE_URL"] = "mysql://wrong"
    harness.cycle()
    assert harness.record(sha)["environment"]["problems"][0]["problem"] == "MALFORMED"
    assert "wrong" not in (harness.config.state_dir / "state.json").read_text()
    environment["DATABASE_URL"] = SECRET
    assert harness.cycle()["running"]["sha"] == sha
    assert harness.database.versions == [202611200100]


@pytest.mark.skipif(
    os.environ.get("MATCHFORGE_RELEASE_REAL_TESTS") != "1",
    reason="set MATCHFORGE_RELEASE_REAL_TESTS=1",
)
def test_configuration_repair_resumes_verified_backup_and_real_migration(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(__file__).resolve().parents[1]
    name = f"matchforge-release-config-test-{secrets.token_hex(4)}"
    password = secrets.token_hex(16)

    def docker(*args: str, check: bool = True) -> str:
        return subprocess.run(
            ["docker", *args], capture_output=True, text=True, check=check, timeout=120
        ).stdout.strip()

    try:
        docker(
            "run", "-d", "--rm", "--name", name, "-p", "127.0.0.1::5432",
            "-e", "POSTGRES_USER=matchforge", "-e", "POSTGRES_DB=football",
            "-e", f"POSTGRES_PASSWORD={password}", "postgres:18.6-bookworm",
        )  # fmt: skip
        port = docker("port", name, "5432/tcp").rsplit(":", 1)[1]
        dsn = f"postgresql://matchforge:{password}@127.0.0.1:{port}/football"
        psql = ("exec", name, "psql", "-h", "127.0.0.1", "-U", "matchforge", "-d", "football")
        for _ in range(60):
            if docker(*psql, "-Atc", "SELECT 1", check=False) == "1":
                break
            time.sleep(1)
        else:
            pytest.fail("The disposable configuration-repair database did not start.")
        docker(
            *psql,
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            "CREATE SCHEMA football; CREATE TABLE public.goose_db_version ("
            "id serial PRIMARY KEY, version_id bigint NOT NULL, is_applied boolean NOT NULL,"
            " tstamp timestamp DEFAULT now()); INSERT INTO public.goose_db_version "
            "(version_id, is_applied) VALUES (0, true);",
        )
        assert (root / ".tools/bin/goose").is_file(), "Install the pinned Goose binary."
        env = harness.config.runtime_env

        def write_runtime(database_url: str) -> None:
            env.write_text(
                f"DATABASE_URL={database_url}\nNEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:8080\n"
            )
            env.chmod(0o600)

        class DisposableDatabase(PostgresDatabase):
            def busy(self) -> bool:
                return False  # This isolated server has no application workers.

            def observe(self) -> dict[str, Any]:
                return harness.database.observe()

        new_agent = harness.agent

        def agent() -> Agent:
            instance = new_agent()
            instance.database = DisposableDatabase(load_environment(env), root / ".tools")
            return instance

        create = harness.backups.create

        def configuration_lost(
            record: dict[str, Any], requirement: str, **options: Any
        ) -> dict[str, Any]:
            point = create(record, requirement, **options)
            write_runtime("invalid")
            return point

        monkeypatch.setattr(harness, "agent", agent)
        monkeypatch.setattr(harness.backups, "create", configuration_lost)
        write_runtime(dsn)
        sha = harness.merge(
            {
                "infrastructure/release/environment-contract.json": CONTRACT,
                "infrastructure/migrations/202611200100_example.sql": ADDITIVE,
            }
        )
        before = list(harness.services.log)
        harness.cycle()
        blocked = harness.record(sha)
        assert blocked["state"] == "BLOCKED_ENVIRONMENT" and blocked["step"] == "MIGRATE"
        assert blocked["gates"]["backup"] == "PASS" and blocked["deployment_started_at"] is None
        assert harness.cycle()["running"]["sha"] == harness.origin.baseline
        assert harness.services.log == before
        assert docker(*psql, "-Atc", "SELECT to_regclass('football.example')") == ""

        write_runtime(dsn)
        assert harness.cycle()["running"]["release_id"] == blocked["release_id"]
        assert harness.cycle()["running"]["sha"] == sha
        record = harness.record(sha)
        assert record["backup_point"] == blocked["backup_point"]
        assert harness.backups.created == [(sha, "VERIFIED_CHECKSUM")]
        assert harness.services.log == before + [("restart", "api"), ("restart", "web")]
        assert docker(*psql, "-Atc", "SELECT to_regclass('football.example')") == "football.example"
        assert (
            docker(*psql, "-Atc", "SELECT count(*) FROM goose_db_version WHERE version_id <> 0")
            == "1"
        )
        ledger = (harness.config.state_dir / "ledger.jsonl").read_text()
        assert password not in ledger
        events = [event["event"] for event in record["events"]]
        assert events.count("ENVIRONMENT_BLOCKED") == events.count("MIGRATED") == 1
        assert events.index("BACKUP_VERIFIED") < events.index("ENVIRONMENT_BLOCKED")
        assert events.index("ENVIRONMENT_READY") < events.index("MIGRATED")
        assert events[-1] == "SUCCEEDED"
    finally:
        docker("rm", "-f", "--volumes", name, check=False)
    assert docker("ps", "-aq", "--filter", f"name={name}") == ""


def test_disabled_features_do_not_block_and_enabled_ones_need_their_credentials(
    harness: Harness,
) -> None:
    env_agent(harness)
    environment = configured(harness, MATCHFORGE_PITCHAPI_ENABLED="false")
    sha = harness.merge({"infrastructure/release/environment-contract.json": CONTRACT})
    assert harness.cycle()["running"]["sha"] == sha
    environment["MATCHFORGE_PITCHAPI_ENABLED"] = "true"
    blocked = harness.merge({"go/next.go": "package x\n"})
    harness.cycle()
    problem = harness.record(blocked)["environment"]["problems"][0]
    assert problem["name"] == "PITCH_API_TOKEN"
    assert "because MATCHFORGE_PITCHAPI_ENABLED=true" in problem["instruction"]
    environment["PITCH_API_TOKEN"] = "token"
    assert harness.cycle()["running"]["sha"] == blocked


def test_changed_build_configuration_rebuilds_the_unreleased_build(harness: Harness) -> None:
    env_agent(harness)
    environment = configured(harness)
    harness.backups.available = False  # hold the release after its build, before migrating
    sha = harness.merge(
        {
            "infrastructure/release/environment-contract.json": CONTRACT,
            "infrastructure/migrations/202611200100_example.sql": ADDITIVE,
        }
    )
    harness.cycle()
    assert harness.record(sha)["state"] == "BLOCKED" and harness.builder.calls.count(sha) == 1
    environment["NEXT_PUBLIC_API_BASE_URL"] = "https://matchforge.example"
    harness.backups.available = True
    harness.cycle()  # backup passes; the migrate step sees the new build value
    record = harness.record(sha)
    assert harness.builder.calls.count(sha) == 2
    assert (
        harness.builder.build_envs[-1]["NEXT_PUBLIC_API_BASE_URL"] == "https://matchforge.example"
    )
    events = [e["event"] for e in record["events"]]
    assert "REBUILD_REQUIRED" in events and "BUILD_CONFIGURATION_CHANGED" in events
    assert record["state"] == "SUCCEEDED" and harness.state()["running"]["sha"] == sha
    assert list((harness.config.releases_root / ".superseded").iterdir())
    prepared = json.loads((harness.config.releases_root / sha / ".build/prepared.json").read_text())
    assert prepared["build_environment"]["variables"] == ["NEXT_PUBLIC_API_BASE_URL"]


def test_unreadable_runtime_environment_blocks_without_stopping_anything(
    harness: Harness,
) -> None:
    env_agent(harness)
    configured(harness)

    def unreadable() -> dict[str, str]:
        raise ValueError("runtime.env must be an absolute, owner-only regular file.")

    sha = harness.merge({"infrastructure/release/environment-contract.json": CONTRACT})
    original = harness.agent

    def agent() -> Agent:
        built = original()
        built.read_environment = unreadable
        return built

    harness.agent = agent  # type: ignore[method-assign]
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "BLOCKED_ENVIRONMENT"
    assert "owner-only (mode 600)" in record["blocked_reason"]
    assert ("stop", "api") not in harness.services.log


def declared_migration(effect: str, sql: str, **extra: object) -> str:
    header = {"effect": effect, "previous_build_compatible": True, "reason": "Reviewed.", **extra}
    declaration = f"-- matchforge-release: {json.dumps(header)}\n"
    return f"{declaration}-- +goose Up\n{sql}\n-- +goose Down\nSELECT 1;\n"


TRIGGER = (
    "CREATE OR REPLACE TRIGGER t AFTER INSERT OR UPDATE OR DELETE ON football.example"
    " FOR EACH ROW EXECUTE FUNCTION football.f();"
)


@pytest.mark.parametrize(
    ("effect", "sql", "extra", "requirement"),
    [
        ("BEHAVIOR_CHANGE", TRIGGER, {}, "VERIFIED_CHECKSUM"),
        ("DATA_MUTATION", TRIGGER, {}, "VERIFIED_RESTORE"),  # over-declaring adds protection
        (
            "DATA_MUTATION",
            "UPDATE football.example SET id = 1 WHERE id = 0;",
            {},
            "VERIFIED_RESTORE",
        ),
        ("DESTRUCTIVE", "DROP TABLE football.example;", {"irreversible": True}, "VERIFIED_RESTORE"),
    ],
)
def test_each_effect_takes_its_backup_before_migrating(
    harness: Harness, effect: str, sql: str, extra: dict[str, object], requirement: str
) -> None:
    path = "infrastructure/migrations/202611200100_example.sql"
    sha = harness.merge({path: declared_migration(effect, sql, **extra)})
    assert harness.cycle()["running"]["sha"] == sha
    assert harness.backups.created == [(sha, requirement)]
    assert harness.record(sha)["migration_analysis"]["202611200100"]["detected_effect"] in {
        "BEHAVIOR_CHANGE",
        "DATA_MUTATION",
        "DESTRUCTIVE",
    }


@pytest.mark.parametrize(
    ("effect", "sql"),
    [
        # A trigger declaration that also hides an executed update.
        ("BEHAVIOR_CHANGE", TRIGGER + "\nUPDATE football.example SET id = 1;"),
        # Uncertain code: a function call and an anonymous block.
        ("BEHAVIOR_CHANGE", "SELECT football.backfill();"),
        ("ADDITIVE_MIGRATION", "DO $$ BEGIN PERFORM 1; END $$;"),
        # Data removal declared as an ordinary mutation.
        ("DATA_MUTATION", "ALTER TABLE football.example DROP COLUMN id;"),
    ],
)
def test_understated_or_uncertain_sql_never_reaches_backup_or_migration(
    harness: Harness, effect: str, sql: str
) -> None:
    sha = harness.merge(
        {"infrastructure/migrations/202611200100_example.sql": declared_migration(effect, sql)}
    )
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "FAILED" and "understates" in record["outcome"]
    assert harness.backups.created == [] and harness.database.migrations == []
    assert harness.state()["running"]["sha"] == harness.origin.baseline


def test_active_operation_checkpoint_does_not_delay_compatible_deployment(harness: Harness) -> None:
    """Real Git cutovers and real cross-process file locks, with disposable service fakes."""
    import threading

    from scripts.release_agent import iso, resource_lock
    from scripts.release_operation_worker import Worker
    from scripts.release_operations import DECLARATIONS

    operation = {
        "id": "verify-history",
        "handler": "verify-migration-ledger@1",
        "classification": "AUTOMATIC",
        "purpose": "Verify history migration after cutover.",
        "environment": "operating",
        "database": "football",
        "migrations": ["20261117000100"],
        "depends_on": [],
    }

    def declaration(name: str, entries: list[dict[str, Any]]) -> dict[str, str]:
        return {
            f"{DECLARATIONS}/{name}.json": json.dumps(
                {
                    "version": 1,
                    "classification": "REQUIRED" if entries else "NONE",
                    "operations": entries,
                }
            )
        }

    first = harness.merge(
        {
            # Later releases keep registering the open operation's handler.
            "scripts/release_operations.py": '# enables operations "verify-migration-ledger@1"\n',
            "infrastructure/migrations/20261117000100_example.sql": ADDITIVE,
        }
        | declaration("first", [operation])
    )
    harness.cycle()
    assert harness.record(first)["rollout_state"] == "SERVICE_DEPLOYED"
    acquired = threading.Event()
    checkpoint = threading.Event()

    def batch() -> None:
        with resource_lock(harness.config.state_dir, "operating-operation") as locked:
            assert locked
            Worker(harness.agent(), {}).save(operation["id"], {"status": "RUNNING"})
            acquired.set()
            assert checkpoint.wait(20)
        Worker(harness.agent(), {}).save(
            operation["id"],
            {
                "status": "COMPLETED",
                "completed_at": iso(harness.now),
            },
        )

    worker = threading.Thread(target=batch)
    worker.start()
    try:
        assert acquired.wait(10)
        newer = harness.merge(
            {"web/app/page.tsx": "export default null\n"} | declaration("web", [])
        )
        assert harness.cycle()["running"]["sha"] == newer
        assert worker.is_alive()
        assert harness.record(first)["rollout_state"] == "SERVICE_DEPLOYED"
        assert harness.record(newer)["rollout_state"] == "ROLLOUT_COMPLETE"
        migration = harness.merge(
            {
                "infrastructure/migrations/20261117000200_example.sql": ADDITIVE,
            }
            | declaration("migration", [])
        )
        harness.cycle()
        assert harness.record(migration)["blocked_reason"] == "Waiting for an operation checkpoint."
        assert harness.state()["running"]["sha"] == newer
    finally:
        checkpoint.set()
        worker.join(20)
    assert not worker.is_alive()
    harness.cycle()
    assert harness.state()["running"]["sha"] == migration
    assert "fence_waiting_since" not in harness.record(migration)
    assert "OPERATION_FENCE_ACQUIRED" in (harness.config.state_dir / "ledger.jsonl").read_text()
    assert harness.record(first)["rollout_state"] == "ROLLOUT_COMPLETE"
    assert harness.state()["operations"][operation["id"]]["merge_sha"] == first


def test_the_conflict_is_judged_again_when_operations_change(harness: Harness) -> None:
    agent = harness.agent()
    soccerway = "python/football/src/football/product/soccerway_recovery.py"
    record: dict[str, Any] = {"operation_paths": [soccerway], "operation_conflict": True}
    backfill = {"id": "contextual", "handler": "external-contextual-backfill@1"}
    agent.state = {"operations": {"contextual": backfill}, "operation_progress": {}}
    agent.refresh_conflict(record)
    assert record["operation_conflict"]  # the backfill is open and claims python/football/
    agent.state["operation_progress"] = {"contextual": {"status": "COMPLETED"}}
    agent.refresh_conflict(record)
    assert not record["operation_conflict"]  # settled after assessment: no longer waits
    record["added_migrations"] = [20261207000000]
    agent.refresh_conflict(record)
    assert record["operation_conflict"]  # migrations always fence


def test_a_fenced_release_is_saved_as_waiting_before_it_polls(harness: Harness) -> None:
    """The worker reads the waiting release from the state file while the agent polls."""
    import contextlib

    from scripts import release_agent
    from scripts.release_agent import resource_lock
    from scripts.release_operation_worker import Worker

    agent = harness.agent()
    agent.state = {"schema_version": 3, "running": None, "releases": []}
    record = {
        "sha": "c" * 40,
        "state": "MIGRATING",
        "step": "MIGRATE",
        "kind": "MERGE",
        "operation_conflict": True,
    }
    agent.state["releases"].append(record)
    seen: list[bool] = []

    def poll(_: float) -> None:
        saved = agent.load()["releases"][0]
        seen.append(Worker.defer_to_cutover(agent.load()) and saved["state"] == "BLOCKED")

    agent.sleep = poll
    agent.retry_action = lambda _record: {}  # type: ignore[method-assign]
    with resource_lock(harness.config.state_dir, "operating-operation") as held:
        assert held
        with contextlib.ExitStack() as resources:
            assert not agent.wait_for_fence(record, resources)
    assert seen and all(seen)
    assert len(seen) == release_agent.FENCE_WAIT_SECONDS
    assert "fence_waiting_since" in record
    with contextlib.ExitStack() as resources:
        assert agent.wait_for_fence(record, resources)


def test_backup_gate_records_each_measured_phase(harness: Harness) -> None:
    """Issue #465: a long gate shows its phase and phase times, never an estimate."""
    harness.backups.phases = ["CLEANUP", "DUMP_AND_UPLOAD", "CHECKSUM_READ", "RETENTION"]
    seen: list[dict[str, Any]] = []

    def advance(phase: str) -> None:
        # The open phase is saved for services-status and Admin while it runs.
        record = next(r for r in harness.state()["releases"] if r["state"] == "BACKING_UP")
        seen.append(record["backup_progress"])
        spent = {"DUMP_AND_UPLOAD": 300, "CHECKSUM_READ": 90}.get(phase, 5)
        harness.now += timedelta(seconds=spent)

    harness.backups.on_phase = advance
    path = "infrastructure/migrations/202611200100_example.sql"
    sha = harness.merge({path: declared_migration("BEHAVIOR_CHANGE", TRIGGER)})
    harness.cycle()
    assert [s["phase"] for s in seen] == harness.backups.phases
    assert seen[1]["completed"] == [{"phase": "CLEANUP", "seconds": 5.0}]
    progress = harness.record(sha)["backup_progress"]
    assert progress["phase"] is None and progress["finished_at"]
    assert progress["completed"] == [
        {"phase": "CLEANUP", "seconds": 5.0},
        {"phase": "DUMP_AND_UPLOAD", "seconds": 300.0},
        {"phase": "CHECKSUM_READ", "seconds": 90.0},
        {"phase": "RETENTION", "seconds": 5.0},
    ]
    assert "backup_progress_interrupted" not in harness.record(sha)


def test_interrupted_backup_phase_is_kept_beside_the_retry(harness: Harness) -> None:
    harness.backups.phases = ["CLEANUP", "DUMP_AND_UPLOAD"]
    failures = iter([True, False, False])

    def fail_once(phase: str) -> None:
        if phase == "DUMP_AND_UPLOAD" and next(failures):
            raise Retry("The release database dump or encrypted upload failed.")

    harness.backups.on_phase = fail_once
    path = "infrastructure/migrations/202611200100_example.sql"
    sha = harness.merge({path: declared_migration("BEHAVIOR_CHANGE", TRIGGER)})
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "BACKING_UP" and record["next_attempt_at"]
    assert record["backup_progress"]["phase"] == "DUMP_AND_UPLOAD"
    harness.now += timedelta(seconds=harness.config.retry_seconds)
    assert harness.cycle()["running"]["sha"] == sha
    record = harness.record(sha)
    assert record["backup_progress_interrupted"]["phase"] == "DUMP_AND_UPLOAD"
    assert record["backup_progress"]["finished_at"]


def test_code_only_release_never_opens_the_backup_gate(harness: Harness) -> None:
    harness.backups.phases = ["CLEANUP"]
    sha = harness.merge({"web/components/example.tsx": "export const example = 1;\n"})
    assert harness.cycle()["running"]["sha"] == sha
    record = harness.record(sha)
    assert harness.backups.created == []
    assert record["gates"]["backup"] == "NOT_REQUIRED"
    assert "backup_progress" not in record


def test_script_builder_passes_the_build_fingerprint_to_the_web_cache(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, str] = {}

    class Finished:
        def __init__(self, *_: object, env: dict[str, str], **__: object) -> None:
            seen.update(env)

        def __enter__(self) -> Finished:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def wait(self, timeout: float) -> int:
            return 0

    monkeypatch.setattr(subprocess, "Popen", Finished)
    builder = ScriptBuilder(harness.config, harness.config.state_dir / "mirror.git")
    log = harness.config.state_dir / "build.log"
    builder.prepare("a" * 40, log, {"NEXT_PUBLIC_EXAMPLE": "one"})
    assert seen["MATCHFORGE_BUILD_FINGERPRINT"] == fingerprint({"NEXT_PUBLIC_EXAMPLE": "one"})
    assert seen["NEXT_PUBLIC_EXAMPLE"] == "one"


def test_partial_migration_failure_does_not_block_the_forward_fix(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Goose commits each file: the first compatible migration stays applied when the
    # second fails, and the previous build keeps serving on the expanded schema.
    failing = harness.merge(
        {
            "infrastructure/migrations/202611200100_first.sql": ADDITIVE,
            "infrastructure/migrations/202611200200_second.sql": ADDITIVE,
        }
    )
    migrate = harness.database.migrate

    def fail_after_first(release: Path) -> None:
        from scripts.release_agent import Fail

        harness.database.versions.append(202611200100)
        raise Fail("Migration failed: ERROR: injected failure in the second file")

    monkeypatch.setattr(harness.database, "migrate", fail_after_first)
    assert harness.cycle()["running"]["sha"] == harness.origin.baseline
    assert harness.record(failing)["state"] == "FAILED"
    monkeypatch.setattr(harness.database, "migrate", migrate)
    fixed = harness.merge({"infrastructure/migrations/202611200300_fix.sql": ADDITIVE})
    assert harness.cycle()["running"]["sha"] == fixed
    assert harness.database.applied() == [202611200100, 202611200200, 202611200300]


def test_slow_migration_rehearsal_blocks_with_the_api_serving(harness: Harness) -> None:
    sha = harness.merge({"infrastructure/migrations/202611200100_slow.sql": ADDITIVE})
    harness.backups.migration_rehearsal = {
        "status": "TIMEOUT",
        "total_seconds": 300.0,
        "migrations": [{"version": 202611200100, "status": "TIMEOUT", "seconds": 300.0}],
    }
    harness.cycle()
    record = harness.record(sha)
    assert harness.backups.rehearsed == ["202611200100_slow.sql"]
    assert record["state"] == "BLOCKED"
    assert record["gates"]["migration"] == "BLOCKED"
    assert "Migration rehearsal" in record["blocked_reason"]
    assert harness.database.versions == []
    assert harness.services.serving["api"]


def test_fast_migration_rehearsal_releases(harness: Harness) -> None:
    sha = harness.merge({"infrastructure/migrations/202611200100_fast.sql": ADDITIVE})
    harness.backups.migration_rehearsal = {
        "status": "PASS",
        "total_seconds": 12.0,
        "migrations": [{"version": 202611200100, "status": "PASS", "seconds": 12.0}],
    }
    assert harness.cycle()["running"]["sha"] == sha


def test_statement_timeout_joins_existing_connection_options() -> None:
    from psycopg.conninfo import conninfo_to_dict

    from scripts.release_agent import goose_up_sql, with_statement_timeout

    url = "postgresql://m:p@127.0.0.1:5432/football?options=-c%20role%3Dmatchforge_owner"
    params = conninfo_to_dict(with_statement_timeout(url, 900))
    assert params["options"] == "-c role=matchforge_owner -c statement_timeout=900000"
    assert params["dbname"] == "football" and params["user"] == "m"
    assert goose_up_sql("-- +goose Up\nSELECT 1;\n-- +goose Down\nSELECT 2;\n") == (
        "-- +goose Up\nSELECT 1;\n"
    )


def test_paused_agent_stacks_verified_merges_until_resume(harness: Harness) -> None:
    pause = harness.config.state_dir / DEPLOYMENT_PAUSE
    pause.touch()
    builds_before_pause = list(harness.builder.calls)
    first = harness.merge({"go/first.go": "package x\n"})
    assert harness.cycle()["agent"]["deployment_pause_supported"] is True
    latest = harness.merge({"go/second.go": "package x\n"})
    state = harness.cycle()
    assert state["agent"]["target_sha"] == latest
    assert state["running"]["sha"] == harness.origin.baseline
    assert harness.builder.calls == builds_before_pause
    for sha in (first, latest):
        assert harness.record(sha)["merge_pr_verified"] is True
        assert harness.record(sha)["deployment_started_at"] is None

    pause.unlink()
    assert harness.cycle()["running"]["sha"] == latest
    assert harness.record(first)["state"] == "SUPERSEDED"
    assert [merge["sha"] for merge in harness.record(latest)["included_merges"]] == [first, latest]


@pytest.mark.parametrize("step", ["DEPLOY", "MIGRATE"])
def test_pause_during_target_recheck_prevents_cutover(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    pause = harness.config.state_dir / DEPLOYMENT_PAUSE
    candidate = harness.merge(
        {"infrastructure/migrations/202611200100_example.sql": INCOMPATIBLE}
        if step == "MIGRATE"
        else None
    )
    refresh = Agent.refresh_target

    def pause_after_refresh(
        agent: Agent, record: dict[str, Any], *, deploy_prepared: bool = False
    ) -> list[dict[str, Any]]:
        prefix = refresh(agent, record, deploy_prepared=deploy_prepared)
        if record["step"] == step:
            pause.touch()
        return prefix

    monkeypatch.setattr(Agent, "refresh_target", pause_after_refresh)
    harness.services.log.clear()
    assert harness.cycle()["running"]["sha"] == harness.origin.baseline
    assert harness.record(candidate)["deployment_started_at"] is None
    assert harness.services.log == []
    assert harness.database.migrations == []
    pause.unlink()
    monkeypatch.setattr(Agent, "refresh_target", refresh)
    assert harness.cycle()["running"]["sha"] == candidate
    assert harness.builder.calls.count(candidate) == 1


def test_a_mother_pr_merge_registers_every_child_declaration(harness: Harness) -> None:
    """An integration branch merged into main carries one declaration per child PR."""
    from scripts.release_operations import DECLARATIONS

    operation = {
        "id": "verify-child-migration",
        "handler": "verify-migration-ledger@1",
        "classification": "AUTOMATIC",
        "purpose": "Verify the child PR's migration after cutover.",
        "environment": "operating",
        "database": "football",
        "migrations": ["20261117000100"],
        "depends_on": [],
    }
    required = {"version": 1, "classification": "REQUIRED", "operations": [operation]}
    sha = harness.merge(
        {
            "scripts/release_operations.py": '# enables operations "verify-migration-ledger@1"\n',
            "infrastructure/migrations/20261117000100_example.sql": ADDITIVE,
            f"{DECLARATIONS}/child-none.json": NONE_DECLARATION,
            f"{DECLARATIONS}/child-migration.json": json.dumps(required),
        }
    )
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] != "BLOCKED", record.get("blocked_reason")
    assert record["operation_ids"] == [operation["id"]]


def test_mother_pr_exemption_deploys_ignores_none_and_defers_outstanding_operations(
    harness: Harness,
) -> None:
    from scripts.release_operations import DECLARATIONS

    drain_op = {
        "id": "soccerway-remediation-drain-1018",
        "handler": "result-recovery-drain@1",
        "classification": "AUTOMATIC",
        "purpose": "Execute retrospective Soccerway result recovery drain.",
        "environment": "operating",
        "database": "football",
        "migrations": ["20261122160000"],
        "depends_on": [],
        "issues": [1018],
    }
    required = {"version": 1, "classification": "REQUIRED", "operations": [drain_op]}
    files: dict[str, str] = {
        "scripts/release_operations.py": '# enables operations "result-recovery-drain@1"\n',
        "infrastructure/migrations/20261122160000_recovery.sql": ADDITIVE,
        f"{DECLARATIONS}/soccerway-remediation-drain-1018.json": json.dumps(required),
    }
    for index in range(1, 10):
        files[f"{DECLARATIONS}/soccerway-child-pr{index}-1018.json"] = NONE_DECLARATION

    sha = harness.merge(files)
    # Mark the merged PR with mother-pr metadata (like PR #1019).
    harness.github.pull_overrides[sha] = {
        "head_ref": "integration/1018-soccerway-integrity-perf-coverage",
        "labels": ["mother-pr"],
        "body": "Integration branch for task #1018. Child PRs merge here.",
    }

    state = harness.cycle()
    record = harness.record(sha)
    assert state["running"]["sha"] == sha
    assert record["state"] == "SUCCEEDED"
    assert record["operation_ids"] == ["soccerway-remediation-drain-1018"]
    exemption = record["mother_pr_exemption"]
    assert exemption["applied"] is True
    assert exemption["manifests_inspected"] == 10
    assert exemption["ignored_none_manifests"] == 9
    assert [op["id"] for op in exemption["deferred_operations"]] == [
        "soccerway-remediation-drain-1018"
    ]
    assert "soccerway-remediation-drain-1018" in state["operation_activation"]
    assert (harness.config.state_dir / "operation-wake").exists()


def test_mother_pr_malformed_declaration_blocks_with_safeguard_details(harness: Harness) -> None:
    from scripts.release_operations import DECLARATIONS

    sha = harness.merge(
        {
            "scripts/release_operations.py": '# enables operations "result-recovery-drain@1"\n',
            f"{DECLARATIONS}/bad-child.json": "{malformed",
        }
    )
    harness.github.pull_overrides[sha] = {
        "head_ref": "integration/999-bad",
        "labels": ["mother-pr"],
    }

    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "BLOCKED"
    exemption = record["mother_pr_exemption"]
    assert exemption["applied"] is False
    assert exemption["blockers"][0]["code"] == "MALFORMED_DECLARATION"


def test_mother_pr_exemption_in_earlier_merge_does_not_crash_on_non_mother_target(
    harness: Harness,
) -> None:
    from scripts.release_operations import DECLARATIONS

    mother_sha = harness.merge(
        {
            "scripts/release_operations.py": '# enables operations "result-recovery-drain@1"\n',
            f"{DECLARATIONS}/mother-child-1.json": NONE_DECLARATION,
        }
    )
    harness.github.pull_overrides[mother_sha] = {
        "head_ref": "integration/1059-mother",
        "labels": ["mother-pr"],
    }
    followup_sha = harness.merge({f"{DECLARATIONS}/followup-none.json": NONE_DECLARATION})

    state = harness.cycle()
    record = harness.record(followup_sha)
    assert state["running"]["sha"] == followup_sha
    assert record["state"] == "SUCCEEDED"
    assert record["mother_pr_exemption"]["applied"] is True
    assert harness.record(mother_sha)["mother_pr_exemption"]["applied"] is True
    assert any(event["event"] == "MOTHER_PR_EXEMPTION_APPLIED" for event in record["events"])


def test_release_impact_classifies_docs_single_component_and_fallback() -> None:
    from scripts.release_impact import analyze_impact

    docs = analyze_impact(["docs/operations/rollback-policy.md", "README.md"])
    assert docs["docs_only"] is True
    assert docs["services_to_restart"] == []
    assert set(docs["reusable_artifacts"]) == {"python_env", "go_bins", "web_build", "web_deps"}

    py_only = analyze_impact(["python/football/src/football/product/cli.py"])
    assert py_only["docs_only"] is False
    assert py_only["affected_components"] == ["python_code"]
    assert py_only["services_to_restart"] == ["api"]
    assert (
        "go_bins" in py_only["reusable_artifacts"] and "web_build" in py_only["reusable_artifacts"]
    )

    unknown = analyze_impact(["some/unexpected/file.bin"])
    assert unknown["fallback_full_build"] is True
    assert set(unknown["services_to_restart"]) == {"api", "web"}


def test_docs_only_release_skips_service_restarts_and_records_performance_summary(
    harness: Harness,
) -> None:
    harness.services.log.clear()
    sha = harness.merge({"docs/guide.md": "# Guide\n"})
    state = harness.cycle()
    record = harness.record(sha)
    assert state["running"]["sha"] == sha
    assert record["deployment_impact"]["docs_only"] is True
    assert record["restarted_services"] == []
    assert set(record["kept_services"]) == {"api", "web"}
    assert harness.services.log == []
    assert record["performance_summary"]["backup_wait_seconds"] == 0.0


def test_operations_accept_only_the_recorded_version_of_a_kept_service(harness: Harness) -> None:
    # 12 December 2026: an API-only release kept web, and every operation then waited
    # for web to report a commit it was never restarted onto.
    agent = harness.agent()
    first = harness.merge({"python/football/src/football/product/cli.py": "VALUE = 1\n"})
    harness.cycle()
    second = harness.merge({"python/football/src/football/product/cli.py": "VALUE = 2\n"})
    running = harness.cycle()["running"]
    assert running["sha"] == second
    assert harness.record(second)["kept_services"] == ["web"]
    kept = harness.services.serving["web"]
    assert kept not in {first, second}
    assert running["services"]["api"]["sha"] == second
    assert running["services"]["web"]["sha"] == kept

    assert agent.probe_all(second, running["release_id"]) is None
    assert agent.probe_running(running) is not None

    harness.services.serving["web"] = first
    assert agent.probe_running(running) is None
    harness.services.serving["web"] = None
    assert agent.probe_running(running) is None
    # The kept service may restart later, onto the serving release.
    harness.services.restart("web")
    assert harness.services.serving["web"] == second
    assert agent.probe_running(running) is not None
    # A state written before versions were recorded still needs an exact match.
    harness.services.serving["web"] = kept
    assert agent.probe_running({k: v for k, v in running.items() if k != "services"}) is None


def test_low_risk_migration_reuses_fresh_routine_point_and_escalates_when_stale(
    harness: Harness,
) -> None:
    harness.backups.recent = {
        "snapshot_id": "a" * 64,
        "captured_at": "2026-11-17T08:00:00Z",
        "verified_at": "2026-11-17T08:05:00Z",
    }
    harness.backups.recent_verified_point = lambda **_: harness.backups.recent  # type: ignore[attr-defined]
    sha1 = harness.merge({"infrastructure/migrations/20261210010000_add_col.sql": ADDITIVE})
    assert harness.cycle()["running"]["sha"] == sha1
    rec1 = harness.record(sha1)
    assert rec1["backup_decision"]["risk_level"] == "LOW"
    assert rec1["backup_decision"]["method"] == "ROUTINE_PROTECTION_VERIFIED"
    assert rec1["backup_decision"]["escalated"] is False
    assert harness.backups.created == []

    harness.backups.recent_verified_point = lambda **_: None  # type: ignore[attr-defined]
    sha2 = harness.merge({"infrastructure/migrations/20261210010001_add_col2.sql": ADDITIVE})
    assert harness.cycle()["running"]["sha"] == sha2
    rec2 = harness.record(sha2)
    assert rec2["backup_decision"]["escalated"] is True
    assert rec2["backup_decision"]["method"] == "FULL_VERIFIED_CHECKSUM"
    assert harness.backups.created == [(sha2, "VERIFIED_CHECKSUM")]


def test_moderate_risk_uses_targeted_backup_or_recent_point_and_high_risk_requires_restore(
    harness: Harness,
) -> None:
    targeted_calls: list[tuple[str, list[str]]] = []

    def fake_targeted(
        record: dict[str, Any], tables: list[str], progress: Any = None
    ) -> dict[str, Any]:
        targeted_calls.append((record["sha"], list(tables)))
        return {
            "destination": "internal-ssd",
            "snapshot_id": "b" * 64,
            "scope": "TARGETED_TABLES",
            "target_tables": tables,
        }

    harness.backups.create_targeted = fake_targeted  # type: ignore[attr-defined]
    harness.backups.recent_verified_point = lambda **_: None  # type: ignore[attr-defined]

    mod_sql = declared_migration(
        "DATA_MUTATION",
        "UPDATE football.fixtures SET status = 'FT' WHERE id = 1;",
    )
    sha1 = harness.merge({"infrastructure/migrations/20261210020000_fix_status.sql": mod_sql})
    assert harness.cycle()["running"]["sha"] == sha1
    rec1 = harness.record(sha1)
    assert rec1["backup_decision"]["risk_level"] == "MODERATE"
    assert rec1["backup_decision"]["method"] == "TARGETED_TABLE_BACKUP"
    assert targeted_calls == [(sha1, ["football.fixtures"])]
    assert harness.backups.created == []

    high_sql = declared_migration(
        "DESTRUCTIVE",
        "DROP TABLE football.obsolete_cache;",
        irreversible=True,
    )
    sha2 = harness.merge({"infrastructure/migrations/20261210020001_drop_cache.sql": high_sql})
    assert harness.cycle()["running"]["sha"] == sha2
    rec2 = harness.record(sha2)
    assert rec2["backup_decision"]["risk_level"] == "HIGH"
    assert harness.backups.created == [(sha2, "VERIFIED_RESTORE")]


@pytest.mark.parametrize(
    "body",
    [
        "SELECT football.refresh_all();",
        "CREATE TRIGGER t AFTER UPDATE OF n ON football.a FOR EACH ROW"
        " EXECUTE FUNCTION football.f();\nUPDATE football.a SET n = 1;",
    ],
)
def test_unknown_write_targets_need_a_full_backup(harness: Harness, body: str) -> None:
    def refuse(*_: Any, **__: Any) -> dict[str, Any]:
        raise AssertionError("a targeted backup could miss rows")

    harness.backups.create_targeted = refuse  # type: ignore[attr-defined]
    sql = declared_migration("DATA_MUTATION", body)
    sha = harness.merge({"infrastructure/migrations/20261210020000_refresh.sql": sql})
    assert harness.cycle()["running"]["sha"] == sha
    assert harness.record(sha)["backup_decision"]["method"] == "FULL_VERIFIED_RESTORE"
    assert harness.backups.created == [(sha, "VERIFIED_RESTORE")]


def test_targets_the_database_cannot_confirm_escalate_to_a_full_backup(harness: Harness) -> None:
    from scripts.release_agent import IncompleteTargets

    def refuse(*_: Any, **__: Any) -> dict[str, Any]:
        raise IncompleteTargets("Not existing tables: football.a.")

    harness.backups.create_targeted = refuse  # type: ignore[attr-defined]
    sql = declared_migration("DATA_MUTATION", "UPDATE football.a SET n = 1;")
    sha = harness.merge({"infrastructure/migrations/20261210020000_fix.sql": sql})
    assert harness.cycle()["running"]["sha"] == sha
    decision = harness.record(sha)["backup_decision"]
    assert decision["escalated"] and "football.a" in decision["escalation_reason"]
    assert decision["method"] == "FULL_VERIFIED_RESTORE"
    assert harness.backups.created == [(sha, "VERIFIED_RESTORE")]


def test_a_failed_targeted_rehearsal_escalates_and_a_failed_full_backup_blocks(
    harness: Harness,
) -> None:
    from scripts.release_agent import IncompleteTargets

    def rehearsal_fails(*_: Any, **__: Any) -> dict[str, Any]:
        raise IncompleteTargets(
            "The targeted backup did not pass its restore rehearsal: Restored rows differ."
        )

    harness.backups.create_targeted = rehearsal_fails  # type: ignore[attr-defined]
    harness.backups.recent_verified_point = lambda **_: None  # type: ignore[attr-defined]
    harness.backups.available = False
    sql = declared_migration("DATA_MUTATION", "UPDATE football.fixtures SET status = 'FT';")
    sha = harness.merge({"infrastructure/migrations/20261210020000_fix.sql": sql})
    harness.cycle()
    record = harness.record(sha)
    decision = record["backup_decision"]
    assert decision["escalated"] and "restore rehearsal" in decision["escalation_reason"]
    assert record["state"] == "BLOCKED" and record["gates"]["backup"] == "BLOCKED"
    assert harness.database.versions == [] and harness.state()["running"]["sha"] != sha
    assert harness.backups.created == []


def test_an_analysis_from_an_older_agent_cannot_select_a_targeted_backup() -> None:
    decision = Agent.classify_backup_decision(
        {
            "added_migrations": [1],
            "migration_effects": {
                "1": {"effect": "DATA_MUTATION", "previous_build_compatible": True}
            },
            "migration_analysis": {"1": {"target_tables": ["of", "on"]}},
        }
    )
    assert decision["method"] == "FULL_VERIFIED_RESTORE"


def test_recovered_stage_is_recorded_after_retry_and_operation_backup_defers_to_release(
    harness: Harness, tmp_path: Path
) -> None:
    from scripts.release_operation_worker import BACKUP_LOCK_BUSY, operation_backup

    sha = harness.merge({"go/api/retry.go": "package retry\n"})
    harness.builder.failures[sha] = 1
    harness.cycle()
    assert harness.record(sha)["attempts"] == 1
    harness.now += timedelta(minutes=5)
    assert harness.cycle()["running"]["sha"] == sha
    assert "PREPARE" in harness.record(sha)["performance_summary"]["recovered_stages"]

    # When a release is active in state.json, operation_backup yields immediately.
    harness.merge({"go/api/active.go": "package active\n"})
    state = harness.state()
    state["agent"]["activity"] = "WORKING"
    write_private(harness.config.state_dir / "state.json", state)
    assert operation_backup(harness.config, "op-1", tmp_path / "receipt.json") == BACKUP_LOCK_BUSY


def test_exemptable_block_publishes_action_and_local_exemption_unblocks_release(
    harness: Harness,
) -> None:
    undeclared = harness.merge({"scripts/release_operations.py": "# enables operations\n"})
    harness.cycle()
    blocked = harness.record(undeclared)
    assert blocked["state"] == "BLOCKED"
    action = blocked["exemption_action"]
    assert action["code"] == "MISSING_OPERATION_DECLARATION"
    assert action["merge_sha"] == undeclared
    assert action["pull_request"] == blocked["pull_request"]["number"]
    assert len(action["token"]) == 32

    # Token remains stable across repeated blocked cycles for the same blocker.
    harness.cycle()
    assert harness.record(undeclared)["exemption_action"]["token"] == action["token"]

    # Record an owner-approved exemption file, as the Go API does.
    exemption_dir = harness.config.state_dir / "undeclared-exemptions"
    exemption_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private(
        exemption_dir / f"{undeclared}.json",
        {
            "sha": undeclared,
            "pull_request": blocked["pull_request"]["number"],
            "code": "MISSING_OPERATION_DECLARATION",
            "reason": "Frontend-only cleanup; no post-deployment operation.",
            "release_id": blocked["release_id"],
            "token": action["token"],
            "exempted_by": "admin-owner",
            "exempted_at": "2026-12-10T10:00:00Z",
        },
    )

    state = harness.cycle()
    assert state["running"]["sha"] == undeclared
    succeeded = harness.record(undeclared)
    assert succeeded["state"] == "SUCCEEDED"
    assert "exemption_action" not in succeeded
    assert len(succeeded["undeclared_exemptions"]) == 1
    assert succeeded["undeclared_exemptions"][0]["sha"] == undeclared
    assert any(event["event"] == "UNDECLARED_MERGE_EXEMPTED" for event in succeeded["events"])


def test_non_exemptable_block_does_not_publish_exemption_action(harness: Harness) -> None:
    from scripts.release_agent import Block

    def blocked_backup(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise Block("No backup destination.")

    harness.backups.create = blocked_backup  # type: ignore[method-assign]
    sha = harness.merge(
        {
            "infrastructure/migrations/202611200100_example.sql": declared_migration(
                "BEHAVIOR_CHANGE", "SELECT 1;"
            )
        }
    )
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "BLOCKED"
    assert "exemption_action" not in record


def test_maintain_artifacts_prunes_unreferenced_and_preserves_rollback(harness: Harness) -> None:
    from scripts.release_agent import point_symlink

    agent = harness.agent()
    agent.state = agent.load()
    releases_root = harness.config.releases_root
    artifacts_root = releases_root / ".artifacts"
    deps_root = artifacts_root / "web-deps"
    build_root = artifacts_root / "web-build"
    pyenv_root = artifacts_root / "python-env"
    deps_root.mkdir(parents=True, exist_ok=True)
    build_root.mkdir(parents=True, exist_ok=True)
    pyenv_root.mkdir(parents=True, exist_ok=True)

    active_deps = deps_root / "deps-active"
    rollback_build = build_root / "build-previous"
    orphan_build = build_root / "build-orphan"
    active_pyenv = pyenv_root / "pyenv-active"
    orphan_pyenv = pyenv_root / "pyenv-orphan"
    abandoned_staging = deps_root / ".staging.12345.abandoned"
    for directory in (
        active_deps,
        rollback_build,
        orphan_build,
        active_pyenv,
        orphan_pyenv,
        abandoned_staging,
    ):
        directory.mkdir(parents=True)
        (directory / "marker.txt").write_text(directory.name)

    current_sha = "a" * 40
    previous_sha = "b" * 40
    for sha, deps_target, build_target in (
        (current_sha, active_deps, None),
        (previous_sha, active_deps, rollback_build),
    ):
        rel_dir = releases_root / sha
        web_dir = rel_dir / "web"
        web_dir.mkdir(parents=True)
        (rel_dir / ".venv").symlink_to(active_pyenv)
        (web_dir / "node_modules").symlink_to(deps_target)
        if build_target is not None:
            (web_dir / ".next").symlink_to(build_target)
    point_symlink(releases_root / "current", releases_root / current_sha)
    point_symlink(releases_root / "previous", releases_root / previous_sha)

    # Non-idle maintenance must never delete any artifacts.
    assert agent.maintain_artifacts(idle=False) == {}
    assert orphan_build.exists()
    assert orphan_pyenv.exists()
    assert abandoned_staging.exists()

    # Idle maintenance removes only unreferenced artifacts and abandoned staging trees.
    summary = agent.maintain_artifacts(idle=True)
    assert summary["referenced_count"] == 3
    assert summary["removed_count"] == 2
    assert summary["staging_removed_count"] == 1
    assert summary["freed_bytes"] > 0
    assert active_deps.exists()
    assert active_pyenv.exists()
    assert rollback_build.exists()
    assert not orphan_build.exists()
    assert not orphan_pyenv.exists()
    assert not abandoned_staging.exists()


def test_maintain_release_dirs_keeps_protected_newest_and_young(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from scripts import release_agent as module
    from scripts.release_agent import point_symlink

    agent = harness.agent()
    agent.state = agent.load()
    root = harness.config.releases_root
    now = agent.clock().timestamp()
    old = now - 10 * 86400

    def release(index: int, mtime: float) -> str:
        sha = f"{index:040x}"
        directory = root / sha
        (directory / "web").mkdir(parents=True)
        (directory / "web" / "file.txt").write_text(sha)
        os.utime(directory, (mtime, mtime))
        return sha

    current, previous, running_job, pending, ops_open = (release(i, old) for i in range(1, 6))
    point_symlink(root / "current", root / current)
    point_symlink(root / "previous", root / previous)
    agent.state["running"] = {"sha": current}
    pending_record = agent.new_record(pending) | {"state": "PREPARING"}
    ops_record = agent.new_record(ops_open) | {"state": "SUCCEEDED", "operation_ids": ["op"]}
    agent.state["releases"] = [pending_record, ops_record]
    # Directories the harness already prepared stay out of the count.
    existing = {path.name for path in root.iterdir() if module.SHA.fullmatch(path.name)}
    monkeypatch.setattr(agent, "live_release_shas", lambda: {running_job} | existing)
    monkeypatch.setattr(module, "RELEASE_DIR_KEEP", 2)
    # Unprotected: two newest kept by count, one young kept by age, three old removed.
    newest = [release(10 + i, old + 1000 - i) for i in range(2)]
    young = release(20, now - 3600)
    stale = [release(30 + i, old - i) for i in range(3)]
    leftover = root / ".pruning-release-abandoned"
    leftover.mkdir()
    (root / ".superseded").mkdir()

    assert agent.maintain_release_dirs(idle=False) == {}
    assert all((root / sha).exists() for sha in stale)

    summary = agent.maintain_release_dirs(idle=True)
    # The young directory is among the newest by mtime, so only one old one is kept by count.
    kept = {current, previous, running_job, pending, ops_open, young, newest[0]}
    assert [sha for sha in kept if not (root / sha).is_dir()] == []
    assert not any((root / sha).exists() for sha in stale)
    assert not (root / newest[1]).exists()
    assert not leftover.exists()
    assert (root / ".superseded").is_dir()
    assert summary["removed_count"] == 4
    assert summary["freed_bytes"] > 0
    assert (root / "current").resolve() == root / current


def _stale_release_dirs(harness: Harness, count: int) -> list[str]:
    import os

    root = harness.config.releases_root
    old = harness.agent().clock().timestamp() - 10 * 86400
    shas = []
    for index in range(count):
        sha = f"{0xABC000 + index:040x}"
        (root / sha / "web").mkdir(parents=True)
        (root / sha / "web" / "file.txt").write_text(sha)
        os.utime(root / sha, (old - index, old - index))
        shas.append(sha)
    return shas


def test_release_dir_pruning_stops_at_budget_and_resumes(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import release_agent as module

    agent = harness.agent()
    agent.state = agent.load()
    root = harness.config.releases_root
    monkeypatch.setattr(module, "RELEASE_DIR_KEEP", 0)
    monkeypatch.setattr(module, "RELEASE_DIR_PRUNE_BUDGET", module.timedelta(0))
    stale = _stale_release_dirs(harness, 3)
    leftover = root / ".pruning-release-interrupted"
    leftover.mkdir()

    summary = agent.maintain_release_dirs(idle=True)
    # The interrupted removal finishes first; the rest waits for later cycles.
    assert not leftover.exists()
    assert all((root / sha).is_dir() for sha in stale)
    assert summary["stopped"] == "BUDGET"
    assert summary["deferred_count"] == 3

    for _ in stale:
        summary = agent.maintain_release_dirs(idle=True)
    assert not any((root / sha).exists() for sha in stale)
    assert summary["stopped"] is None
    assert summary["deferred_count"] == 0


def test_release_dir_pruning_yields_to_waiting_merge(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import release_agent as module

    harness.cycle()
    agent = harness.agent()
    agent.state = agent.load()
    root = harness.config.releases_root
    monkeypatch.setattr(module, "RELEASE_DIR_KEEP", 0)
    monkeypatch.setattr(module, "RELEASE_DIR_MERGE_CHECK_SECONDS", 0.0)
    stale = _stale_release_dirs(harness, 3)
    assert not harness.git.new_merge_waiting()

    # A merge lands on the remote after this cycle fetched the branch.
    harness.origin.merge({"go/waiting.go": "package x\n"})
    assert harness.git.new_merge_waiting()
    summary = agent.maintain_release_dirs(idle=True)
    assert summary["stopped"] == "DEPLOYMENT_WAITING"
    assert summary["removed_count"] == 1
    assert sum((root / sha).is_dir() for sha in stale) == 2

    collected: list[bool] = []
    monkeypatch.setattr(agent, "maintain_artifacts", lambda idle: collected.append(idle))
    monkeypatch.setattr(agent, "process_releases", lambda: False)
    monkeypatch.setattr(agent, "open_records", lambda: [])
    assert agent.cycle() == "OK"
    # Later maintenance waits too, so the next cycle deploys the merge first.
    assert collected == []


def test_maintain_backups_skips_when_merge_is_waiting(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.cycle()
    agent = harness.agent()
    agent.state = agent.load()
    physical_calls: list[bool] = []
    monkeypatch.setattr(
        agent.backups,
        "maintain_physical",
        lambda idle: physical_calls.append(idle) or {},
        raising=False,
    )

    # A merge lands on the remote after this cycle fetched the branch.
    harness.origin.merge({"go/waiting_backup.go": "package x\n"})
    assert harness.git.new_merge_waiting()
    harness.backups.maintained.clear()

    agent.maintain_backups(idle=True)
    assert harness.backups.maintained == []
    assert physical_calls == []


def test_idle_maintenance_skips_redundant_state_saves(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = harness.agent()
    agent.state = agent.load()
    agent.maintain_build_cache(idle=True)
    agent.maintain_backups(idle=True)

    saves = 0
    original_save = agent.save

    def count_save() -> None:
        nonlocal saves
        saves += 1
        original_save()

    monkeypatch.setattr(agent, "save", count_save)
    agent.maintain_build_cache(idle=True)
    agent.maintain_backups(idle=True)
    assert saves == 0


def test_step_deploy_restarts_multiple_services_concurrently(harness: Harness) -> None:
    import threading

    barrier = threading.Barrier(2, timeout=2)
    restarted: list[str] = []
    orig_restart = harness.services.restart

    def concurrent_restart(name: str) -> None:
        barrier.wait()
        orig_restart(name)
        restarted.append(name)

    harness.services.restart = concurrent_restart  # type: ignore[method-assign]
    sha = harness.merge(
        files={"go/main.go": "package main\n", "web/app/page.tsx": "export default 1;\n"}
    )
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "SUCCEEDED"
    assert set(restarted) == {"api", "web"}


MIGRATION = {"infrastructure/migrations/202611200100_example.sql": ADDITIVE}


@pytest.mark.parametrize(
    ("identifiers", "configured", "reason"),
    [
        ({"read": OPERATING_CLUSTER, "migration": "7718750379369582633"}, True, "migration"),
        ({"read": "7718750379369582633", "migration": OPERATING_CLUSTER}, True, "read"),
        ({"read": OPERATING_CLUSTER, "migration": OPERATING_CLUSTER}, False, "not configured"),
    ],
)
def test_wrong_or_unconfigured_cluster_blocks_backup_and_migration(
    harness: Harness, identifiers: dict[str, str], configured: bool, reason: str
) -> None:
    harness.database.identifiers = identifiers
    if not configured:
        harness.config = replace(harness.config, database_system_identifier=None)
    sha = harness.merge(MIGRATION)
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "BLOCKED" and reason in record["blocked_reason"]
    assert "Nothing was backed up" in record["blocked_reason"]
    assert harness.backups.created == [] and harness.database.versions == []
    assert harness.services.serving["api"] == harness.origin.baseline


def test_cluster_changed_after_backup_blocks_before_the_api_stops(harness: Harness) -> None:
    calls = 0
    good = dict(harness.database.identifiers)

    def identifiers() -> dict[str, str]:
        nonlocal calls
        calls += 1
        return good if calls == 1 else {**good, "migration": "7718750379369582633"}

    harness.database.system_identifiers = identifiers  # type: ignore[method-assign]
    sha = harness.merge(MIGRATION)
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "BLOCKED" and "Nothing was migrated" in record["blocked_reason"]
    assert harness.backups.created and harness.database.versions == []
    assert not record.get("deployment_started_at")
    assert harness.services.serving["api"] == harness.origin.baseline


def test_lock_holders_block_the_migration_and_restore_the_serving_api(harness: Harness) -> None:
    harness.database.holders = [
        "pid 7 (worker, active, transaction 900 s) holds AccessShareLock on football.example"
    ]
    sha = harness.merge(MIGRATION)
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "BLOCKED"
    assert (
        "would wait for locks" in record["blocked_reason"] and "pid 7" in record["blocked_reason"]
    )
    assert harness.database.versions == [] and not record.get("deployment_started_at")
    assert harness.services.serving["api"] == harness.origin.baseline
    # A table the migration creates is not a target; idle transactions still count.
    assert harness.database.holder_queries[0] == []
    harness.database.holders = []
    assert harness.cycle()["running"]["sha"] == sha
    assert harness.database.versions == [202611200100]


def test_a_running_dump_blocks_the_migration_without_pausing_the_api(harness: Harness) -> None:
    harness.database.holders = ["pid 8 (pg_dump, active, transaction 900 s)"]
    sha = harness.merge(MIGRATION)
    harness.cycle()
    record = harness.record(sha)
    assert record["state"] == "BLOCKED" and "database dump" in record["blocked_reason"]
    assert "WRITERS_PAUSED" not in [event["event"] for event in record["events"]]
    assert harness.database.versions == []


def test_migration_connection_carries_lock_and_statement_timeouts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from psycopg.conninfo import conninfo_to_dict

    seen: list[list[str]] = []

    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        seen.append(command)
        raise subprocess.CalledProcessError(
            1, command, stderr="ERROR: canceling statement due to lock timeout (SQLSTATE 55P03)"
        )

    monkeypatch.setattr("scripts.release_agent.subprocess.run", run)
    database = PostgresDatabase({"DATABASE_URL": "postgresql://m@db/football"}, tmp_path, 900, 7)
    from scripts.release_agent import Fail

    with pytest.raises(Fail, match="waiting 7 s for a lock; Goose rolled that file back"):
        database.migrate(tmp_path)
    options = conninfo_to_dict(seen[0][4])["options"]
    assert options == "-c statement_timeout=900000 -c lock_timeout=7000"


def test_config_takes_the_operating_cluster_from_the_reviewed_pin(tmp_path: Path) -> None:
    path = tmp_path / "agent.json"
    settings = {
        "repository": "o/r",
        "remote_url": "unused",
        "workspace": str(tmp_path / "w"),
        "releases_root": str(tmp_path / "r"),
        "runtime_env": str(tmp_path / "runtime.env"),
        "services": {"api": {}, "web": {}},
        "database_system_identifier": "1",
    }
    path.write_text(json.dumps(settings))
    path.chmod(0o600)
    config = Config.load(path)
    assert config.database_system_identifier == OPERATING_CLUSTER
    assert config.migration_lock_timeout_seconds == 10


def test_a_verified_physical_point_is_the_release_point(harness: Harness) -> None:
    calls: list[list[str]] = []

    def physical(record: dict[str, Any], migrations: list[Path], progress: Any) -> Any:
        calls.append([p.name for p in migrations])
        return {
            "snapshot_id": "phys1",
            "format": "PHYSICAL_TAR",
            "restore_rehearsal": {
                "status": "PASS",
                "method": "PHYSICAL_RESTORE",
                "migrations": None,
            },
        }, "ok"

    harness.backups.physical_release_point = physical  # type: ignore[attr-defined]
    sql = declared_migration("DATA_MUTATION", "SELECT football.refresh_all();")
    sha = harness.merge({"infrastructure/migrations/20261210020000_refresh.sql": sql})
    assert harness.cycle()["running"]["sha"] == sha
    assert harness.record(sha)["backup_decision"]["method"] == "PHYSICAL_VERIFIED_RESTORE"
    assert harness.backups.created == []  # no logical point was needed
    assert calls == [["20261210020000_refresh.sql"]]  # migrations rehearsed on the clone


def test_a_failed_physical_point_falls_back_to_the_logical_point(harness: Harness) -> None:
    def physical(*_: Any) -> Any:
        return None, "Physical point failed (ReplicaError: Standby replayed 0/1 but not 0/2)."

    harness.backups.physical_release_point = physical  # type: ignore[attr-defined]
    sql = declared_migration("DATA_MUTATION", "SELECT football.refresh_all();")
    sha = harness.merge({"infrastructure/migrations/20261210020000_refresh.sql": sql})
    assert harness.cycle()["running"]["sha"] == sha
    record = harness.record(sha)
    assert record["backup_decision"]["method"] == "FULL_VERIFIED_RESTORE"
    assert harness.backups.created == [(sha, "VERIFIED_RESTORE")]
    fallback = [e for e in record["events"] if e["event"] == "BACKUP_FALLBACK"]
    assert fallback and "Taking the logical point" in fallback[0]["detail"]


def test_physical_points_switched_off_leave_the_logical_gate_silent(harness: Harness) -> None:
    harness.backups.physical_release_point = (  # type: ignore[attr-defined]
        lambda *_: (None, "Physical release points are off.")
    )
    sql = declared_migration("DATA_MUTATION", "SELECT football.refresh_all();")
    sha = harness.merge({"infrastructure/migrations/20261210020000_refresh.sql": sql})
    assert harness.cycle()["running"]["sha"] == sha
    record = harness.record(sha)
    assert harness.backups.created == [(sha, "VERIFIED_RESTORE")]
    assert not [e for e in record["events"] if e["event"] == "BACKUP_FALLBACK"]
