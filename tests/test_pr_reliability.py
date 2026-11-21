"""Issue #437: bounded network retries, unconfirmed mutations and action-oriented status."""

from __future__ import annotations

import io
import json
import subprocess
import time
from email.message import Message
from pathlib import Path
from typing import Any, cast
from urllib.error import HTTPError, URLError

import pytest

from scripts import pr_controller_ops, pr_github, pr_service
from scripts.pr_assessment import Blocked
from scripts.pr_controller import Candidate, Controller
from scripts.pr_controller_ops import Installation, print_reconciliation, print_release
from scripts.pr_github import FetchError, GitHub, GitHubError, classify_fetch, operation
from scripts.pr_policy import GitTree
from scripts.pr_service_state import write_state

HEAD, BASE, MERGED = "a" * 40, "b" * 40, "c" * 40
TOKEN = "ghs_" + "x" * 36


class Response(io.BytesIO):
    def __enter__(self) -> Response:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class Opener:
    """Replays a scripted sequence of responses and transport failures."""

    def __init__(self, *outcomes: Any) -> None:
        self.outcomes, self.calls = list(outcomes), 0

    def open(self, request: Any, timeout: float) -> Response:
        assert timeout == pr_github.REQUEST_TIMEOUT
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return Response(json.dumps(outcome).encode())


def http_error(
    code: int, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None
) -> HTTPError:
    message = Message()
    for key, value in (headers or {}).items():
        message[key] = value
    raw = io.BytesIO(json.dumps(body or {}).encode())
    return HTTPError("https://api.github.com/x", code, "error", message, raw)


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    delays: list[float] = []
    monkeypatch.setattr(pr_github, "sleep", delays.append)
    monkeypatch.setattr(pr_github, "jitter", lambda low, high: high)
    return delays


def client(opener: Opener) -> GitHub:
    api = GitHub(TOKEN)
    api._opener = opener  # type: ignore[assignment]
    return api


def test_reads_recover_from_intermittent_http_0_and_5xx(waits: list[float]) -> None:
    opener = Opener(
        URLError(TimeoutError("timed out")),
        http_error(502),
        URLError(ConnectionRefusedError()),
        {"ok": True},
    )
    assert client(opener).get("/pulls/12") == {"ok": True}
    assert opener.calls == 4
    assert waits == [1, 2, 4]


def test_exhausted_reads_report_route_cause_attempts_without_secrets(waits: list[float]) -> None:
    opener = Opener(*[TimeoutError("read timed out")] * pr_github.GET_ATTEMPTS)
    with pytest.raises(GitHubError) as raised:
        client(opener).get(f"/commits/{HEAD}/check-runs?check_name=x")
    error = raised.value
    assert (error.status, error.attempts, error.cause) == (0, 4, "timeout")
    summary = error.summary()
    assert summary.startswith("GitHub GET /commits/{sha}/check-runs HTTP 0 (timeout, 4 attempts")
    assert TOKEN not in summary and HEAD not in summary
    assert len(waits) == 3


def test_rate_limit_honours_a_bounded_retry_after(waits: list[float]) -> None:
    opener = Opener(http_error(429, headers={"Retry-After": "600"}), {"ok": 1})
    assert client(opener).get("/pulls") == {"ok": 1}
    assert waits == [30]


def test_validation_errors_are_not_retried_and_name_githubs_reason(waits: list[float]) -> None:
    body = {"message": f"Head branch was modified {TOKEN}. Review and try the merge again."}
    opener = Opener(http_error(422, body))
    with pytest.raises(GitHubError) as raised:
        client(opener).get("/pulls/7")
    assert opener.calls == 1 and waits == []
    summary = raised.value.summary()
    assert "GET /pulls/{n} HTTP 422 Head branch was modified" in summary
    assert TOKEN not in summary and "REDACTED" in summary


@pytest.mark.parametrize("failure", [URLError(TimeoutError()), http_error(503)])
def test_mutations_are_sent_once_and_marked_uncertain(
    waits: list[float], failure: BaseException
) -> None:
    opener = Opener(failure, {"merged": True})
    with pytest.raises(GitHubError) as raised:
        client(opener).write("PUT", "/pulls/12/merge", {"sha": HEAD})
    assert opener.calls == 1 and waits == []
    assert raised.value.uncertain
    assert raised.value.route == "PUT /pulls/{n}/merge"


def test_operation_never_keeps_query_ids_or_shas() -> None:
    assert operation("GET", f"/repos/sir-radar/match-forge/pulls/9?a={TOKEN}") == "GET /pulls/{n}"
    assert operation("POST", "/app/installations/5/access_tokens") == (
        "POST /app/installations/{n}/access_tokens"
    )


@pytest.mark.parametrize(
    ("stderr", "cause"),
    [
        (
            "fatal: unable to access 'https://github.com/x.git/': Failed to connect to "
            "github.com port 443 after 75003 ms: Couldn't connect to server",
            "connect timeout",
        ),
        ("fatal: early EOF\nfatal: fetch-pack: invalid index-pack output", "stalled transfer"),
        ("error: RPC failed; curl 18 transfer closed", "stalled transfer"),
        ("fatal: Authentication failed for 'https://github.com/x.git/'", "authentication"),
        ("fatal: couldn't find remote ref refs/pull/9/head", "missing ref"),
        ("fatal: something else", "git error"),
    ],
)
def test_fetch_failures_are_classified(stderr: str, cause: str) -> None:
    assert classify_fetch(stderr) == cause


class FakeRun:
    def __init__(self, *results: Any) -> None:
        self.results = list(results)
        self.commands: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.commands.append((command, kwargs))
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        code, stderr = result
        return subprocess.CompletedProcess(command, code, "", stderr)


def test_fetch_retries_transient_transport_failures_within_one_budget(
    monkeypatch: pytest.MonkeyPatch, waits: list[float], tmp_path: Path
) -> None:
    run = FakeRun(
        (128, "Failed to connect to github.com port 443 after 75003 ms"),
        subprocess.TimeoutExpired("git", 1),
        (0, ""),
    )
    monkeypatch.setattr(subprocess, "run", run)
    GitHub(TOKEN).git_fetch(tmp_path, "refs/heads/main")
    assert len(run.commands) == 3 and waits == [5, 10]
    command, kwargs = run.commands[0]
    assert TOKEN not in " ".join(command)
    assert "http.lowSpeedTime=30" in command
    assert kwargs["timeout"] <= pr_github.FETCH_BUDGET


def test_fetch_does_not_retry_permanent_failures(
    monkeypatch: pytest.MonkeyPatch, waits: list[float], tmp_path: Path
) -> None:
    run = FakeRun((128, f"fatal: Authentication failed {TOKEN}"))
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(FetchError) as raised:
        GitHub(TOKEN).git_fetch(tmp_path, "refs/heads/main")
    assert raised.value.summary() == "Git fetch authentication (exit 128, 1 attempt, 0.0s)"
    assert waits == [] and TOKEN not in str(raised.value)


def test_fetch_gives_up_after_the_bounded_attempts(
    monkeypatch: pytest.MonkeyPatch, waits: list[float], tmp_path: Path
) -> None:
    run = FakeRun(*[(128, "fatal: early EOF")] * pr_github.FETCH_ATTEMPTS)
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(FetchError) as raised:
        GitHub(TOKEN).git_fetch(tmp_path, "refs/heads/main")
    assert raised.value.attempts == pr_github.FETCH_ATTEMPTS
    assert isinstance(raised.value, subprocess.SubprocessError)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (
            GitHubError(
                "GET", 0, route="GET /pulls/{n}", attempts=4, elapsed=47.25, cause="timeout"
            ),
            "GitHub GET /pulls/{n} HTTP 0 (timeout, 4 attempts, 47.2s)",
        ),
        (FetchError("stalled transfer", 128, 2, 61.0), "Git fetch stalled transfer"),
        (Blocked("RULESET_NOT_ACTIVE: restore protected main"), "Blocked RULESET_NOT_ACTIVE"),
        (Blocked("free text without a code"), "Blocked"),
        (subprocess.TimeoutExpired(["/usr/bin/openssl", "dgst"], 10), "TimeoutExpired openssl"),
        (subprocess.CalledProcessError(1, ["/usr/bin/git", "init"]), "CalledProcessError git"),
    ],
)
def test_failure_reasons_are_actionable_and_match_the_log_filter(
    error: Exception, reason: str
) -> None:
    summary = pr_service.failure_reason(error)
    assert summary.startswith(reason)
    line = f"2026-11-21 22:00:00,000 ERROR Delivery reconciliation failed: {summary}."
    assert pr_controller_ops.LOG_LINE.fullmatch(line)
    assert "/usr/bin" not in summary


class MergeAPI:
    def __init__(self, pull: dict[str, Any]) -> None:
        self.pull, self.writes = pull, 0

    def write(self, method: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
        self.writes += 1
        raise GitHubError(method, 0, route="PUT /pulls/{n}/merge", cause="timeout")

    def get(self, path: str) -> dict[str, Any]:
        assert path == "/pulls/12"
        return self.pull


def merge_controller(api: MergeAPI, monkeypatch: pytest.MonkeyPatch) -> Controller:
    controller = object.__new__(Controller)
    controller.read = controller.writer = cast(GitHub, api)
    controller.local_ci, controller.observe_main = None, None
    controller.progress = lambda phase, number: None
    monkeypatch.setattr(controller, "refresh", lambda candidate: None)
    monkeypatch.setattr(controller, "pass_gate", lambda candidate: None)
    return controller


CANDIDATE = Candidate(12, HEAD, BASE, BASE, 1, (1, 1), "ROUTINE")


def test_unconfirmed_merge_is_confirmed_from_github_without_a_second_put(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = MergeAPI({"merged": True, "head": {"sha": HEAD}, "merge_commit_sha": MERGED})
    assert merge_controller(api, monkeypatch).merge(CANDIDATE) == f"Merged PR #12 at {MERGED}."
    assert api.writes == 1


@pytest.mark.parametrize(
    "pull",
    [
        {"merged": False, "head": {"sha": HEAD}, "merge_commit_sha": None},
        {"merged": True, "head": {"sha": BASE}, "merge_commit_sha": MERGED},
    ],
)
def test_unconfirmed_merge_that_did_not_land_waits_for_a_fresh_evaluation(
    monkeypatch: pytest.MonkeyPatch, pull: dict[str, Any]
) -> None:
    api = MergeAPI(pull)
    with pytest.raises(Blocked, match="MERGE_UNCONFIRMED"):
        merge_controller(api, monkeypatch).merge(CANDIDATE)
    assert api.writes == 1


def test_migration_release_safety_blocks_merges_in_every_ci_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tree = GitTree(tmp_path)
    problem = {"path": "infrastructure/migrations/1_x.sql", "line": 3, "message": "Understated."}
    monkeypatch.setattr(tree, "release_problems", lambda base, head: [problem, problem])
    controller = object.__new__(Controller)
    controller.tree = tree
    with pytest.raises(Blocked) as raised:
        controller.release_safety(BASE, HEAD)
    assert str(raised.value).startswith(
        "MIGRATION_RELEASE_UNSAFE: infrastructure/migrations/1_x.sql:3 Understated. (+1 more)"
    )
    monkeypatch.setattr(tree, "release_problems", lambda base, head: [])
    controller.release_safety(BASE, HEAD)


def test_release_problems_use_the_release_agents_rules(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q", "-b", "main")
    git(
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@e.invalid",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "base",
    )
    base = git("rev-parse", "HEAD")
    migrations = tmp_path / "infrastructure/migrations"
    migrations.mkdir(parents=True)
    (migrations / "20261121032855_x.sql").write_text(
        '-- matchforge-release: {"effect": "ADDITIVE_MIGRATION", '
        '"previous_build_compatible": true, "reason": "Adds a column."}\n'
        "-- +goose Up\n"
        "ALTER TABLE t ADD COLUMN c jsonb CHECK (jsonb_typeof(c) = 'object');\n"
        "-- +goose Down\nALTER TABLE t DROP COLUMN c;\n"
    )
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@e.invalid", "commit", "-q", "-m", "migration")
    problems = GitTree(tmp_path).release_problems(base, git("rev-parse", "HEAD"))
    assert any("understates detected BEHAVIOR_CHANGE" in p["message"] for p in problems)


def install(tmp_path: Path) -> Installation:
    state = tmp_path / "delivery"
    state.mkdir(exist_ok=True)
    return Installation(state, HEAD, tmp_path, tmp_path / "release" / "state.json")


def status_line(
    heartbeat: dict[str, Any], tmp_path: Path, capsys: Any, health: str = "healthy"
) -> str:
    print_reconciliation(install(tmp_path), heartbeat, health, now=10_000)
    return str(capsys.readouterr().out)


def test_reconciliation_health_is_independent_of_process_liveness(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy = {"phase": "idle", "last_success_at": 9_900}
    assert "reconciliation: HEALTHY. Current: idle." in status_line(healthy, tmp_path, capsys)
    degraded = {
        "phase": "idle",
        "last_success_at": 8_000,
        "last_failure_at": 9_950,
        "consecutive_failures": 3,
        "next_attempt_at": 10_030,
        "last_error": "Git fetch connect timeout (exit 128, 2 attempts, 151.0s)",
    }
    output = status_line(degraded, tmp_path, capsys)
    assert "DEGRADED" in output and "3 consecutive failures" in output
    assert "Git fetch connect timeout" in output and "Retrying automatically" in output
    blocked = {
        "phase": "idle",
        "last_failure_at": 9_950,
        "last_error": "Blocked RULESET_NOT_ACTIVE",
    }
    assert "reconciliation: BLOCKED." in status_line(blocked, tmp_path, capsys)
    old = {"phase": "idle", "last_success_at": 1_000}
    assert "DEGRADED" in status_line(old, tmp_path, capsys)
    assert "UNKNOWN" in status_line(healthy, tmp_path, capsys, health="stale heartbeat")


def test_stalled_operation_names_phase_pr_elapsed_lock_and_recovery(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        pr_controller_ops, "lock_holders", lambda path: [f"PID 82131 ({path.name} holder)"]
    )
    heartbeat = {
        "phase": "merging",
        "pr": 437,
        "phase_started_at": 10_000 - 1_300,
        "progress_at": 10_000 - pr_controller_ops.STALL_LIMIT - 1,
        "last_success_at": 8_000,
    }
    output = status_line(heartbeat, tmp_path, capsys)
    assert "reconciliation: STALLED." in output
    assert "'merging' for PR #437 made no progress for 10m01s" in output
    assert "reconcile.lock open by PID 82131" in output
    assert "Check PR #437 on GitHub" in output and "github-controller-restart" in output
    # Busy but within the bound is not stalled.
    heartbeat["progress_at"] = 10_000 - 60
    assert "STALLED" not in status_line(heartbeat, tmp_path, capsys)


def release_state(tmp_path: Path, *releases: dict[str, Any], running: str = BASE) -> Path:
    path = tmp_path / "release" / "state.json"
    path.parent.mkdir(exist_ok=True)
    write_state(
        path,
        {
            "agent": {"activity": "IDLE", "target_sha": HEAD},
            "running": {"sha": running, "verified": True},
            "releases": list(releases),
        },
    )
    return path


def test_release_intervention_cause_and_failure_streak_are_surfaced(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pr_controller_ops, "lock_holders", lambda path: [])
    failed = {
        "sha": HEAD,
        "state": "FAILED",
        "outcome": "infrastructure/migrations/x.sql: Declared ADDITIVE_MIGRATION understates "
        "detected BEHAVIOR_CHANGE.",
        "retry_action": {"reason": "Review the failure and follow the release recovery procedure."},
    }
    print_release(release_state(tmp_path, dict(failed, sha=MERGED), failed))
    output = capsys.readouterr().out
    assert "release: BLOCKED (Admin: Intervention required)." in output
    assert "understates detected BEHAVIOR_CHANGE" in output
    assert "2 consecutive releases failed; deployed stays " + BASE in output


def test_release_health_working_stalled_and_deployed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        pr_controller_ops, "lock_holders", lambda path: ["PID 9 (scripts.release_agent cycle)"]
    )
    now = time.time()
    recent = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 120))
    stale = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 3 * 3600))
    path = release_state(tmp_path, {"sha": HEAD, "state": "PREPARING", "discovered_at": recent})
    print_release(path, now)
    output = capsys.readouterr().out
    assert "release: WORKING." in output and "agent.lock open by: PID 9" in output
    path = release_state(tmp_path, {"sha": HEAD, "state": "PREPARING", "discovered_at": stale})
    print_release(path, now)
    assert "release: STALLED." in capsys.readouterr().out
    path = release_state(tmp_path, {"sha": HEAD, "state": "SUCCEEDED"}, running=HEAD)
    print_release(path, now)
    assert f"release: HEALTHY. {HEAD} deployed." in capsys.readouterr().out
    print_release(tmp_path / "missing.json", now)
    assert "release: UNKNOWN." in capsys.readouterr().out


def test_lock_holders_reports_open_files_without_claiming_flock(tmp_path: Path) -> None:
    lock = tmp_path / "agent.lock"
    assert pr_controller_ops.lock_holders(lock) == []
    lock.touch()

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if command[0] == "/usr/sbin/lsof":
            return subprocess.CompletedProcess(command, 0, "92054\n", "")
        command_line = "./.venv/bin/python -m scripts.release_agent --config /private/x.json cycle"
        return subprocess.CompletedProcess(command, 0, f"  05:29 {command_line}\n", "")

    holders = pr_controller_ops.lock_holders(lock, run)
    assert holders == ["PID 92054 (scripts.release_agent cycle, running 05:29)"]
    assert "/private" not in holders[0]
