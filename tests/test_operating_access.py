"""Agents reach the operating database only through the read-only path.

On 13 December 2026 an agent's script in a linked worktree read the primary
checkout's .env and queried the operating database as the bootstrap superuser
(scripts/operating_access.py).
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from scripts import operating_access as access

ROOT = Path(__file__).resolve().parents[1]
HOME = Path("/Users/someone")
PRIMARY = Path("/Users/someone/match-forge")
WORKTREE = PRIMARY / ".local/worktrees/task"
GUARD_WORKTREE = access.Guard(HOME / ".config/matchforge", PRIMARY, WORKTREE, "55433")
GUARD_PRIMARY = access.Guard(HOME / ".config/matchforge", PRIMARY, PRIMARY, "55433")


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Bash", {"command": "cat ~/.config/matchforge/runtime.env"}),
        ("Bash", {"command": 'source "$HOME/.config/matchforge/operating.env" && psql'}),
        ("Bash", {"command": "grep DATABASE_URL /Users/someone/match-forge/.env"}),
        ("Bash", {"command": "docker exec -i football-forecasting-postgres-1 psql -U football"}),
        ("Bash", {"command": "orb exec football-forecasting-postgres-1 sh"}),
        ("Bash", {"command": "psql -h 127.0.0.1 -p 55433 -U football football"}),
        ("Bash", {"command": "psql postgresql://football:x@127.0.0.1:55433/football"}),
        ("Bash", {"command": "PGPORT=55433 pg_dump football"}),
        ("Read", {"file_path": "/Users/someone/.config/matchforge/db-roles.env"}),
        ("Read", {"file_path": "/Users/someone/match-forge/.env"}),
        ("Grep", {"pattern": "PASSWORD", "path": "/Users/someone/.config/matchforge"}),
        (
            "Write",
            {
                "file_path": "/tmp/miss.py",
                "content": "url = open('/Users/someone/match-forge/.env').read()",
            },
        ),
        (
            "Edit",
            {"file_path": "x.py", "new_string": "Path.home()/'.config/matchforge/operating.env'"},
        ),
        (
            "Bash",
            {
                "command": "curl -X POST -H 'Origin: http://127.0.0.1:3000' "
                "http://127.0.0.1:8080/v1/admin/sync/all -d '{}'"
            },
        ),
    ],
)
def test_worktree_session_is_refused(tool: str, tool_input: dict[str, object]) -> None:
    assert GUARD_WORKTREE.decide(tool, tool_input)


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Bash", {"command": "make test"}),
        ("Bash", {"command": "echo 'SELECT 1' | make -s operating-sql"}),
        ("Bash", {"command": "cat .env && . ./scripts/load-env.sh"}),
        ("Bash", {"command": "docker stats --no-stream football-forecasting-postgres-1"}),
        ("Bash", {"command": "psql -p 21048 -h 127.0.0.1"}),
        ("Read", {"file_path": str(WORKTREE / ".env")}),
        ("Read", {"file_path": str(WORKTREE / "scripts/pr_local_ci.py")}),
        # A template port written into a file opens nothing.
        ("Write", {"file_path": "t.py", "content": "POSTGRES_PORT=55433"}),
        ("WebFetch", {"url": "https://example.com/.config/matchforge"}),
        ("Bash", {"command": 'make -s operating-task TASK=result-recovery REASON="x"'}),
        ("Bash", {"command": "curl -s http://127.0.0.1:21080/v1/admin/sync/all"}),
    ],
)
def test_ordinary_work_is_allowed(tool: str, tool_input: dict[str, object]) -> None:
    assert GUARD_WORKTREE.decide(tool, tool_input) is None


def test_primary_checkout_reads_its_own_env_but_not_the_operating_server() -> None:
    assert GUARD_PRIMARY.decide("Read", {"file_path": str(PRIMARY / ".env")}) is None
    assert GUARD_PRIMARY.decide("Bash", {"command": "./scripts/compose.sh exec postgres psql"})
    assert GUARD_PRIMARY.decide("Bash", {"command": "cat ~/.config/matchforge/operating.env"})


def test_hook_output_denies_and_ignores_other_events(tmp_path: Path) -> None:
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "cwd": str(tmp_path),
        "tool_input": {"command": "cat ~/.config/matchforge/runtime.env"},
    }
    decision = access.hook(payload, {"HOME": str(tmp_path)})
    assert decision is not None
    assert decision["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert access.hook({**payload, "hook_event_name": "SessionStart"}) is None


def test_settings_register_the_hook_for_file_and_shell_tools() -> None:
    import json

    entries = json.loads((ROOT / ".claude/settings.json").read_text())["hooks"]["PreToolUse"]
    commands = {hook["command"]: entry["matcher"] for entry in entries for hook in entry["hooks"]}
    matcher = next(m for c, m in commands.items() if "scripts.operating_access hook" in c)
    for tool in ("Bash", "Read", "Write", "Edit", "Grep", "Glob"):
        assert tool in matcher.split("|")


IDENTITY = ("matchforge_read", "football", False, False, False, False, "on", True)


def test_identity_accepts_the_read_role_only() -> None:
    access.verify_identity(IDENTITY)
    for index, value, reason in [
        (0, "football", "role is football"),
        (1, "postgres", "database is postgres"),
        (2, True, "administrative"),
        (6, "off", "not read-only"),
        (7, False, "schema is missing"),
    ]:
        row = list(IDENTITY)
        row[index] = value
        with pytest.raises(access.AccessError, match=reason):
            access.verify_identity(row)
    with pytest.raises(access.AccessError):
        access.verify_identity(None)


def test_session_options_are_read_only_and_bounded() -> None:
    options = access.session_options(10_000)
    assert "default_transaction_read_only=on" in options
    assert f"statement_timeout={access.MAX_TIMEOUT_SECONDS}s" in options


def _home(tmp_path: Path, runtime: str) -> dict[str, str]:
    config = tmp_path / ".config/matchforge"
    config.mkdir(parents=True)
    (config / "runtime.env").write_text(runtime)
    (config / "runtime.env").chmod(0o600)
    return {"HOME": str(tmp_path)}


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("", "not set"),
        ("postgresql://football:x@127.0.0.1:55433/football", "must use matchforge_read"),
        ("postgresql://matchforge_read:x@db.example:5432/football", "local operating server"),
        ("postgresql://matchforge_read:x@127.0.0.1:55433/other", "football database"),
    ],
)
def test_read_url_fails_closed(tmp_path: Path, url: str, reason: str) -> None:
    environment = _home(tmp_path, f"MATCHFORGE_RELEASE_READ_DATABASE_URL='{url}'\n")
    with pytest.raises(access.AccessError, match=reason):
        access.read_url(environment)


def test_read_url_requires_owner_only_runtime_file(tmp_path: Path) -> None:
    environment = _home(tmp_path, "MATCHFORGE_RELEASE_READ_DATABASE_URL=x\n")
    (tmp_path / ".config/matchforge/runtime.env").chmod(0o644)
    with pytest.raises(access.AccessError, match="owner only"):
        access.read_url(environment)


PRIMARY_ENV = (
    "POSTGRES_DB=football\nPOSTGRES_USER=football\nPOSTGRES_PASSWORD=supersecret\n"
    "POSTGRES_PORT=55433\nPOSTGRES_ADDR=127.0.0.1:55433\n"
    'DATABASE_URL="postgresql://football:supersecret@127.0.0.1:55433/football?sslmode=disable"\n'
    "PITCHAPI_KEY=keep\nMATCHFORGE_ADMIN_CLI_TOKEN=owner-secret-value\n"
)


def test_migrate_env_moves_secrets_once_and_is_idempotent(tmp_path: Path) -> None:
    environment = _home(tmp_path, ". /somewhere/.env\n")
    primary = tmp_path / "checkout/.env"
    primary.parent.mkdir()
    primary.write_text(PRIMARY_ENV)
    primary.chmod(0o600)

    access.migrate_env(primary, environment)
    operating = tmp_path / ".config/matchforge/operating.env"
    assert stat.S_IMODE(operating.stat().st_mode) == 0o600
    moved = access.read_assignments(operating)
    assert moved["POSTGRES_PASSWORD"] == "supersecret"
    assert moved["DATABASE_URL"].startswith("postgresql://football:supersecret@")
    remaining = primary.read_text()
    assert "supersecret" not in remaining
    # The owner credential leaves the checkout; a separate agent credential is minted.
    assert moved["MATCHFORGE_ADMIN_CLI_TOKEN"] == "owner-secret-value"
    assert "owner-secret-value" not in remaining
    assert len(moved[access.AGENT_TOKEN]) >= 32
    assert moved[access.AGENT_TOKEN] != moved["MATCHFORGE_ADMIN_CLI_TOKEN"]
    assert "PITCHAPI_KEY=keep" in remaining and "POSTGRES_PORT=55433" in remaining
    assert stat.S_IMODE(primary.stat().st_mode) == 0o600
    runtime = (tmp_path / ".config/matchforge/runtime.env").read_text().splitlines()
    assert runtime == [". /somewhere/.env", access.RUNTIME_SOURCE]

    before = (primary.read_text(), operating.read_text())
    assert access.migrate_env(primary, environment)
    assert operating.read_text() == before[1]
    assert (tmp_path / ".config/matchforge/runtime.env").read_text().count("operating.env") == 1


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _loaded(checkout: Path, home: Path) -> dict[str, str]:
    output = subprocess.run(
        ["/bin/sh", "-c", ". ./scripts/load-env.sh && env"],
        cwd=checkout,
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": os.environ["PATH"], "HOME": str(home)},
    ).stdout
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="POSIX shell required")
def test_loader_reads_operating_env_only_in_the_operating_checkout(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".config/matchforge").mkdir(parents=True)
    operating = home / ".config/matchforge/operating.env"
    operating.write_text(
        "POSTGRES_PASSWORD=operating-secret\nDATABASE_URL=postgresql://football:operating-secret@127.0.0.1:55433/football\n"
    )
    operating.chmod(0o600)
    primary = tmp_path / "primary"
    (primary / "scripts").mkdir(parents=True)
    for name in ("load-env.sh", "compose-project.sh", "operating-env.sh"):
        (primary / "scripts" / name).write_text((ROOT / "scripts" / name).read_text())
    (primary / ".env").write_text(
        "POSTGRES_DB=football\nPOSTGRES_USER=football\nPOSTGRES_PASSWORD=dev-only\n"
        "POSTGRES_PORT=55433\nREDIS_PORT=56380\nPOSTGRES_ADDR=127.0.0.1:55433\nREDIS_ADDR=127.0.0.1:56380\n"
        "DATABASE_URL=postgresql://football:dev-only@127.0.0.1:55433/football?sslmode=disable\n"
    )
    _git(primary, "init", "-q", "-b", "main")
    _git(
        primary,
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "x",
    )

    assert _loaded(primary, home)["POSTGRES_PASSWORD"] == "operating-secret"

    worktree = primary / ".local/worktrees/task"
    _git(primary, "worktree", "add", "-q", "--detach", str(worktree))
    for name in ("load-env.sh", "compose-project.sh", "operating-env.sh"):
        (worktree / "scripts").mkdir(exist_ok=True)
        (worktree / "scripts" / name).write_text((ROOT / "scripts" / name).read_text())
    (worktree / ".env").write_text((primary / ".env").read_text())
    loaded = _loaded(worktree, home)
    assert "operating-secret" not in loaded.get("DATABASE_URL", "")
    assert loaded.get("POSTGRES_PASSWORD") != "operating-secret"


RUN_ID = "10000000-0000-4000-8000-000000000001"


@pytest.mark.parametrize(
    ("name", "values", "error"),
    [
        ("sync-all", {}, "unknown task"),
        ("retry-sync-run", {}, "needs run_id"),
        ("retry-sync-run", {"run_id": "../../owner-session"}, "not valid"),
        ("retry-sync-run", {"run_id": RUN_ID, "path": "/v1/admin/backup"}, "does not take"),
        ("result-recovery", {"date": "yesterday"}, "not valid"),
        ("retry-release-operation", {"operation_id": "x"}, "needs request_id"),
    ],
)
def test_task_catalogue_refuses_anything_unlisted(
    name: str, values: dict[str, str], error: str
) -> None:
    with pytest.raises(access.AccessError, match=error):
        access.task_request(name, values)


def test_task_catalogue_has_no_owner_only_route() -> None:
    owner_only = ("resolution/apply", "submit", "reverse", "storage/actions", "backup", "owner-")
    for template, _ in access.TASKS.values():
        assert template.startswith("/v1/admin/")
        assert not any(part in template for part in owner_only), template


def test_task_needs_a_reason_and_dry_run_sends_nothing(tmp_path: Path) -> None:
    with pytest.raises(access.AccessError, match="reason"):
        access.run_task("retry-sync-run", {"run_id": RUN_ID}, " ")
    plan = access.run_task("retry-sync-run", {"run_id": RUN_ID}, "verify", dry_run=True)
    assert plan["dry_run"] and plan["path"] == f"/v1/admin/sync-runs/{RUN_ID}/retry"


class _Response:
    def __init__(self, status: int, body: bytes) -> None:
        self.status, self._body = status, body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


def test_task_sends_the_agent_credential_never_the_owner(tmp_path: Path) -> None:
    agent = "a" * 43
    environment = _home(
        tmp_path,
        f"MATCHFORGE_ADMIN_CLI_TOKEN=owner-secret-value\n{access.AGENT_TOKEN}={agent}\n"
        "API_ADDR=127.0.0.1:8080\n",
    )
    sent = []

    def send(request: object) -> _Response:
        sent.append(request)
        return _Response(202, b'{"id": "run"}')

    result = access.run_task(
        "result-recovery",
        {"date": "2026-12-12"},
        "lease expired",
        environment=environment,
        send=send,
    )
    request = sent[0]
    assert result["status"] == 202
    assert request.full_url == "http://127.0.0.1:8080/v1/admin/sync/result-recovery"
    assert request.get_header("Authorization") == f"Bearer {agent}"
    assert request.get_header("X-matchforge-agent-reason") == "lease expired"
    assert request.data == b'{"date": "2026-12-12"}'


def test_task_fails_closed_without_agent_credential_or_on_refusal(tmp_path: Path) -> None:
    environment = _home(tmp_path, "MATCHFORGE_ADMIN_CLI_TOKEN=owner-secret-value\n")
    with pytest.raises(access.AccessError, match="not configured"):
        access.run_task("rivalry-maintenance", {}, "r", environment=environment, send=None)
    (tmp_path / ".config/matchforge/runtime.env").write_text(
        f"{access.AGENT_TOKEN}={'a' * 43}\nAPI_ADDR=0.0.0.0:8080\n"
    )
    with pytest.raises(access.AccessError, match="loopback"):
        access.run_task("rivalry-maintenance", {}, "r", environment=environment, send=None)
    (tmp_path / ".config/matchforge/runtime.env").write_text(f"{access.AGENT_TOKEN}={'a' * 43}\n")

    def refused(request: object) -> _Response:
        raise access.urllib.error.HTTPError("u", 403, "denied", None, None)  # type: ignore[arg-type]

    with pytest.raises(access.AccessError, match="refused"):
        access.run_task("rivalry-maintenance", {}, "r", environment=environment, send=refused)
