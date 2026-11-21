"""Owner commands for MatchForge high-risk PR authorization (Issue #413).

`approve`/`reject` are the SSH fallback adapter of the single owner policy in
`scripts.pr_owner_auth`: they compute the same exact review scope as the
controller and Admin, show it, require a typed confirmation on the terminal
and an owner-present SSH signature, then publish it and report the gate.
`status` and `doctor` are read-only. `setup` lives in `scripts.pr_owner_setup`.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts.pr_assessment import GATE, MAIN, REPOSITORY, Blocked
from scripts.pr_controller import INDEPENDENT_GATE
from scripts.pr_github import GitHub, GitHubError
from scripts.pr_owner_auth import OwnerAuthority, ssh_comment, ssh_message
from scripts.pr_passkey import Kind, ReviewScope
from scripts.pr_policy import OwnerDecisions
from scripts.pr_review import read_review

NAMESPACE = "matchforge-delivery"
AGENT_ENVIRONMENT = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CODEX_SANDBOX", "CODEX_HOME")
WAIT_SECONDS = 180


class OwnerError(RuntimeError):
    """A precondition for an owner ceremony is not met."""


@dataclass(frozen=True)
class Paths:
    local: Path

    @property
    def root(self) -> Path:
        return self.local / "owner-auth"

    @property
    def config(self) -> Path:
        return self.root / "config.json"

    @property
    def mirror(self) -> Path:
        return self.root / "mirror.git"

    def settings(self) -> dict[str, Any]:
        if self.config.is_file():
            return dict(json.loads(self.config.read_text()))
        return {}

    def owner_key(self) -> Path:
        configured = os.environ.get("OWNER_KEY") or self.settings().get("owner_key")
        return Path(configured or Path.home() / ".ssh/matchforge_owner_approval").expanduser()

    def pinned_key(self) -> Path:
        configured = self.settings().get("pinned_public_key")
        if configured:
            return Path(configured)
        return self.local / "pr-delivery" / "owner-approval.pub"


def gh_client() -> GitHub:
    token = subprocess.run(
        ["gh", "auth", "token"], capture_output=True, text=True, timeout=15, check=False
    ).stdout.strip()
    if not token:
        raise OwnerError("Sign in with `gh auth login` to read the pull request")
    return GitHub(token)


def mirror(path: Path) -> Path:
    if not (path / "HEAD").is_file():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        subprocess.run(["git", "init", "--bare", "--quiet", str(path)], check=True, timeout=30)
    return path


def current_scope(read: GitHub, tree: Any, number: int) -> tuple[ReviewScope, dict[str, Any], Any]:
    """Compute the exact review scope exactly as the controller does."""
    base = str(read.get(f"/git/ref/heads/{MAIN}")["object"]["sha"])
    read.git_fetch(tree.path, f"refs/heads/{MAIN}")
    pull = read.get(f"/pulls/{number}")
    comments = list(read.pages(f"/issues/{number}/comments"))
    review = read_review(read, tree, pull, base, comments)
    if review.risk != "HIGH":
        raise OwnerError(f"PR #{number} is ROUTINE and needs no owner decision")
    details = review.details(tree)
    scope = review.scope(base, details)
    return scope, {**details, **review.links()}, comments


# -- owner presence -------------------------------------------------------


def key_custody(key: Path, pinned: Path) -> list[str]:
    """Return the reasons the key cannot provide owner-present signing."""
    problems = []
    public = key.with_name(key.name + ".pub")
    if not key.is_file() or not public.is_file():
        return [f"Owner signing key {key} (and .pub) not found; set OWNER_KEY"]
    kind, blob = public.read_text().split()[:2]
    if not pinned.is_file() or pinned.read_text().split()[:2] != [kind, blob]:
        problems.append("Owner key does not match the controller's pinned owner key")
    hardware = kind.startswith("sk-")
    unattended = (
        subprocess.run(
            ["ssh-keygen", "-y", "-P", "", "-f", str(key)],
            capture_output=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        ).returncode
        == 0
    )
    if unattended and not hardware:
        problems.append(
            "Owner key has no passphrase or hardware touch; any local process could sign with it"
        )
    loaded = subprocess.run(["ssh-add", "-L"], capture_output=True, text=True, timeout=10).stdout
    if blob in loaded:
        problems.append("Owner key is loaded in ssh-agent; remove it with `ssh-add -d` first")
    return problems


def require_owner_terminal() -> None:
    agent = [name for name in AGENT_ENVIRONMENT if os.environ.get(name)]
    if agent:
        raise OwnerError(f"Refusing to sign from a coding-agent environment ({', '.join(agent)})")
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise OwnerError("Run this in your own interactive terminal")


def confirm(prompt: str, expected: str) -> None:
    with open("/dev/tty") as tty:
        print(prompt, end="", flush=True)
        if tty.readline().strip() != expected:
            raise OwnerError("Not confirmed; nothing was signed")


def sign(key: Path, message: str) -> str:
    with tempfile.TemporaryDirectory(prefix="matchforge-owner-") as directory:
        source = Path(directory) / "decision.txt"
        source.write_text(message)
        # Without an agent socket, signing requires the passphrase or touch.
        env = {k: v for k, v in os.environ.items() if k not in {"SSH_AUTH_SOCK", "SSH_ASKPASS"}}
        result = subprocess.run(
            ["ssh-keygen", "-Y", "sign", "-n", NAMESPACE, "-f", str(key), str(source)],
            env=env,
            timeout=300,
            check=False,
        )
        signature = source.with_name("decision.txt.sig")
        if result.returncode != 0 or not signature.is_file():
            raise OwnerError("SSH signing was canceled or failed; nothing was published")
        return signature.read_text().strip()


# -- commands -------------------------------------------------------------


def show(scope: ReviewScope, details: dict[str, Any], kind: Kind) -> None:
    files = details["files"]
    print(f"\n{kind.upper()} high-risk PR #{scope.number}: {details['title']}")
    print(f"  author     {details['author']}")
    print(f"  head       {scope.head}")
    print(f"  main       {scope.base}")
    print(f"  diff       {details['diff']}")
    print(f"  assessment {details['assessment']}")
    print(f"  summary    {details['summary']}")
    print(f"  files ({len(files)}):")
    for path in files[:60]:
        print(f"    {path}")
    if len(files) > 60:
        print(f"    … {len(files) - 60} more (see the diff)")
    for task in details.get("follow_ups", []):
        print(f"  follow-up  {task.get('severity')} {task.get('timing')} {task.get('title')}")
    print(f"  binding    {scope.fingerprint}\n")


def decide(paths: Paths, number: int, kind: Kind) -> int:
    require_owner_terminal()
    key, pinned = paths.owner_key(), paths.pinned_key()
    if problems := key_custody(key, pinned):
        raise OwnerError("SSH fallback unavailable: " + "; ".join(problems))
    read, tree = gh_client(), _tree(paths)
    scope, details, comments = current_scope(read, tree, number)
    existing = OwnerAuthority(OwnerDecisions(pinned)).resolve(scope, comments)
    if existing is not None:
        print(
            f"PR #{number} already has a valid {existing.kind} ({existing.source}) for this head."
        )
        return 0
    show(scope, details, kind)
    confirm(f"Type the PR number ({number}) to {kind} this exact review: ", str(number))
    message = ssh_message(scope, kind)
    signature = sign(key, message)
    if not OwnerDecisions(pinned).verify(message, signature):
        raise OwnerError("The signature does not verify against the pinned owner key")
    fresh, _, _ = current_scope(read, tree, number)
    if fresh != scope:
        raise OwnerError("The PR head, main or assessment changed while signing. Run it again.")
    publish(read, number, ssh_comment(kind, signature))
    return wait_for_gate(read, scope, kind)


def _tree(paths: Paths) -> Any:
    from scripts.pr_policy import GitTree

    return GitTree(mirror(paths.mirror))


def publish(read: GitHub, number: int, body: str) -> None:
    for attempt in range(4):
        try:
            read.write("POST", f"/issues/{number}/comments", {"body": body})
            print(f"Published the signed decision to PR #{number}.")
            return
        except GitHubError as error:
            if error.status not in {0, 429, 500, 502, 503, 504} or attempt == 3:
                raise OwnerError(
                    f"GitHub did not accept the decision ({error}). Nothing is approved yet; "
                    "rerun the command when GitHub recovers."
                ) from error
            time.sleep(5 * 2**attempt)


def gate_state(read: GitHub, head: str) -> dict[str, str]:
    runs = read.get(f"/commits/{head}/check-runs?per_page=100")["check_runs"]
    latest: dict[str, str] = {}
    for run in sorted(runs, key=lambda row: row.get("started_at") or ""):
        if run["name"] in {GATE, INDEPENDENT_GATE}:
            output = run.get("output") or {}
            latest[run["name"]] = (
                f"{run.get('conclusion') or run['status']}: {output.get('summary') or ''}"
            )
    return latest


def wait_for_gate(read: GitHub, scope: ReviewScope, kind: Kind) -> int:
    deadline = time.monotonic() + WAIT_SECONDS
    state: dict[str, str] = {}
    while time.monotonic() < deadline:
        try:
            state = gate_state(read, scope.head)
        except GitHubError:
            state = {}
        summary = " ".join(state.values())
        if kind == "reject" and "OWNER_REJECTED" in summary:
            print("The controller recorded the rejection.")
            return 0
        if kind == "approve" and state and "OWNER_APPROVAL_REQUIRED" not in summary:
            for name, value in state.items():
                print(f"  {name}: {value[:300]}")
            print("The controller accepted the approval; merge and deploy continue automatically.")
            return 0
        time.sleep(10)
    for name, value in state.items():
        print(f"  {name}: {value[:300]}")
    print(
        "The signed decision is published, but the controller has not re-evaluated yet. "
        "Check `make owner-auth-status`; do not sign again unless the head or main changes."
    )
    return 3


def status(paths: Paths) -> int:
    read = gh_client()
    print(f"Owner authorization status for {REPOSITORY}")
    for line in services():
        print(f"  service  {line}")
    open_pulls = list(read.pages("/pulls", state="open", base=MAIN))
    for pull in open_pulls:
        state = gate_state(read, pull["head"]["sha"])
        gate = state.get(GATE, "no gate check yet")
        print(f"  PR #{pull['number']:<4} {pull['head']['sha'][:12]} {gate[:160]}")
        if INDEPENDENT_GATE in state:
            print(f"           {INDEPENDENT_GATE}: {state[INDEPENDENT_GATE][:120]}")
    if not open_pulls:
        print("  No open pull requests.")
    return 0


def services() -> list[str]:
    rows = []
    listed = subprocess.run(["launchctl", "list"], capture_output=True, text=True).stdout
    for line in listed.splitlines():
        if "com.matchforge." in line:
            pid, code, label = line.split("\t")
            rows.append(f"{label} gui/{os.getuid()} pid={pid} last_exit={code}")
    for label in ("com.matchforge.owner-auth",):
        probe = subprocess.run(
            ["launchctl", "print", f"system/{label}"], capture_output=True, text=True
        )
        if probe.returncode == 0:
            running = "state = running" in probe.stdout
            rows.append(f"{label} system {'running' if running else 'not running'}")
    return rows


def sign_enrollment() -> int:
    """Sign a passkey revocation message shown in Admin.

    Enrollment no longer goes through Admin: use `make owner-auth-enroll`.
    """
    require_owner_terminal()
    paths = Paths(Path(os.environ["MATCHFORGE_LOCAL"]))
    key, pinned = paths.owner_key(), paths.pinned_key()
    if problems := key_custody(key, pinned):
        raise OwnerError("; ".join(problems))
    message = subprocess.run(["pbpaste"], capture_output=True, text=True).stdout
    if not message.endswith("\n"):
        message += "\n"
    lines = message.split("\n")
    if len(lines) == 5 and lines[2] == "enroll":
        raise OwnerError("Enroll passkeys with `make owner-auth-enroll` instead")
    if len(lines) != 5 or lines[1] != REPOSITORY or lines[2] != "revoke":
        raise OwnerError("Copy the passkey revocation message from Admin first")
    body = json.loads(lines[3])
    print(f"\n{lines[2].upper()} passkey for {body['rp_id']} ({body['origin']})")
    print(f"  credential {body['id']}\n  backed up  {body['backed_up']}\n")
    confirm(f"Type {lines[2]} to sign: ", lines[2])
    subprocess.run(["pbcopy"], input=sign(key, message), text=True, check=True)
    print("Signature copied. Paste it into Admin to finish.")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("approve", "reject"):
        sub.add_parser(name).add_argument("number", type=int)
    sub.add_parser("status")
    sub.add_parser("sign-enrollment")
    args = parser.parse_args()
    os.umask(0o077)
    paths = Paths(args.local.absolute())
    os.environ["MATCHFORGE_LOCAL"] = str(paths.local)
    try:
        if args.command in {"approve", "reject"}:
            code = decide(paths, args.number, args.command)
        elif args.command == "status":
            code = status(paths)
        else:
            code = sign_enrollment()
    except (OwnerError, Blocked, GitHubError, ValueError) as error:
        print(f"owner-auth: {error}", file=sys.stderr)
        code = 2
    raise SystemExit(code)


if __name__ == "__main__":
    main()
