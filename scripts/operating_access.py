"""Keeps agents away from the operating database except through one read-only path.

On 13 December 2026 a script written by an agent working in a linked worktree read
the primary checkout's `.env`, took the bootstrap superuser URL from it and ran
multi-minute queries on the operating database. That was 11% of the database's
active time (docs/architecture.md, Operating database credentials).

Three controls follow from it:

- The operating credentials live in an owner-only file outside every checkout,
  `~/.config/matchforge/operating.env`. Only the operating checkout's loaders
  (`scripts/load-env.sh`, `scripts/compose.sh`) and the release runtime file read
  it. A worktree's `.env` copy holds no operating credential. `migrate-env` moves
  the operating settings out of the primary `.env` once.
- `hook` is a Claude Code PreToolUse hook. It refuses tool calls that read the
  credential files, read another checkout's `.env`, or open a database session on
  the operating server by hand. The owner's own terminal is unaffected.
- `sql` is the sanctioned agent path. It reads with `matchforge_read`, read-only,
  with a statement timeout and a row cap, after it checks the role, the database
  and the server it reached. It fails closed when any of them is wrong.

`rotate-bootstrap` changes the bootstrap superuser's password. A copied password
is then useless, and the services that hold the URL restart with the new one.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

OPERATING_CONTAINER = "football-forecasting-postgres-1"
OPERATING_DATABASE = "football"
READ_ROLE = "matchforge_read"
AGENT_APPLICATION = "matchforge-agent-read"
DEFAULT_TIMEOUT_SECONDS = 60
MAX_TIMEOUT_SECONDS = 300
DEFAULT_ROW_LIMIT = 500
# The operating settings moved out of the checkout. POSTGRES_DB, _USER and _PORT
# stay in .env too: they are not secret and worktree stacks start from them.
# MATCHFORGE_ADMIN_CLI_TOKEN is the owner credential: with it any local client
# can mint an owner session, so it leaves the checkout as well.
MOVED_KEYS = ("POSTGRES_PASSWORD", "DATABASE_URL", "MATCHFORGE_ADMIN_CLI_TOKEN")
AGENT_TOKEN = "MATCHFORGE_AGENT_OPERATIONS_TOKEN"
# The operating API listens here (go/api/internal/app/config.go defaultAPIAddress).
OPERATING_API_PORT = "8080"
OPERATING_KEYS = ("POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PORT", "POSTGRES_ADDR", *MOVED_KEYS)
CREDENTIAL_FILES = (
    "operating.env",
    "runtime.env",
    "db-roles.env",
    "release-backup-password",
    "release-agent.json",
)
SERVICE_LABELS = ("com.matchforge.api",)


class AccessError(Exception):
    """The operating database refused a request from this module."""


def config_dir(environment: Mapping[str, str] | None = None) -> Path:
    environment = os.environ if environment is None else environment
    home = Path(environment.get("HOME") or Path.home())
    return home / ".config" / "matchforge"


def operating_env_path(environment: Mapping[str, str] | None = None) -> Path:
    environment = os.environ if environment is None else environment
    explicit = environment.get("MATCHFORGE_OPERATING_ENV")
    return Path(explicit) if explicit else config_dir(environment) / "operating.env"


def read_assignments(path: Path) -> dict[str, str]:
    """KEY=VALUE lines of a dotenv-style file, without running it."""
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        match = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
        if match:
            value = match.group(2).strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            values[match.group(1)] = value
    return values


def owner_only(path: Path) -> None:
    mode = path.stat().st_mode
    if mode & 0o077:
        raise AccessError(f"{path} must be readable by its owner only (chmod 600)")


# --- hook -------------------------------------------------------------------


def _primary_checkout(cwd: Path) -> Path | None:
    try:
        common = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(common).parent if common.endswith("/.git") else None


def _checkout_root(cwd: Path) -> Path | None:
    try:
        top = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(top)


def operating_port(environment: Mapping[str, str] | None = None) -> str | None:
    for path in (operating_env_path(environment),):
        try:
            port = read_assignments(path).get("POSTGRES_PORT")
        except OSError:
            continue
        if port:
            return port
    return None


@dataclass(frozen=True)
class Guard:
    """What the hook refuses for one session."""

    config: Path
    primary: Path | None
    checkout: Path | None
    port: str | None

    def _credential_reason(self, text: str) -> str | None:
        # ~/.config/matchforge in any spelling: absolute, $HOME, ~ or relative.
        if re.search(r"\.config/matchforge(?:/|\b)", text) or str(self.config) in text:
            return (
                "Operating credentials live in ~/.config/matchforge and are not for agents. "
                "Read the operating database with `make operating-sql` (read-only role)."
            )
        for name in CREDENTIAL_FILES[:1]:
            if re.search(rf"(?:^|[\s/'\"=]){re.escape(name)}\b", text):
                return f"{name} holds operating credentials; use `make operating-sql`."
        return None

    def _primary_env_reason(self, text: str) -> str | None:
        if self.primary is None or self.checkout is None or self.checkout == self.primary:
            return None
        primary_env = re.escape(str(self.primary / ".env"))
        if re.search(rf"{primary_env}(?![\w.-])", text):
            return (
                "This worktree must not read the primary checkout's .env; its own settings "
                "come from scripts/load-env.sh. Use `make operating-sql` to read the "
                "operating database."
            )
        return None

    def _session_reason(self, command: str) -> str | None:
        if re.search(
            rf"\b(?:docker|orb)\b[^\n;|&]*\bexec\b[^\n;|&]*\b{OPERATING_CONTAINER}\b", command
        ):
            return (
                f"Opening a shell or psql inside {OPERATING_CONTAINER} bypasses the scoped roles. "
                "Use `make operating-sql` for reads; maintenance goes through the release agent "
                "or the owner."
            )
        if re.search(r"compose\.sh\b[^\n;|&]*\bexec\b", command) and self.checkout == self.primary:
            return "Running commands inside the operating stack's containers is not for agents."
        # The operating Admin API admits a forged browser Origin from any local
        # process, so a hand-built request could reach owner-free mutations. Agents
        # start those through `make operating-task`, which uses the scoped credential.
        if (
            re.search(r"/v1/admin/", command)
            and re.search(r"\b(?:curl|wget|http|xh|httpie)\b|urllib|requests\.|fetch\(", command)
            and re.search(rf"(?:127\.0\.0\.1|localhost|\[::1\]):{OPERATING_API_PORT}\b", command)
        ):
            return (
                "Hand-built requests to the operating Admin API are not for agents. Read state "
                "with `make operating-sql`; start a listed repair with `make operating-task`."
            )
        if self.port and re.search(
            rf"(?:@[\w.\-\[\]:]*:{self.port}\b|(?:^|\s)(?:-p|--port)[ =]?{self.port}\b"
            rf"|\bport={self.port}\b|PGPORT={self.port}\b)",
            command,
        ):
            return (
                f"Port {self.port} is the operating PostgreSQL server. Use `make operating-sql` "
                "for a bounded read-only query."
            )
        return None

    def decide(self, tool: str, tool_input: Mapping[str, Any]) -> str | None:
        texts: list[str] = []
        if tool == "Bash":
            command = str(tool_input.get("command", ""))
            reason = self._session_reason(command)
            if reason:
                return reason
            texts.append(command)
        elif tool in {"Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "NotebookRead"}:
            texts.append(str(tool_input.get("file_path") or tool_input.get("notebook_path") or ""))
            # Code written to read the files later is refused as well.
            for key in ("content", "new_string", "new_source"):
                texts.append(str(tool_input.get(key) or ""))
            for edit in tool_input.get("edits") or ():
                texts.append(str((edit or {}).get("new_string") or ""))
        elif tool in {"Grep", "Glob"}:
            texts.extend(str(tool_input.get(key) or "") for key in ("path", "pattern", "glob"))
        else:
            return None
        for text in texts:
            reason = self._credential_reason(text) or self._primary_env_reason(text)
            if reason:
                return reason
        return None


def guard_for(cwd: Path, environment: Mapping[str, str] | None = None) -> Guard:
    return Guard(
        config=config_dir(environment),
        primary=_primary_checkout(cwd),
        checkout=_checkout_root(cwd),
        port=operating_port(environment),
    )


def hook(
    payload: Mapping[str, Any], environment: Mapping[str, str] | None = None
) -> dict[str, Any] | None:
    if payload.get("hook_event_name") != "PreToolUse":
        return None
    cwd = Path(str(payload.get("cwd") or "."))
    reason = guard_for(cwd, environment).decide(
        str(payload.get("tool_name") or ""), payload.get("tool_input") or {}
    )
    if not reason:
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


# --- sanctioned read path ---------------------------------------------------


def runtime_environment(environment: Mapping[str, str] | None = None) -> dict[str, str]:
    """The release runtime file, sourced the way the services source it."""
    path = config_dir(environment) / "runtime.env"
    owner_only(path)
    output = subprocess.run(
        ["/bin/sh", "-c", 'set -a; . "$1"; set +a; env -0', "sh", str(path)],
        capture_output=True,
        check=True,
        timeout=15,
        env={"PATH": "/usr/bin:/bin", "HOME": str(Path(str(config_dir(environment))).parents[1])},
    ).stdout
    return dict(item.split("=", 1) for item in output.decode().split("\0") if "=" in item)


def read_url(environment: Mapping[str, str] | None = None) -> str:
    url = runtime_environment(environment).get("MATCHFORGE_RELEASE_READ_DATABASE_URL", "")
    if not url:
        raise AccessError("MATCHFORGE_RELEASE_READ_DATABASE_URL is not set in runtime.env")
    parts = urlsplit(url)
    if parts.username != READ_ROLE:
        raise AccessError(f"the read URL must use {READ_ROLE}, not {parts.username or 'no role'}")
    if parts.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise AccessError("the read URL must name the local operating server")
    if parts.path.lstrip("/") != OPERATING_DATABASE:
        raise AccessError(f"the read URL must name the {OPERATING_DATABASE} database")
    return url


def session_options(timeout_seconds: int) -> str:
    timeout = max(1, min(timeout_seconds, MAX_TIMEOUT_SECONDS))
    settings = {
        "default_transaction_read_only": "on",
        "statement_timeout": f"{timeout}s",
        "lock_timeout": "1s",
        "idle_in_transaction_session_timeout": f"{timeout}s",
        "jit": "off",
    }
    return " ".join(f"-c {key}={value}" for key, value in settings.items())


IDENTITY_SQL = """SELECT current_user, current_database(), r.rolsuper,
    r.rolcreaterole, r.rolcreatedb, r.rolbypassrls,
    current_setting('transaction_read_only'),
    EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'football')
FROM pg_roles r WHERE r.rolname = current_user"""


def verify_identity(row: Iterable[object] | None) -> None:
    if row is None:
        raise AccessError("the server did not report the session's role")
    user, database, superuser, createrole, createdb, bypassrls, read_only, football = row
    problems = []
    if user != READ_ROLE:
        problems.append(f"role is {user}, not {READ_ROLE}")
    if database != OPERATING_DATABASE:
        problems.append(f"database is {database}, not {OPERATING_DATABASE}")
    if superuser or createrole or createdb or bypassrls:
        problems.append("role has administrative attributes")
    if read_only != "on":
        problems.append("session is not read-only")
    if not football:
        problems.append("the football schema is missing")
    if problems:
        raise AccessError("refusing the operating read session: " + "; ".join(problems))


def run_sql(sql: str, timeout_seconds: int, row_limit: int, url: str | None = None) -> str:
    import psycopg

    if not sql.strip():
        raise AccessError("no SQL given on standard input")
    with psycopg.connect(
        url or read_url(),
        options=session_options(timeout_seconds),
        application_name=AGENT_APPLICATION,
        connect_timeout=5,
    ) as connection:
        verify_identity(connection.execute(IDENTITY_SQL).fetchone())
        cursor = connection.execute(sql.encode())
        if cursor.description is None:
            return f"{cursor.statusmessage}\n"
        names = [column.name for column in cursor.description]
        rows = cursor.fetchmany(row_limit + 1)
        lines = ["\t".join(names)]
        lines += [
            "\t".join("" if value is None else str(value) for value in row)
            for row in rows[:row_limit]
        ]
        if len(rows) > row_limit:
            lines.append(f"... stopped after {row_limit} rows (OPERATING_SQL_ROWS)")
        return "\n".join(lines) + "\n"


# --- one-time move and password rotation ------------------------------------


def write_owner_only(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        os.fchmod(handle, 0o600)
        with os.fdopen(handle, "w") as stream:
            stream.write(text)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _quote(value: str) -> str:
    return shlex.quote(value)


def split_env(primary_env: str) -> tuple[str, dict[str, str]]:
    """The primary .env without operating secrets, and the operating settings."""
    kept: list[str] = []
    moved: dict[str, str] = {}
    for line in primary_env.splitlines(keepends=True):
        match = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line.rstrip("\n"))
        key = match.group(1) if match else None
        if key in OPERATING_KEYS:
            value = match.group(2).strip() if match else ""
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            moved[key] = value
        if key in MOVED_KEYS:
            continue
        kept.append(line)
    return "".join(kept), moved


def development_placeholders(moved: Mapping[str, str]) -> str:
    """Settings a worktree copy may start its own stack with; they open nothing."""
    password = secrets.token_hex(16)
    user = moved.get("POSTGRES_USER", "football")
    database = moved.get("POSTGRES_DB", "football")
    port = moved.get("POSTGRES_PORT", "5432")
    url = f"postgresql://{user}:{password}@127.0.0.1:{port}/{database}?sslmode=disable"
    return (
        "\n# Development-only values: a worktree's loader replaces the port, and these\n"
        "# open no operating database. The operating credentials are in\n"
        "# ~/.config/matchforge/operating.env (scripts/operating_access.py).\n"
        f"POSTGRES_PASSWORD={password}\nDATABASE_URL={url}\n"
    )


RUNTIME_SOURCE = '. "$HOME/.config/matchforge/operating.env"'


def migrate_env(primary_env: Path, environment: Mapping[str, str] | None = None) -> list[str]:
    """Moves the operating settings out of the primary .env. Safe to run twice."""
    target = operating_env_path(environment)
    runtime = config_dir(environment) / "runtime.env"
    done: list[str] = []
    text = primary_env.read_text()
    remaining, moved = split_env(text)
    already = target.exists()
    if not already:
        if not moved.get("DATABASE_URL") or not moved.get("POSTGRES_PASSWORD"):
            raise AccessError(
                f"{primary_env} has no operating DATABASE_URL and POSTGRES_PASSWORD to move"
            )
        body = "".join(f"{key}={_quote(moved[key])}\n" for key in OPERATING_KEYS if key in moved)
        write_owner_only(
            target,
            "# Operating PostgreSQL settings (bootstrap role). Owner only; never copied\n"
            "# into a checkout. Read by scripts/load-env.sh and scripts/compose.sh in the\n"
            "# operating checkout and by runtime.env.\n" + body,
        )
        done.append(f"wrote {target}")
    owner_only(target)
    operating_text = target.read_text()
    owner = re.search(r"^MATCHFORGE_ADMIN_CLI_TOKEN=", operating_text, re.MULTILINE)
    if moved.get("MATCHFORGE_ADMIN_CLI_TOKEN") and not owner:
        operating_text += (
            f"MATCHFORGE_ADMIN_CLI_TOKEN={_quote(moved['MATCHFORGE_ADMIN_CLI_TOKEN'])}\n"
        )
        write_owner_only(target, operating_text)
        done.append(f"moved MATCHFORGE_ADMIN_CLI_TOKEN to {target}")
    if not re.search(rf"^{AGENT_TOKEN}=", operating_text, re.MULTILINE):
        write_owner_only(target, operating_text + f"{AGENT_TOKEN}={secrets.token_urlsafe(32)}\n")
        done.append(f"generated {AGENT_TOKEN} in {target}")
    if any(
        re.match(rf"\s*(?:export\s+)?{key}=", line)
        for line in text.splitlines()
        for key in MOVED_KEYS
    ):
        operating = read_assignments(target)
        if (
            moved.get("DATABASE_URL")
            and moved["DATABASE_URL"] != operating.get("DATABASE_URL")
            and not already
        ):
            raise AccessError("operating.env does not match the primary .env; resolve by hand")
        mode = primary_env.stat().st_mode & 0o777
        write_owner_only(
            primary_env, remaining.rstrip("\n") + "\n" + development_placeholders(moved)
        )
        primary_env.chmod(mode)
        done.append(f"removed {', '.join(MOVED_KEYS)} from {primary_env}")
    if runtime.exists():
        lines = runtime.read_text().splitlines()
        if RUNTIME_SOURCE not in lines:
            owner_only(runtime)
            write_owner_only(runtime, "\n".join([*lines, RUNTIME_SOURCE]) + "\n")
            done.append(f"{runtime} now sources operating.env after the primary .env")
    return done or ["nothing to do"]


def _replace_password(url: str, password: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or "127.0.0.1"
    netloc = f"{quote(parts.username or '', safe='')}:{quote(password, safe='')}@{host}"
    if parts.port:
        netloc += f":{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def rotate_bootstrap(
    environment: Mapping[str, str] | None = None, restart: bool = True
) -> list[str]:
    """New bootstrap password: database first, then the file, then the services."""
    import psycopg

    target = operating_env_path(environment)
    owner_only(target)
    current = read_assignments(target)
    user, url = current.get("POSTGRES_USER"), current.get("DATABASE_URL")
    if not user or not url:
        raise AccessError(f"{target} needs POSTGRES_USER and DATABASE_URL")
    password = secrets.token_urlsafe(32)
    statement = f"ALTER ROLE {user} PASSWORD '{password}'"
    # The local socket inside the container authenticates the bootstrap role
    # without its password, so the rotation never needs the old one.
    subprocess.run(
        [
            "docker",
            "exec",
            "-i",
            OPERATING_CONTAINER,
            "psql",
            "-X",
            "-q",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            user,
            "-d",
            current.get("POSTGRES_DB", OPERATING_DATABASE),
        ],
        input=statement.encode(),
        check=True,
        capture_output=True,
        timeout=30,
    )
    updated = {
        **current,
        "POSTGRES_PASSWORD": password,
        "DATABASE_URL": _replace_password(url, password),
    }
    lines = []
    for line in target.read_text().splitlines():
        match = re.match(r"([A-Za-z_][A-Za-z0-9_]*)=", line)
        if match and match.group(1) in ("POSTGRES_PASSWORD", "DATABASE_URL"):
            line = f"{match.group(1)}={_quote(updated[match.group(1)])}"
        lines.append(line)
    write_owner_only(target, "\n".join(lines) + "\n")
    with psycopg.connect(updated["DATABASE_URL"], connect_timeout=5) as connection:
        connection.execute("SELECT 1")
    done = [f"rotated the {user} password; {target} updated and verified over TCP"]
    if restart:
        uid = os.getuid()
        for label in SERVICE_LABELS:
            subprocess.run(
                ["launchctl", "kickstart", "-k", f"gui/{uid}/{label}"], check=True, timeout=30
            )
            done.append(f"restarted {label} so it reconnects with the new password")
    return done


# --- command line -----------------------------------------------------------


# Operational tasks an agent may start without the owner. Each one calls an
# Admin route that the API admits for the agent credential
# (go/api/internal/app/admin_agent_operations.go); the API, not this script,
# is the authorization boundary. Every route is idempotent or guarded by the run
# ledger, so a repeated or concurrent request joins or refuses the active run.
# Approvals, resolution apply, duplicate submit/reverse, storage, backup and
# release controls stay owner-only and are not listed.
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
DATE = r"\d{4}-\d{2}-\d{2}"
TASKS: dict[str, tuple[str, tuple[tuple[str, str], ...]]] = {
    "retry-sync-run": ("/v1/admin/sync-runs/{run_id}/retry", (("run_id", UUID),)),
    "retry-work": ("/v1/admin/work/{work_id}/retry", (("work_id", UUID),)),
    "retry-release-operation": (
        "/v1/admin/releases/operations/retry",
        (("operation_id", r"[a-z][a-z0-9-]{0,79}"), ("request_id", r"[0-9a-f]{32}")),
    ),
    "result-recovery": ("/v1/admin/sync/result-recovery", (("date", DATE),)),
    "settle-external-predictions": ("/v1/admin/sync/settle-external-predictions", ()),
    "retry-recoverable-mappings": ("/v1/admin/sync/retry-recoverable-mappings", ()),
    "forecast-refresh": ("/v1/admin/sync/forecast-refresh", (("date", DATE),)),
    "coverage-audit": ("/v1/admin/sync/coverage-audit", (("date", DATE),)),
    "rivalry-maintenance": ("/v1/admin/sync/rivalry-maintenance", ()),
}
REASON_LIMIT = 500


def task_request(name: str, values: Mapping[str, str]) -> tuple[str, dict[str, str]]:
    """The fixed route and JSON body of a listed task; anything else is refused."""
    if name not in TASKS:
        raise AccessError(f"unknown task {name!r}; listed tasks: {', '.join(sorted(TASKS))}")
    template, fields = TASKS[name]
    unknown = set(values) - {field for field, _ in fields}
    if unknown:
        raise AccessError(f"{name} does not take {', '.join(sorted(unknown))}")
    path_values: dict[str, str] = {}
    body: dict[str, str] = {}
    for field, pattern in fields:
        value = values.get(field, "")
        in_path = "{" + field + "}" in template
        if not value:
            if in_path or name == "retry-release-operation":
                raise AccessError(f"{name} needs {field}")
            continue
        if not re.fullmatch(pattern, value):
            raise AccessError(f"{field} {value!r} is not valid")
        (path_values if in_path else body)[field] = value
    return template.format(**path_values), body


def api_base(environment: Mapping[str, str]) -> str:
    address = environment.get("API_ADDR") or "127.0.0.1:8080"
    host, _, port = address.rpartition(":")
    if host.strip("[]") not in {"127.0.0.1", "localhost", "::1"} or not port.isdigit():
        raise AccessError("the API must listen on a loopback address")
    return f"http://{address}"


def run_task(
    name: str,
    values: Mapping[str, str],
    reason: str,
    *,
    dry_run: bool = False,
    environment: Mapping[str, str] | None = None,
    send: Any = None,
) -> dict[str, Any]:
    """Starts one listed task through the API with the agent credential."""
    if not reason.strip():
        raise AccessError("give --reason: it is recorded in the API audit log")
    path, body = task_request(name, values)
    plan: dict[str, Any] = {"task": name, "method": "POST", "path": path, "body": body}
    if dry_run:
        return {**plan, "dry_run": True}
    runtime = runtime_environment(environment)
    token = runtime.get(AGENT_TOKEN, "")
    if len(token) < 32:
        raise AccessError(f"{AGENT_TOKEN} is not configured; run migrate-env as the owner")
    request = urllib.request.Request(
        api_base(runtime) + path,
        data=json.dumps(body).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "X-MatchForge-Agent-Reason": reason.strip()[:REASON_LIMIT],
        },
    )
    opener = send or (lambda prepared: urllib.request.urlopen(prepared, timeout=30))
    try:
        with opener(request) as response:
            status, payload = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, payload = error.code, error.read()
    except urllib.error.URLError as error:
        raise AccessError(f"the API is not reachable: {error.reason}") from error
    try:
        result: Any = json.loads(payload or b"null")
    except ValueError:
        result = payload.decode(errors="replace")[:2000]
    if status == 403:
        raise AccessError(f"the API refused {name} for the agent credential")
    return {**plan, "status": status, "response": result}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("hook", help="Claude Code PreToolUse hook (JSON on stdin)")
    sql = commands.add_parser("sql", help="bounded read-only query (SQL on stdin)")
    sql.add_argument(
        "--timeout",
        type=int,
        default=int(os.environ.get("OPERATING_SQL_TIMEOUT") or DEFAULT_TIMEOUT_SECONDS),
    )
    sql.add_argument(
        "--rows", type=int, default=int(os.environ.get("OPERATING_SQL_ROWS") or DEFAULT_ROW_LIMIT)
    )
    migrate = commands.add_parser(
        "migrate-env", help="move operating settings out of the primary .env"
    )
    migrate.add_argument("--primary-env", type=Path, required=True)
    task = commands.add_parser("task", help="start one listed operational task through the API")
    task.add_argument("name", choices=sorted(TASKS))
    task.add_argument("values", nargs="*", metavar="FIELD=VALUE")
    task.add_argument("--reason", required=True)
    task.add_argument("--dry-run", action="store_true")
    rotate = commands.add_parser("rotate-bootstrap", help="rotate the bootstrap superuser password")
    rotate.add_argument("--no-restart", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.action == "hook":
            decision = hook(json.load(sys.stdin))
            if decision:
                print(json.dumps(decision))
            return 0
        if args.action == "sql":
            sys.stdout.write(run_sql(sys.stdin.read(), args.timeout, args.rows))
            return 0
        if args.action == "task":
            values = dict(item.split("=", 1) for item in args.values if "=" in item)
            if len(values) != len(args.values):
                raise AccessError("task values are FIELD=VALUE")
            result = run_task(args.name, values, args.reason, dry_run=args.dry_run)
            print(json.dumps(result, indent=2, default=str))
            return 0 if result.get("dry_run") or int(result["status"]) < 400 else 1
        if args.action == "migrate-env":
            print("\n".join(migrate_env(args.primary_env)))
            return 0
        print("\n".join(rotate_bootstrap(restart=not args.no_restart)))
        return 0
    except AccessError as error:
        print(f"operating access: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
