"""Guided, resumable setup, diagnostics and rollback for owner authorization.

`doctor` is read-only. `setup` runs the read-only preflight, then each step
in order. Every step first checks whether it is already done, so the command
is idempotent and resumes after any partial failure. Privileged steps run
through `sudo` and need the owner's macOS administrator approval. GitHub App
creation and installation, passkey enrollment and activation need the owner
in a browser or terminal. Nothing here prints a secret.

Isolation model (Issue #413): the delivery controller stays in the owner's
UID because it runs sandboxed local CI on PR code. Owner authority (the
independent GitHub App key, passkey database, pinned SSH key and TLS key)
moves to the `_matchforge` service account, which never runs PR code. The
GitHub ruleset makes its source-pinned check strictly required, so a stolen
delivery App credential cannot merge a high-risk change.
"""

from __future__ import annotations

import argparse
import base64
import html
import http.server
import json
import os
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPSConnection
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import Request, urlopen

from scripts.pr_assessment import GATE, REPOSITORY
from scripts.pr_authority import LABEL
from scripts.pr_controller import INDEPENDENT_GATE
from scripts.pr_github import AUTHORITY_PERMISSIONS
from scripts.pr_owner_cli import OwnerError, Paths, key_custody, require_owner_terminal

SERVICE = "_matchforge"
ROOT = Path("/Library/MatchForge/owner-auth")
STATE = ROOT / "state"
CODE = ROOT / "code"
RUNTIME = ROOT / "runtime"
PUBLIC_CERT = ROOT / "localhost.crt"
PLIST = Path("/Library/LaunchDaemons") / f"{LABEL}.plist"
ORIGIN = "https://localhost:8443"
DELIVERY_LABEL = "com.matchforge.pr-delivery"
MAIN_RULE = "Protect main"
RUNTIME_ENV = Path.home() / ".config/matchforge/runtime.env"
AUTHORITY_FILES = (
    "scripts/__init__.py",
    ".github/scripts/classify_makefile.py",
    "scripts/ci_selection.py",
    "scripts/pr_approval_ceremony.css",
    "scripts/pr_approval_ceremony.js",
    "scripts/pr_approval_html.py",
    "scripts/pr_approval_http.py",
    "scripts/pr_approval_view.py",
    "scripts/pr_assessment.py",
    "scripts/pr_authority.py",
    "scripts/pr_ci_window.py",
    "scripts/pr_local_ci.py",
    "scripts/pr_controller.py",
    "scripts/pr_follow_ups.py",
    "scripts/pr_github.py",
    "scripts/pr_owner_auth.py",
    "scripts/pr_passkey.py",
    "scripts/pr_policy.py",
    "scripts/pr_review.py",
    "scripts/release_operations.py",
    "scripts/release_risk.py",
    "scripts/release_sql.py",
    "schemas/contracts/pr-self-review.schema.json",
    "pyproject.toml",
    "uv.lock",
)
OK, INFO, OWNER, FAIL = "ok", "info", "OWNER", "FAIL"
VERIFY_APP = (
    "import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; "
    "from scripts.pr_github import App; "
    "App(Path(sys.argv[2]), authority=True).client({'metadata': 'read'})"
)


@dataclass(frozen=True)
class Finding:
    level: str
    name: str
    detail: str


def sh(*argv: str, check: bool = True, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=600, check=check, **kwargs)


def sudo(*argv: str, input_text: str | None = None) -> str:
    """Run one privileged command. sudo itself asks the owner for approval."""
    result = subprocess.run(
        ["sudo", *argv], input=input_text, capture_output=True, text=True, timeout=900
    )
    if result.returncode:
        raise OwnerError(f"`sudo {argv[0]}` failed: {result.stderr.strip()[:400]}")
    return result.stdout


def as_service(*argv: str, input_text: str | None = None) -> str:
    return sudo(
        "-u",
        SERVICE,
        "-H",
        "/usr/bin/env",
        "-i",
        "PATH=/usr/bin:/bin",
        *argv,
        input_text=input_text,
    )


def gh(*args: str, input_text: str | None = None) -> Any:
    result = subprocess.run(
        ["gh", "api", *args], input=input_text, capture_output=True, text=True, timeout=60
    )
    if result.returncode:
        raise OwnerError(f"GitHub API {args[0]} failed: {result.stderr.strip()[:300]}")
    return json.loads(result.stdout) if result.stdout.strip() else None


def service_uid() -> int | None:
    result = sh("id", "-u", SERVICE, check=False)
    return int(result.stdout) if result.returncode == 0 else None


def agent_uids() -> list[int]:
    """Human UIDs (>= 500) other than the service: every one may run agents."""
    rows = sh("dscl", ".", "-list", "/Users", "UniqueID").stdout.split("\n")
    uids = {
        int(parts[1])
        for parts in (row.split() for row in rows)
        if len(parts) == 2 and parts[1].isdigit()
    }
    service = service_uid()
    return sorted(uid for uid in uids | {os.getuid()} if uid >= 500 and uid != service)


def delivery_state(paths: Paths) -> Path:
    return paths.local / "pr-delivery"


def delivery_app_id(paths: Paths) -> int:
    return int(json.loads((delivery_state(paths) / "app.json").read_text())["id"])


def required_checks() -> list[dict[str, Any]]:
    rules = gh(f"repos/{REPOSITORY}/rules/branches/main")
    return [
        entry
        for rule in rules
        if rule["type"] == "required_status_checks"
        for entry in rule["parameters"]["required_status_checks"]
    ]


def launchd_running(domain: str, label: str) -> bool:
    probe = sh("launchctl", "print", f"{domain}/{label}", check=False)
    return probe.returncode == 0 and "state = running" in probe.stdout


def https_status() -> int | None:
    """Status of the protected origin with full certificate verification."""
    try:
        connection = HTTPSConnection(
            "localhost",
            8443,
            timeout=5,
            context=ssl.create_default_context(cafile=str(PUBLIC_CERT))
            if PUBLIC_CERT.is_file()
            else ssl.create_default_context(),
        )
        connection.request("GET", "/admin/approvals/status")
        return connection.getresponse().status
    except (OSError, ssl.SSLError):
        return None


def authority_settings() -> dict[str, Any] | None:
    try:
        raw = as_service("/bin/cat", str(STATE / "authority.json"))
    except OwnerError:
        return None
    return dict(json.loads(raw))


def delivery_pin(paths: Paths) -> dict[str, Any] | None:
    path = delivery_state(paths) / "owner-authorization.json"
    return dict(json.loads(path.read_text())) if path.is_file() else None


# -- doctor ---------------------------------------------------------------


def doctor(paths: Paths) -> list[Finding]:
    found: list[Finding] = []

    def add(level: str, name: str, detail: str) -> None:
        found.append(Finding(level, name, detail))

    uid = os.getuid()
    add(INFO, "agent-uids", f"coding agents and the delivery controller run as UIDs {agent_uids()}")
    if launchd_running(f"gui/{uid}", DELIVERY_LABEL):
        add(OK, "delivery", f"{DELIVERY_LABEL} running as UID {uid} (holds the delivery App only)")
    else:
        add(FAIL, "delivery", f"{DELIVERY_LABEL} is not running; routine delivery is stopped")
    if launchd_running(f"gui/{uid}", "com.matchforge.release-agent"):
        add(OK, "release-agent", "release agent running")
    else:
        add(FAIL, "release-agent", "release agent is not running; merges will not deploy")
    problems = key_custody(paths.owner_key(), paths.pinned_key())
    if problems:
        add(OWNER, "ssh-fallback", "; ".join(problems))
    else:
        add(
            OK,
            "ssh-fallback",
            f"{paths.owner_key()} matches the pinned key and needs owner presence",
        )
    try:
        repo = gh(f"repos/{REPOSITORY}")
        if repo.get("permissions", {}).get("admin"):
            add(
                OWNER,
                "github-admin",
                "this shell's GitHub credential has repository admin; coding "
                "agents must use a non-admin credential so they cannot edit rulesets",
            )
        checks = {(row["context"], row.get("integration_id")) for row in required_checks()}
        gate = [app for name, app in checks if name == GATE]
        add(OK if gate else FAIL, "gate-check", f"{GATE} required from App {gate or 'none'}")
        independent = [app for name, app in checks if name == INDEPENDENT_GATE]
        add(
            OK if independent else INFO,
            "owner-check",
            f"{INDEPENDENT_GATE} required from App {independent[0]}"
            if independent
            else f"{INDEPENDENT_GATE} is not required yet (SSH-only owner decisions)",
        )
    except OwnerError as error:
        add(FAIL, "github", str(error))
    service = service_uid()
    if service is None:
        add(INFO, "service-account", f"{SERVICE} not provisioned; passkeys are unavailable")
        return found
    add(OK if service not in agent_uids() else FAIL, "service-account", f"{SERVICE} UID {service}")
    running = launchd_running("system", LABEL)
    add(OK if running else FAIL, "authority", f"{LABEL} {'running' if running else 'not running'}")
    code = https_status()
    add(
        OK if code in {401, 403} else FAIL,
        "https",
        f"{ORIGIN} answered {code} with verified TLS"
        if code
        else f"{ORIGIN} unreachable or certificate not trusted",
    )
    pin = delivery_pin(paths)
    add(
        OK if pin else INFO,
        "delivery-pin",
        f"delivery consumes the authority check in {pin['mode']} mode"
        if pin
        else "delivery does not consume the authority check yet",
    )
    return found


def print_findings(found: list[Finding]) -> int:
    for item in found:
        print(f"  [{item.level:>5}] {item.name:<16} {item.detail}")
    owner = [item for item in found if item.level == OWNER]
    if owner:
        print("\nOwner actions:")
        for item in owner:
            print(f"  - {item.detail}")
    return 1 if any(item.level == FAIL for item in found) else 0


# -- setup steps ----------------------------------------------------------


class Setup:
    def __init__(self, paths: Paths) -> None:
        self.paths = paths
        self.record = paths.root / "setup.json"

    def progress(self) -> dict[str, Any]:
        return dict(json.loads(self.record.read_text())) if self.record.is_file() else {}

    def mark(self, step: str, **values: Any) -> None:
        state = self.progress()
        state[step] = {"at": int(time.time()), **values}
        self.paths.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.record.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")

    def steps(self) -> list[tuple[str, Callable[[], bool], Callable[[], None]]]:
        return [
            ("service account", lambda: service_uid() is not None, self.create_service),
            ("protected directories", self.directories_ready, self.create_directories),
            ("trusted code", self.code_current, self.install_code),
            ("locked runtime", self.runtime_current, self.install_runtime),
            ("pinned owner key", self.key_pinned, self.pin_key),
            ("localhost TLS", self.tls_ready, self.install_tls),
            ("Owner Authorization App", self.app_ready, self.create_app),
            ("authority config", lambda: authority_settings() is not None, self.write_config),
            ("authority service", lambda: launchd_running("system", LABEL), self.start_service),
            ("delivery controller at main", self.delivery_current, self.reinstall_delivery),
            ("delivery shadow pin", lambda: delivery_pin(self.paths) is not None, self.pin_shadow),
            ("passkey enrollment", self.enrolled, self.guide_enrollment),
        ]

    def run(self) -> int:
        for name, done, apply in self.steps():
            if done():
                print(f"  [   ok] {name}")
                continue
            print(f"  [  ...] {name}")
            apply()
            if not done():
                print(
                    f"  [ STOP] {name} is not complete yet. Rerun `make owner-auth-setup` after it."
                )
                return 4
            self.mark(name)
            print(f"  [   ok] {name}")
        print("\nSetup complete in shadow mode. Verify with `make owner-auth-doctor`, then run")
        print(
            "`make owner-auth-setup ACTIVATE=1` after a routine PR shows a passing "
            f"{INDEPENDENT_GATE} check."
        )
        return 0

    # service account and directories
    def create_service(self) -> None:
        used = {
            int(line.split()[-1])
            for line in sh("dscl", ".", "-list", "/Users", "UniqueID").stdout.splitlines()
            if line.split()[-1].isdigit()
        }
        groups = {
            int(line.split()[-1])
            for line in sh("dscl", ".", "-list", "/Groups", "PrimaryGroupID").stdout.splitlines()
            if line.split()[-1].isdigit()
        }
        uid = next(n for n in range(450, 500) if n not in used and n not in groups)
        print(
            f"    Creating hidden role account {SERVICE} (UID {uid}); macOS asks for your password."
        )
        sudo("dscl", ".", "-create", f"/Groups/{SERVICE}", "PrimaryGroupID", str(uid))
        sudo("dscl", ".", "-create", f"/Groups/{SERVICE}", "Password", "*")
        record = f"/Users/{SERVICE}"
        for key, value in (
            ("UniqueID", str(uid)),
            ("PrimaryGroupID", str(uid)),
            ("UserShell", "/usr/bin/false"),
            ("NFSHomeDirectory", "/var/empty"),
            ("RealName", "MatchForge owner authorization"),
            ("Password", "*"),
            ("IsHidden", "1"),
        ):
            sudo("dscl", ".", "-create", record, key, value)

    def directories_ready(self) -> bool:
        probe = sh("stat", "-f", "%Su %Lp", str(ROOT), str(STATE), check=False)
        return probe.returncode == 0 and probe.stdout.split("\n")[:2] == [
            "root 755",
            f"{SERVICE} 700",
        ]

    def create_directories(self) -> None:
        for path in (ROOT.parent, ROOT, CODE):
            sudo("mkdir", "-p", str(path))
            sudo("chown", "root:wheel", str(path))
            sudo("chmod", "755", str(path))
        sudo("mkdir", "-p", str(STATE))
        sudo("chown", f"{SERVICE}:{SERVICE}", str(STATE))
        sudo("chmod", "700", str(STATE))

    # code and runtime from the exact remote main commit
    def main_sha(self) -> str:
        return str(gh(f"repos/{REPOSITORY}/git/ref/heads/main")["object"]["sha"])

    def code_current(self) -> bool:
        current = CODE / "current"
        return current.is_symlink() and os.readlink(current) == self.main_sha()

    def install_code(self) -> None:
        sha = self.main_sha()
        with tempfile.TemporaryDirectory(prefix="matchforge-owner-code-") as work:
            repo = Path(work) / "repo.git"
            sh("git", "init", "--bare", "--quiet", str(repo))
            token = sh("gh", "auth", "token").stdout.strip()
            basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
            env = {
                **os.environ,
                "GIT_CONFIG_COUNT": "2",
                "GIT_CONFIG_KEY_0": "http.https://github.com/.extraHeader",
                "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
                "GIT_CONFIG_KEY_1": "transfer.fsckObjects",
                "GIT_CONFIG_VALUE_1": "true",
                "GIT_TERMINAL_PROMPT": "0",
            }
            sh(
                "git",
                "-C",
                str(repo),
                "-c",
                "credential.helper=",
                "fetch",
                "--quiet",
                "--depth=1",
                f"https://github.com/{REPOSITORY}.git",
                sha,
                env=env,
            )
            out = Path(work) / sha
            for relative in AUTHORITY_FILES:
                target = out / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(
                    subprocess.check_output(
                        ["git", "-C", str(repo), "show", f"{sha}:{relative}"], timeout=30
                    )
                )
            sudo("rm", "-rf", str(CODE / sha))
            sudo("ditto", str(out), str(CODE / sha))
            sudo("chown", "-R", "root:wheel", str(CODE / sha))
            sudo("chmod", "-R", "go-w", str(CODE / sha))
            sudo("ln", "-sfh", sha, str(CODE / "current"))
        print(f"    Installed authority code from main {sha}.")

    def lock_digest(self) -> str:
        return sh("shasum", "-a", "256", str(CODE / "current/uv.lock")).stdout.split()[0]

    def runtime_current(self) -> bool:
        marker = RUNTIME / "uv.lock.sha256"
        return (
            (RUNTIME / "bin/python").is_file()
            and marker.is_file()
            and marker.read_text().strip() == self.lock_digest()
        )

    def install_runtime(self) -> None:
        uv = shutil.which("uv")
        if uv is None:
            raise OwnerError("Install uv first (https://docs.astral.sh/uv/)")
        source = (CODE / "current").resolve()
        with tempfile.TemporaryDirectory(prefix="matchforge-owner-runtime-") as work:
            requirements = Path(work) / "requirements.txt"
            sh(
                uv,
                "export",
                "--frozen",
                "--no-dev",
                "--no-emit-project",
                "--project",
                str(source),
                "-o",
                str(requirements),
            )
            env = ["/usr/bin/env", f"UV_PYTHON_INSTALL_DIR={ROOT / 'python'}", "UV_NO_CACHE=1"]
            sudo(
                *env,
                uv,
                "venv",
                "--quiet",
                "--clear",
                "--managed-python",
                "--python",
                "3.13",
                str(RUNTIME),
            )
            sudo(
                *env,
                uv,
                "pip",
                "install",
                "--quiet",
                "--python",
                str(RUNTIME / "bin/python"),
                "--require-hashes",
                "--no-deps",
                "-r",
                str(requirements),
            )
        sudo("tee", str(RUNTIME / "uv.lock.sha256"), input_text=self.lock_digest() + "\n")
        sudo("chown", "-R", "root:wheel", str(RUNTIME), str(ROOT / "python"))
        sudo("chmod", "-R", "go-w", str(RUNTIME), str(ROOT / "python"))

    # owner key, TLS, App and configuration inside the service state
    def key_pinned(self) -> bool:
        try:
            pinned = as_service("/bin/cat", str(STATE / "owner-approval.pub")).split()[:2]
        except OwnerError:
            return False
        return pinned == self.paths.pinned_key().read_text().split()[:2]

    def pin_key(self) -> None:
        key = self.paths.pinned_key().read_text().split()[:2]
        as_service(
            "/bin/sh",
            "-c",
            f"umask 077; cat > {STATE / 'owner-approval.pub'}",
            input_text=" ".join(key) + "\n",
        )

    def tls_ready(self) -> bool:
        try:
            as_service(
                "/usr/bin/openssl",
                "x509",
                "-checkend",
                str(30 * 86400),
                "-noout",
                "-in",
                str(STATE / "localhost.crt"),
            )
        except OwnerError:
            return False
        return (
            PUBLIC_CERT.is_file()
            and sh(
                "security",
                "verify-cert",
                "-c",
                str(PUBLIC_CERT),
                "-p",
                "ssl",
                "-s",
                "localhost",
                check=False,
            ).returncode
            == 0
        )

    def install_tls(self) -> None:
        as_service(
            "/bin/sh",
            "-c",
            "umask 077; /usr/bin/openssl req -x509 -newkey ec "
            "-pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 397 -subj /CN=localhost "
            "-addext subjectAltName=DNS:localhost -addext extendedKeyUsage=serverAuth "
            "-addext basicConstraints=critical,CA:FALSE "
            f"-keyout {STATE / 'localhost.key'} -out {STATE / 'localhost.crt'} 2>/dev/null",
        )
        certificate = as_service("/bin/cat", str(STATE / "localhost.crt"))
        sudo("tee", str(PUBLIC_CERT), input_text=certificate)
        sudo("chmod", "644", str(PUBLIC_CERT))
        print("    Trusting the localhost certificate for TLS in the System keychain.")
        sudo(
            "security",
            "add-trusted-cert",
            "-d",
            "-r",
            "trustAsRoot",
            "-p",
            "ssl",
            "-k",
            "/Library/Keychains/System.keychain",
            str(PUBLIC_CERT),
        )
        self.trust_for_web()

    def trust_for_web(self) -> None:
        """Let the Next.js server verify the protected origin (no verification bypass)."""
        line = f"NODE_EXTRA_CA_CERTS={PUBLIC_CERT}"
        existing = RUNTIME_ENV.read_text() if RUNTIME_ENV.is_file() else ""
        if line not in existing.splitlines():
            with RUNTIME_ENV.open("a") as handle:
                handle.write(
                    ("" if existing.endswith("\n") or not existing else "\n") + line + "\n"
                )
            sh("launchctl", "kickstart", "-k", f"gui/{os.getuid()}/com.matchforge.web", check=False)

    def app_ready(self) -> bool:
        try:
            as_service(
                str(RUNTIME / "bin/python"),
                "-I",
                "-c",
                VERIFY_APP,
                str(CODE / "current"),
                str(STATE),
            )
        except OwnerError:
            return False
        return True

    def create_app(self) -> None:
        exists = sh("sudo", "test", "-f", str(STATE / "app.pem"), check=False).returncode == 0
        if not exists:
            created = manifest_flow()
            as_service(
                "/bin/sh",
                "-c",
                f"umask 077; cat > {STATE / 'app.pem'}",
                input_text=created.pop("pem"),
            )
            as_service(
                "/bin/sh",
                "-c",
                f"umask 077; cat > {STATE / 'app.json'}",
                input_text=json.dumps(created) + "\n",
            )
            slug = created["slug"]
        else:
            slug = json.loads(as_service("/bin/cat", str(STATE / "app.json")))["slug"]
        url = f"https://github.com/apps/{slug}/installations/new"
        print(
            f"    OWNER: install the App on {REPOSITORY} only ('Only select repositories'): {url}"
        )
        webbrowser.open(url)
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline and not self.app_ready():
            time.sleep(10)

    def write_config(self) -> None:
        settings = {
            "origin": ORIGIN,
            "owner_handle": base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode(),
            "agent_uids": agent_uids(),
            "api": "http://127.0.0.1:8080",
            "admin_origin": os.environ.get("WEB_ORIGIN", "http://127.0.0.1:3000"),
            "delivery_app_id": delivery_app_id(self.paths),
        }
        as_service(
            "/bin/sh",
            "-c",
            f"umask 077; cat > {STATE / 'authority.json'}",
            input_text=json.dumps(settings, indent=2) + "\n",
        )

    def start_service(self) -> None:
        release_state = Path.home() / ".local/share/matchforge/state.json"
        if not release_state.is_file():
            release_state = self.paths.local / "release-agent/state.json"
        plist = {
            "Label": LABEL,
            "UserName": SERVICE,
            "GroupName": SERVICE,
            "ProgramArguments": [
                str(RUNTIME / "bin/python"),
                "-E",
                "-s",
                "-m",
                "scripts.pr_authority",
                "--state",
                str(STATE),
                "--release-state",
                str(release_state),
            ],
            "WorkingDirectory": str(CODE / "current"),
            "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": "/var/empty"},
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 30,
            "Umask": 0o077,
            "StandardOutPath": str(STATE / "service.log"),
            "StandardErrorPath": str(STATE / "service.log"),
        }
        import plistlib

        sudo("tee", str(PLIST), input_text=plistlib.dumps(plist).decode())
        sudo("chown", "root:wheel", str(PLIST))
        sudo("chmod", "644", str(PLIST))
        sh("sudo", "launchctl", "bootout", f"system/{LABEL}", check=False)
        sudo("launchctl", "bootstrap", "system", str(PLIST))
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and https_status() is None:
            time.sleep(3)
        if https_status() is None:
            log = sh("sudo", "tail", "-5", str(STATE / "service.log"), check=False).stdout
            raise OwnerError(f"The authority did not start. Last log lines:\n{log}")

    def delivery_plist(self) -> dict[str, Any]:
        import plistlib

        path = Path.home() / "Library/LaunchAgents" / f"{DELIVERY_LABEL}.plist"
        return dict(plistlib.loads(path.read_bytes()))

    def delivery_current(self) -> bool:
        return Path(self.delivery_plist()["WorkingDirectory"]).name == self.main_sha()

    def reinstall_delivery(self) -> None:
        """Reinstall the delivery controller from exact main (the documented update path)."""
        args = self.delivery_plist()["ProgramArguments"]
        options = dict(zip(args[3::2], args[4::2], strict=False))
        command = [
            sys.executable,
            "-m",
            "scripts.install_pr_delivery",
            "--state",
            options["--state"],
            "--release-state",
            options["--release-state"],
            "--python",
            args[0],
        ]
        if "--ci-window" in options:
            command += ["--ci-window", options["--ci-window"]]
        sh(*command, cwd=Path(__file__).resolve().parents[1])

    def pin_shadow(self) -> None:
        settings = authority_settings() or {}
        app = json.loads(as_service("/bin/cat", str(STATE / "app.json")))
        if settings.get("delivery_app_id") == app["id"]:
            raise OwnerError("The Owner Authorization App must differ from the delivery App")
        path = delivery_state(self.paths) / "owner-authorization.json"
        path.write_text(json.dumps({"app_id": app["id"], "mode": "shadow"}) + "\n")
        path.chmod(0o600)
        sh("launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{DELIVERY_LABEL}", check=False)

    def enrolled(self) -> bool:
        try:
            count = as_service(
                "/usr/bin/sqlite3",
                str(STATE / "passkeys.sqlite3"),
                "SELECT COUNT(*) FROM credentials WHERE revoked IS NULL",
            )
        except OwnerError:
            return False
        return count.strip().isdigit() and int(count) > 0

    def guide_enrollment(self) -> None:
        print(
            "    OWNER: enroll Touch ID/passkey (one time):\n"
            "      1. Open http://127.0.0.1:3000/admin/approvals, then Manage owner passkeys.\n"
            "      2. Enroll and confirm with Touch ID; copy the displayed message.\n"
            "      3. Run `make owner-sign-enrollment` here, then paste the signature into Admin."
        )
        webbrowser.open("http://127.0.0.1:3000/admin/approvals")

    # activation and rollback ---------------------------------------------
    def activate(self) -> int:
        require_owner_terminal()
        pin = delivery_pin(self.paths)
        if pin is None:
            raise OwnerError("Finish `make owner-auth-setup` first")
        app_id = int(pin["app_id"])
        if not self.shadow_verified(app_id):
            raise OwnerError(
                f"No passing {INDEPENDENT_GATE} check from App {app_id} on a current PR head yet"
            )
        problems = [item for item in doctor(self.paths) if item.level == FAIL]
        if problems:
            raise OwnerError(
                "Doctor reports failures: " + "; ".join(item.detail for item in problems)
            )
        pause = delivery_state(self.paths) / "pause"
        pause.touch()
        try:
            ruleset = self.main_ruleset()
            snapshot = self.paths.root / "ruleset-before-activation.json"
            if not snapshot.exists():
                snapshot.write_text(json.dumps(ruleset, indent=2) + "\n")
            body = {
                key: ruleset[key]
                for key in ("name", "target", "enforcement", "bypass_actors", "conditions", "rules")
            }
            for rule in body["rules"]:
                if rule["type"] == "required_status_checks":
                    params = rule["parameters"]
                    params["strict_required_status_checks_policy"] = True
                    params["required_status_checks"] = [
                        c
                        for c in params["required_status_checks"]
                        if c["context"] != INDEPENDENT_GATE
                    ] + [{"context": INDEPENDENT_GATE, "integration_id": app_id}]
            gh(
                "--method",
                "PUT",
                f"repos/{REPOSITORY}/rulesets/{ruleset['id']}",
                "--input",
                "-",
                input_text=json.dumps(body),
            )
            if {"context": INDEPENDENT_GATE, "integration_id": app_id} not in [
                {"context": c["context"], "integration_id": c.get("integration_id")}
                for c in required_checks()
            ]:
                raise OwnerError(
                    "Read-back of the required owner check failed; delivery stays paused"
                )
            path = delivery_state(self.paths) / "owner-authorization.json"
            path.write_text(json.dumps({"app_id": app_id, "mode": "active"}) + "\n")
            sh("launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{DELIVERY_LABEL}")
        except Exception:
            print(
                "Activation stopped with delivery paused. Run `make owner-auth-doctor`, then rerun "
                "activation or `make owner-auth-rollback`.",
                file=sys.stderr,
            )
            raise
        pause.unlink()
        self.mark("activation", app_id=app_id)
        print(f"Activated: {INDEPENDENT_GATE} from App {app_id} is strictly required on main.")
        return 0

    def main_ruleset(self) -> dict[str, Any]:
        rows = [row for row in gh(f"repos/{REPOSITORY}/rulesets") if row["name"] == MAIN_RULE]
        if len(rows) != 1:
            raise OwnerError(f"Expected exactly one '{MAIN_RULE}' ruleset")
        return dict(gh(f"repos/{REPOSITORY}/rulesets/{rows[0]['id']}"))

    def shadow_verified(self, app_id: int) -> bool:
        for pull in gh(f"repos/{REPOSITORY}/pulls?state=open&base=main&per_page=20"):
            runs = gh(
                f"repos/{REPOSITORY}/commits/{pull['head']['sha']}/check-runs"
                f"?check_name={quote(INDEPENDENT_GATE)}"
            )
            if any(
                run["app"]["id"] == app_id and run["conclusion"] == "success"
                for run in runs["check_runs"]
            ):
                return True
        return False

    def rollback(self) -> int:
        """Return to delivery-verified SSH decisions without weakening other checks."""
        require_owner_terminal()
        pause = delivery_state(self.paths) / "pause"
        pause.touch()
        ruleset = self.main_ruleset()
        body = {
            key: ruleset[key]
            for key in ("name", "target", "enforcement", "bypass_actors", "conditions", "rules")
        }
        for rule in body["rules"]:
            if rule["type"] == "required_status_checks":
                params = rule["parameters"]
                params["required_status_checks"] = [
                    c for c in params["required_status_checks"] if c["context"] != INDEPENDENT_GATE
                ]
        if any(c["context"] == INDEPENDENT_GATE for c in required_checks()):
            gh(
                "--method",
                "PUT",
                f"repos/{REPOSITORY}/rulesets/{ruleset['id']}",
                "--input",
                "-",
                input_text=json.dumps(body),
            )
        if not any(c["context"] == GATE for c in required_checks()):
            raise OwnerError(f"{GATE} is no longer required; delivery stays paused")
        pin = delivery_state(self.paths) / "owner-authorization.json"
        if pin.exists():
            pin.rename(pin.with_suffix(".json.rolled-back"))
        sh("launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{DELIVERY_LABEL}")
        pause.unlink()
        print(
            "Rolled back to SSH-only owner decisions verified by the delivery controller. "
            "The authority service and passkey database are preserved."
        )
        return 0


def manifest_flow() -> dict[str, Any]:
    """Create the independent App with GitHub's manifest flow; returns id, slug and pem."""
    state = secrets.token_urlsafe(24)
    result: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            url = urlsplit(self.path)
            if url.path == "/":
                manifest = {
                    "name": f"MatchForge Owner Authorization {secrets.token_hex(2)}",
                    "url": f"https://github.com/{REPOSITORY}",
                    "hook_attributes": {"url": "https://example.invalid/", "active": False},
                    "redirect_url": f"http://127.0.0.1:{server.server_port}/callback",
                    "public": False,
                    "default_permissions": {k: v for k, v in AUTHORITY_PERMISSIONS.items()},
                    "default_events": [],
                }
                escaped = html.escape(json.dumps(manifest), quote=True)
                page = (
                    "<!doctype html><meta charset=utf-8><title>MatchForge</title>"
                    f"<form method=post action='https://github.com/settings/apps/new?state={state}'>"
                    f"<input type=hidden name=manifest value='{escaped}'>"
                    "<p>Create the independent MatchForge Owner Authorization App.</p>"
                    "<button>Continue to GitHub</button></form>"
                )
                self.reply(page)
            elif url.path == "/callback":
                query = parse_qs(url.query)
                if query.get("state") == [state] and query.get("code"):
                    result["code"] = query["code"][0]
                    self.reply("<p>Done. Return to the terminal.</p>")
                else:
                    self.reply("<p>Unexpected callback.</p>")
            else:
                self.send_error(404)

        def reply(self, page: str) -> None:
            body = page.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"    OWNER: create the Owner Authorization App in your browser: {url}")
    webbrowser.open(url)
    deadline = time.monotonic() + 900
    while "code" not in result and time.monotonic() < deadline:
        time.sleep(1)
    server.shutdown()
    if "code" not in result:
        raise OwnerError("GitHub App creation timed out; rerun setup")
    request = Request(
        f"https://api.github.com/app-manifests/{result['code']}/conversions",
        method="POST",
        headers={"Accept": "application/vnd.github+json"},
    )
    with urlopen(request, timeout=30) as response:  # noqa: S310 - fixed GitHub URL
        created = json.loads(response.read())
    return {"id": int(created["id"]), "slug": str(created["slug"]), "pem": str(created["pem"])}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", type=Path, required=True)
    parser.add_argument("command", choices=("doctor", "setup", "activate", "rollback"))
    args = parser.parse_args()
    paths = Paths(args.local.absolute())
    try:
        if args.command == "doctor":
            print("Owner authorization doctor (read-only)")
            raise SystemExit(print_findings(doctor(paths)))
        setup = Setup(paths)
        if args.command == "setup":
            require_owner_terminal()
            print("Preflight (read-only)")
            print_findings(doctor(paths))
            print("\nSetup")
            code = setup.run()
        elif args.command == "activate":
            code = setup.activate()
        else:
            code = setup.rollback()
    except OwnerError as error:
        print(f"owner-auth: {error}", file=sys.stderr)
        code = 2
    raise SystemExit(code)


if __name__ == "__main__":
    main()
