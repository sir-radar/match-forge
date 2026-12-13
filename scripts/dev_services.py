"""One development PostgreSQL and Redis server for every task worktree.

The servers run as Docker Compose project `mf-dev` (compose.dev.yaml). Each linked
worktree of the primary checkout gets, under a random id kept in its Git directory:

- a database `mf_dev_<folder>_<id>` owned by a login role of the same name. The role
  is not a superuser and no other worktree's role may connect to the database;
- a Redis user limited by the server to keys and channels named `mf:<id>:...`.

`scripts/compose.sh up` provisions both and writes the connection settings to
`matchforge-dev.env` in the worktree's Git directory, which scripts/compose-project.sh
loads. The record of which worktree owns what is `.local/dev-services/worktrees/<id>.json`
in the primary checkout, so it outlives the worktree.

Every command reaches the servers through `docker compose exec` in this project, never
through a connection URL, so nothing here can touch the operating database. Before a
database is dropped, its name, OID and ownership comment must all match the record.

Standard library only: scripts/compose.sh runs it before any environment exists.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "mf-dev"
POSTGRES_PORT = 15432
REDIS_PORT = 16380
ADMIN = "football"  # superuser of the development server only; the integration harness uses it
TEMPLATE_ROLE = "mf_dev_template"
TEMPLATES_KEPT = 2
ROLE_CONNECTIONS = 30
ENV_FILE = "matchforge-dev.env"
ID_FILE = "matchforge-dev-id"
MIGRATIONS = "infrastructure/migrations"
DATABASE_NAME = re.compile(r"mf_dev_[a-z0-9_]{1,24}_[0-9a-f]{12}")
WORKTREE_ID = re.compile(r"[0-9a-f]{12}")

CLEAR_NAMESPACE = (
    "local cursor, removed = '0', 0 repeat "
    "local page = redis.call('SCAN', cursor, 'MATCH', ARGV[1], 'COUNT', 1000) cursor = page[1] "
    "for _, key in ipairs(page[2]) do removed = removed + redis.call('UNLINK', key) end "
    "until cursor == '0' return removed"
)


class DevServicesError(RuntimeError):
    """Development services are unavailable or a safety check refused the operation."""


def git(path: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(path), *args], capture_output=True, text=True, timeout=60, check=False
    )
    if done.returncode:
        raise DevServicesError(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout.strip()


@dataclass
class Record:
    """What one worktree owns on the shared servers."""

    id: str
    path: str
    git_dir: str
    branch: str
    database: str
    oid: int
    password: str
    redis_password: str
    state: str  # PROVISIONING until the database is complete, then ACTIVE
    created_at: str

    @property
    def namespace(self) -> str:
        return f"mf:{self.id}:"

    @property
    def redis_user(self) -> str:
        return f"mf-{self.id}"

    @property
    def marker(self) -> str:
        return f"matchforge-dev-worktree:v1:{self.id}"


def linked_worktree(path: Path) -> tuple[Path, Path, Path]:
    """(worktree, its Git directory, primary checkout); refuses anything else."""
    top = Path(git(path, "rev-parse", "--show-toplevel")).resolve()
    git_dir = Path(git(top, "rev-parse", "--path-format=absolute", "--git-dir"))
    common = Path(git(top, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    if git_dir == common or common.name != ".git":
        raise DevServicesError(f"{top} is not a linked worktree of a primary checkout")
    return top, git_dir, common.parent


def migrations_digest(worktree: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted((worktree / MIGRATIONS).glob("*.sql")):
        digest.update(path.name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()[:12]


def utcnow() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def write_private(path: Path, text: str) -> None:
    """Atomic owner-only write; a crash leaves the old or the new file."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
        out.write(text)
        out.flush()
        os.fsync(out.fileno())
    temporary.replace(path)


class DevServices:
    def __init__(
        self,
        state: Path,
        project: str = PROJECT,
        postgres_port: int = POSTGRES_PORT,
        redis_port: int = REDIS_PORT,
    ) -> None:
        if not re.fullmatch(r"mf-dev(-test-[0-9a-f]+)?", project):
            raise DevServicesError(f"{project} is not a development services project")
        self.state, self.project = state, project
        self.postgres_port, self.redis_port = postgres_port, redis_port

    # -- server --------------------------------------------------------------

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.state / "lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def files(self, refresh: bool = False) -> None:
        """Write the server's definition and its generated credentials once."""
        if refresh or not (self.state / "compose.yaml").exists():
            write_private(
                self.state / "compose.yaml", (ROOT / "compose.dev.yaml").read_text("utf-8")
            )
        if not (self.state / "server.env").exists():
            write_private(
                self.state / "server.env",
                f"MF_DEV_PROJECT={self.project}\n"
                f"MF_DEV_POSTGRES_PASSWORD={secrets.token_hex(24)}\n"
                f"MF_DEV_REDIS_PASSWORD={secrets.token_hex(24)}\n"
                f"MF_DEV_POSTGRES_PORT={self.postgres_port}\n"
                f"MF_DEV_REDIS_PORT={self.redis_port}\n",
            )

    def server_env(self) -> dict[str, str]:
        lines = (self.state / "server.env").read_text("utf-8").splitlines()
        return dict(line.split("=", 1) for line in lines if "=" in line)

    def compose(
        self, *args: str, stdin: str | None = None, timeout: int = 300, check: bool = True
    ) -> str:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("MF_DEV_", "COMPOSE_"))}
        try:
            done = subprocess.run(
                [
                    str(ROOT / "scripts/dev-compose.sh"),
                    str(self.state),
                    self.project,
                    *args,
                ],
                input=stdin, capture_output=True, text=True, timeout=timeout, env=env, check=False,
            )  # fmt: skip
        except (OSError, subprocess.SubprocessError) as error:
            raise DevServicesError(f"Docker did not answer: {error}") from error
        if check and done.returncode:
            raise DevServicesError(
                f"{self.project} {args[0]} failed: {done.stderr.strip()[-600:] or done.returncode}"
            )
        return done.stdout.strip()

    def start(self) -> None:
        # Never recreates: another branch's definition must not replace a running server.
        self.files()
        self.compose("up", "-d", "--no-recreate", "--wait")
        self.verify_server()

    def restart(self) -> None:
        """Apply this checkout's compose.dev.yaml. Volumes, so databases, are kept."""
        self.files(refresh=True)
        self.compose("up", "-d", "--force-recreate", "--wait")
        self.verify_server()

    def verify_server(self) -> None:
        """The cluster must be the one this state directory was created with."""
        identity = self.sql("SELECT system_identifier FROM pg_control_system()")
        known = self.state / "cluster-id"
        if not known.exists():
            write_private(known, identity + "\n")
        elif known.read_text().strip() != identity:
            raise DevServicesError(
                f"{self.project} holds another PostgreSQL cluster than {known} records; "
                "nothing was changed. Restore its volume, or move that state directory away."
            )

    def sql(self, statement: str, database: str = "postgres", timeout: int = 300) -> str:
        return self.compose(
            "exec", "-T", "postgres", "psql", "-U", ADMIN, "-d", database, "-XqAt", "-v",
            "ON_ERROR_STOP=1", stdin=statement, timeout=timeout,
        )  # fmt: skip

    def redis(self, *args: str) -> str:
        # -e makes redis-cli fail on an error reply instead of printing it.
        return self.compose("exec", "-T", "redis", "redis-cli", "-e", *args)

    # -- records -------------------------------------------------------------

    def record_path(self, worktree_id: str) -> Path:
        if not WORKTREE_ID.fullmatch(worktree_id):
            raise DevServicesError(f"invalid worktree id {worktree_id!r}")
        return self.state / "worktrees" / f"{worktree_id}.json"

    def save(self, record: Record) -> None:
        write_private(self.record_path(record.id), json.dumps(asdict(record), indent=1) + "\n")

    def load(self, worktree_id: str) -> Record | None:
        try:
            value = json.loads(self.record_path(worktree_id).read_text("utf-8"))
        except FileNotFoundError:
            return None
        return Record(**{f.name: value[f.name] for f in fields(Record)})

    def records(self) -> list[Record]:
        found = (self.load(p.stem) for p in sorted((self.state / "worktrees").glob("*.json")))
        return [record for record in found if record]

    def owner(self, git_dir: Path) -> Record | None:
        """The record of the worktree with this Git directory. The id file goes with the
        worktree, so a new worktree at the same path never adopts the old one's database."""
        try:
            worktree_id = (git_dir / ID_FILE).read_text().strip()
        except FileNotFoundError:
            return None
        return self.load(worktree_id)

    # -- databases -----------------------------------------------------------

    def database(self, name: str) -> tuple[int, str] | None:
        """(OID, comment) of a database on the development server."""
        row = self.sql(
            "SELECT oid, coalesce(shobj_description(oid, 'pg_database'), '') "
            f"FROM pg_database WHERE datname = '{name}'"
        )
        oid, _, comment = row.partition("|")
        return (int(oid), comment) if row else None

    def owned_database(self, record: Record) -> bool:
        """Whether the record's database exists; refuses one it cannot prove is its own."""
        if not DATABASE_NAME.fullmatch(record.database) or not record.database.endswith(record.id):
            raise DevServicesError(f"{record.database!r} is not a worktree database name")
        found = self.database(record.database)
        if found is None:
            return False
        # While PROVISIONING the comment may not be written yet; the random id in the
        # name, recorded before the database was created, is the proof until then.
        unmarked = record.state == "PROVISIONING" and found[1] == ""
        if not unmarked and (found[1] != record.marker or record.oid not in (0, found[0])):
            raise DevServicesError(
                f"database {record.database} (OID {found[0]}) does not carry the ownership of "
                f"worktree {record.id}; it was not touched"
            )
        return True

    def drop_database(self, record: Record) -> None:
        if self.owned_database(record):
            name = record.database
            self.sql(
                f"ALTER DATABASE {name} WITH ALLOW_CONNECTIONS false;\n"
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                f"WHERE datname = '{name}';\n"
                f"DROP DATABASE {name} WITH (FORCE);"
            )
        if self.database(record.database) is not None:
            raise DevServicesError(f"database {record.database} still exists after the drop")
        self.sql(f"DROP ROLE IF EXISTS {record.database}")

    def migrate(self, worktree: Path, role: str, password: str, database: str) -> None:
        primary = self.state.parents[1]  # its .tools serves worktrees that have none yet
        goose = shutil.which("goose") or str(primary / ".tools/bin/goose")
        url = (
            f"postgresql://{role}:{password}@127.0.0.1:{self.postgres_port}/{database}"
            "?sslmode=disable"
        )
        try:
            done = subprocess.run(
                [goose, "-dir", str(worktree / MIGRATIONS), "postgres", url, "up"],
                capture_output=True, text=True, timeout=900, check=False,
            )  # fmt: skip
        except (OSError, subprocess.SubprocessError) as error:
            raise DevServicesError(f"migrations did not run: {type(error).__name__}") from error
        if done.returncode:
            raise DevServicesError(f"migrations failed: {done.stderr.strip()[-600:]}")

    def role(self, name: str, password: str) -> None:
        # The search path matches the operating role's, which applied migrations rely on.
        self.sql(
            f"SELECT 'CREATE ROLE {name}' WHERE NOT EXISTS "
            f"(SELECT 1 FROM pg_roles WHERE rolname = '{name}')\n\\gexec\n"
            f"ALTER ROLE {name} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
            f"CONNECTION LIMIT {ROLE_CONNECTIONS} PASSWORD '{password}';\n"
            f"ALTER ROLE {name} SET search_path = football, public;"
        )

    def template(self, worktree: Path) -> str | None:
        """The migrated template for exactly this worktree's migrations, building it when
        they are main's. Any other set of migrations gets no template."""
        digest = migrations_digest(worktree)
        name, marker = f"mf_template_{digest}", f"matchforge-dev-template:v1:{digest}"
        found = self.database(name)
        if found and found[1] == marker:
            return name
        try:
            changed = git(worktree, "status", "--porcelain", "--", MIGRATIONS)
            changed += git(worktree, "diff", "--name-only", "origin/main", "--", MIGRATIONS)
        except DevServicesError:
            return None
        if changed:
            return None
        password = secrets.token_hex(24)
        self.role(TEMPLATE_ROLE, password)
        # Without its marker a leftover from an interrupted build is incomplete.
        self.sql(
            f"DROP DATABASE IF EXISTS {name} WITH (FORCE);\n"
            f"CREATE DATABASE {name} OWNER {TEMPLATE_ROLE};\n"
            f"REVOKE CONNECT ON DATABASE {name} FROM PUBLIC;"
        )
        self.migrate(worktree, TEMPLATE_ROLE, password, name)
        self.sql(
            f"ALTER DATABASE {name} OWNER TO {ADMIN};\n"
            f"ALTER DATABASE {name} WITH ALLOW_CONNECTIONS false;\n"
            f"COMMENT ON DATABASE {name} IS '{marker}';"
        )
        self.sql(
            "SELECT format('DROP DATABASE %I', datname) FROM pg_database "
            r"WHERE datname LIKE 'mf\_template\_%' "
            f"ORDER BY oid DESC OFFSET {TEMPLATES_KEPT}\n\\gexec"
        )
        return name

    def create_database(self, record: Record, worktree: Path) -> None:
        name = record.database
        try:
            template = self.template(worktree)
        except DevServicesError as error:
            print(f"dev services: no migration template: {error}", file=sys.stderr)
            template = None
        self.drop_database(record)  # an interrupted earlier attempt
        self.role(name, record.password)
        self.sql(
            f"CREATE DATABASE {name}" + (f" TEMPLATE {template}" if template else "") + ";\n"
            f"REVOKE CONNECT ON DATABASE {name} FROM PUBLIC;\n"
            f"ALTER DATABASE {name} OWNER TO {name};\n"
            f"COMMENT ON DATABASE {name} IS '{record.marker}';"
        )
        if template:
            self.sql(f"REASSIGN OWNED BY {TEMPLATE_ROLE} TO {name}", database=name)
        found = self.database(name)
        assert found is not None
        record.oid, record.state = found[0], "ACTIVE"
        self.save(record)
        if not template:
            try:
                self.migrate(worktree, name, record.password, name)
            except DevServicesError as error:
                print(f"dev services: {error}\nFix it, then run make migrate.", file=sys.stderr)

    # -- worktrees -----------------------------------------------------------

    def provision(self, path: Path) -> Record:
        """Give the worktree its database, Redis user and settings; safe to repeat."""
        worktree, git_dir, _ = linked_worktree(path)
        with self.lock():
            self.start()
            record = self.owner(git_dir)
            if record is None:
                worktree_id = secrets.token_hex(6)
                slug = re.sub(r"[^a-z0-9]+", "_", worktree.name.lower()).strip("_")[:24]
                record = Record(
                    id=worktree_id, path=str(worktree), git_dir=str(git_dir), branch="",
                    database=f"mf_dev_{slug or 'worktree'}_{worktree_id}", oid=0,
                    password=secrets.token_hex(24), redis_password=secrets.token_hex(24),
                    state="PROVISIONING", created_at=utcnow(),
                )  # fmt: skip
                self.save(record)  # before anything exists, so no resource is ever unrecorded
                write_private(git_dir / ID_FILE, worktree_id + "\n")
            record.path = str(worktree)
            record.branch = git(worktree, "branch", "--show-current") or record.branch
            self.save(record)
            if record.state != "ACTIVE" or not self.owned_database(record):
                record.state, record.oid = "PROVISIONING", 0
                self.save(record)
                self.create_database(record, worktree)
            self.redis(
                "ACL", "SETUSER", record.redis_user, "reset", "on", f">{record.redis_password}",
                f"~{record.namespace}*", f"&{record.namespace}*",
                "+@all", "-@admin", "-@dangerous", "-@scripting", "+info", "+keys",
            )  # fmt: skip
            self.redis("ACL", "SAVE")
            write_private(git_dir / ENV_FILE, self.settings(record))
            return record

    def settings(self, record: Record) -> str:
        server = self.server_env()
        postgres = f"127.0.0.1:{self.postgres_port}"
        url = f"postgresql://{record.database}:{record.password}@{postgres}/{record.database}"
        values = {
            "POSTGRES_DB": record.database,
            "POSTGRES_USER": ADMIN,
            "POSTGRES_PASSWORD": server["MF_DEV_POSTGRES_PASSWORD"],
            "POSTGRES_PORT": self.postgres_port,
            "POSTGRES_ADDR": postgres,
            "DATABASE_URL": f"'{url}?sslmode=disable'",
            "REDIS_PORT": self.redis_port,
            "REDIS_ADDR": f"127.0.0.1:{self.redis_port}",
            "REDIS_USERNAME": record.redis_user,
            "REDIS_PASSWORD": record.redis_password,
            "REDIS_KEY_PREFIX": record.namespace,
            "MATCHFORGE_DEV_SERVICES_STATE": f"'{self.state}'",
        }
        return "".join(f"{name}={value}\n" for name, value in values.items())

    def release(self, record: Record) -> None:
        """Remove everything the worktree owns on the servers, then its record."""
        self.verify_server()
        self.drop_database(record)
        self.redis("ACL", "DELUSER", record.redis_user)  # also closes its connections
        self.redis("ACL", "SAVE")
        self.redis("EVAL", CLEAR_NAMESPACE, "0", f"{record.namespace}*")
        for name in (ENV_FILE, ID_FILE):
            path = Path(record.git_dir) / name
            # The Git directory may meanwhile belong to a new worktree at the same path.
            with contextlib.suppress(OSError):
                if (Path(record.git_dir) / ID_FILE).read_text().strip() == record.id:
                    path.unlink()
        self.record_path(record.id).unlink(missing_ok=True)

    def release_worktree(self, path: Path) -> str:
        _, git_dir, _ = linked_worktree(path)
        with self.lock():
            record = self.owner(git_dir)
            if record is None:
                return "This worktree has no development database."
            self.start()
            self.release(record)
        return f"Dropped {record.database} and Redis namespace {record.namespace}*."

    # -- integration runs ----------------------------------------------------

    def sweep_test_runs(self) -> list[str]:
        """Drop databases of integration runs whose owning process is gone. The harness
        (tests/integration/database_isolation.py) records each run and marks its databases."""
        dropped: list[str] = []
        for path in sorted((self.state / "test-runs").glob("*.json")):
            run = json.loads(path.read_text("utf-8"))
            if process_started(run["pid"]) == run["process_started"]:
                continue
            markers = [m for m in run["markers"] if re.fullmatch(r"[a-z0-9:-]+", m)]
            listed = ", ".join(f"'{marker}'" for marker in markers)
            names = self.sql(
                "SELECT datname FROM pg_database "
                f"WHERE shobj_description(oid, 'pg_database') IN ({listed or 'NULL'})"
            ).splitlines()
            for name in names:
                self.sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            dropped += names
            path.unlink()
        return dropped

    # -- diagnostics ---------------------------------------------------------

    def status(self) -> tuple[list[str], list[str]]:
        """(report lines, problems). Each problem names the command that fixes it."""
        if not (self.state / "server.env").exists():
            return ["Development services have not been started; run make up in a worktree."], []
        lines, problems = [], []
        running = self.compose("ps", "--format", "{{.Service}} {{.Status}}").splitlines()
        for service in ("postgres", "redis"):
            state = next((s for s in running if s.startswith(service + " ")), f"{service} stopped")
            lines.append(f"{self.project} {state}")
            if "(healthy)" not in state:
                problems.append(f"{state}: run make dev-services-restart")
        if problems:
            return lines, problems
        self.verify_server()
        used, limit = self.sql(
            "SELECT count(*), current_setting('max_connections') FROM pg_stat_activity "
            "WHERE backend_type = 'client backend'"
        ).split("|")
        lines.append(f"connections: {used} of {limit}")
        if int(used) > int(limit) * 0.8:
            problems.append(
                "connections are nearly exhausted: stop idle runs or lower test workers"
            )
        sizes = dict(
            row.split("|")
            for row in self.sql(
                "SELECT datname, pg_size_pretty(pg_database_size(oid)) FROM pg_database "
                "WHERE datname NOT IN ('postgres', 'template0', 'template1') ORDER BY datname"
            ).splitlines()
        )
        owned, unowned = self.ownership(sizes)
        return lines + owned, problems + unowned

    def ownership(self, sizes: dict[str, str]) -> tuple[list[str], list[str]]:
        """Databases by worktree, and every mismatch between records and databases."""
        lines, problems = [], []
        for record in self.records():
            size = sizes.pop(record.database, "missing")
            lines.append(f"{record.database}: {size}, {record.path}")
            if size == "missing":
                problems.append(f"{record.database} is missing: run make up in {record.path}")
            if self.owner(Path(record.git_dir)) != record or not Path(record.path).is_dir():
                problems.append(f"{record.database} has lost its worktree {record.path}")
        for name, size in sizes.items():
            lines.append(f"{name}: {size}")
            if DATABASE_NAME.fullmatch(name):
                problems.append(f"{name} has no record in {self.state}/worktrees")
        return lines, problems


def process_started(pid: int) -> str:
    """Start time of a live process, or "" when there is none."""
    done = subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, check=False
    )
    return " ".join(done.stdout.split())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Shared development PostgreSQL and Redis.")
    parser.add_argument("action", choices=("files", "up", "reset", "release", "restart", "status"))
    action = parser.parse_args(argv).action
    try:
        common = Path(git(ROOT, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        services = DevServices(common.parent / ".local" / "dev-services")
        if action == "files":
            services.files()
        elif action == "restart":
            with services.lock():
                services.restart()
            print(f"{PROJECT} restarted; databases kept.")
        elif action == "status":
            lines, problems = services.status()
            print("\n".join([*lines, *(f"PROBLEM {problem}" for problem in problems)]))
            return 1 if problems else 0
        elif action == "release":
            print(services.release_worktree(ROOT))
        else:
            if action == "reset":
                print(services.release_worktree(ROOT))
            with services.lock():
                if (services.state / "test-runs").is_dir():
                    services.start()
                    services.sweep_test_runs()
            record = services.provision(ROOT)
            print(f"{PROJECT}: database {record.database}, Redis namespace {record.namespace}*")
    except DevServicesError as error:
        print(f"dev services: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
