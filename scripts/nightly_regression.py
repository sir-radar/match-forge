"""Standing owner authorization and trigger for the nightly full regression of main.

Pull requests merge on focused verification (scripts/ci_selection.py, policy 5);
the nightly full run of main is what catches what focused selection misses. It
used to start from the PR delivery controller only inside a signed, expiring
zero-spend CI window. The owner retired that controller and time-limited CI
policies on 21 November 2026 (Issues #446, #448), so the nightly run never
started.

This authorization does not expire. The owner signs it once with the same SSH
key and namespace as other delivery decisions (`make nightly-authorize`); it
holds until revoked (`make nightly-revoke`), which also blocks replaying that
signature. The existing launchd release agent starts the run (no new service)
when it is idle, in the host's quiet hours, at most once per main commit.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scripts.pr_assessment import REPOSITORY
from scripts.pr_ci_window import owner_key, signature_digest
from scripts.pr_policy import OwnerDecisions, decision

POLICY = "NIGHTLY_REGRESSION"
REVISION = "nightly-regression/v1"
AUTHORIZATION = "nightly-authorization"
REVOKED = "nightly-revoked"
REQUEST = "nightly-authorization-request.txt"
SUMMARY = "nightly-regression.json"
LAUNCHED = "nightly-launched.json"
# Host-local hours in which the run may start (it takes about an hour).
NIGHT_HOURS = range(1, 6)
# An errored run of the same main commit is retried after this long.
ERROR_RETRY = timedelta(minutes=30)
# A launched run that left no summary is presumed dead after this long.
LAUNCH_TIMEOUT = timedelta(hours=4)


@dataclass(frozen=True)
class Authorization:
    reason: str
    signature: str
    revision: str = REVISION

    def message(self) -> str:
        """A distinct decision kind, so no other owner signature can replay here."""
        return decision("nightly-regression", POLICY, f"{self.revision}\n{self.reason}")

    def validate(self, key: Path | None) -> None:
        if self.revision != REVISION:
            raise ValueError("The nightly authorization names an unknown revision")
        if not self.reason.strip() or "\n" in self.reason:
            raise ValueError("The nightly authorization needs a one-line reason")
        if key is None or not OwnerDecisions(key).verify(self.message(), self.signature):
            raise ValueError("The nightly authorization needs the owner's signature")


def private_file(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f"{path.name} must be an owner-only regular file")
    return True


def revoked(directory: Path) -> set[str]:
    path = directory / REVOKED
    return set(path.read_text().split()) if path.exists() else set()


def read(directory: Path) -> Authorization | None:
    """The valid standing authorization; None when absent; ValueError when unsafe."""
    path = directory / AUTHORIZATION
    if not private_file(path):
        return None
    record = json.loads(path.read_text())
    if (record.get("policy"), record.get("repository")) != (POLICY, REPOSITORY):
        raise ValueError("The nightly authorization names another policy or repository")
    found = Authorization(str(record["reason"]), str(record["signature"]), str(record["revision"]))
    if signature_digest(found.signature) in revoked(directory):
        raise ValueError("The nightly authorization signature was revoked")
    found.validate(owner_key(directory))
    return found


def authorize(directory: Path, reason: str, signature: Path | None) -> str:
    request = Authorization(reason.strip(), signature.read_text().strip() if signature else "")
    try:
        if signature_digest(request.signature) in revoked(directory):
            raise ValueError("revoked")
        request.validate(owner_key(directory))
    except ValueError as error:
        message = directory / REQUEST
        message.write_text(request.message())
        raise ValueError(
            f"OWNER_SIGNATURE_REQUIRED ({error}): have the owner run `ssh-keygen -Y sign -n "
            f"matchforge-delivery -f <owner key> {message}`, then repeat with "
            f"SIGNATURE={message}.sig"
        ) from None
    path = directory / AUTHORIZATION
    staging = path.with_suffix(".tmp")
    staging.write_text(
        json.dumps(
            {
                "policy": POLICY,
                "repository": REPOSITORY,
                "revision": request.revision,
                "reason": request.reason,
                "signature": request.signature,
                "authorized_at": datetime.now(UTC).isoformat(),
            },
            indent=2,
        )
        + "\n"
    )
    staging.chmod(0o600)
    staging.replace(path)
    return "Nightly full regression authorized until revoked."


def revoke(directory: Path) -> str:
    path = directory / AUTHORIZATION
    if not path.exists():
        return "No change: the nightly regression is not authorized."
    record = json.loads(path.read_text())
    with (directory / REVOKED).open("a") as revocations:
        revocations.write(signature_digest(str(record.get("signature", ""))) + "\n")
    path.unlink()
    return "Nightly full regression authorization revoked."


def load(path: Path) -> dict[str, object]:
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def due(directory: Path, main: str, now: datetime) -> str | None:
    """Why the nightly run of ``main`` should not start now, or None when it should."""
    try:
        if read(directory) is None:
            return "not authorized"
    except (OSError, ValueError, KeyError) as error:
        return f"authorization invalid: {error}"
    if now.astimezone().hour not in NIGHT_HOURS:
        return "outside quiet hours"
    launched = load(directory / LAUNCHED)
    summary = load(directory / SUMMARY)
    if launched.get("main") == main:
        at = datetime.fromisoformat(str(launched["at"]))
        if summary.get("main") != main and now - at < LAUNCH_TIMEOUT:
            return "running"
        if summary.get("main") == main and not (
            summary.get("status") == "error"
            and now - datetime.fromisoformat(str(summary.get("finished_at"))) >= ERROR_RETRY
        ):
            return "done for this main commit"
    return None


def start(
    directory: Path,
    source: Path,
    main: str,
    now: datetime,
    launch: Callable[[list[str]], object] | None = None,
) -> str | None:
    """Start the run when due; returns the reason it did not start, or None."""
    reason = due(directory, main, now)
    if reason is not None:
        return reason
    argv = [
        sys.executable,
        "-m",
        "scripts.pr_local_ci",
        "--state",
        str(directory),
        "nightly",
        "--source",
        str(source),
        main,
    ]
    (directory / LAUNCHED).write_text(json.dumps({"main": main, "at": now.isoformat()}) + "\n")
    if launch is not None:
        launch(argv)
        return None
    log = (directory / "runner.log").open("ab")
    subprocess.Popen(  # noqa: S603 - fixed argv; a detached session outlives the agent cycle
        argv,
        cwd=Path(__file__).resolve().parents[1],
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=log,
        start_new_session=True,
    )
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    grant = commands.add_parser("authorize")
    grant.add_argument("--reason", required=True)
    grant.add_argument("--signature", type=Path)
    commands.add_parser("revoke")
    commands.add_parser("status")
    args = parser.parse_args(argv)
    try:
        if args.command == "authorize":
            print(authorize(args.state, args.reason, args.signature))
        elif args.command == "revoke":
            print(revoke(args.state))
        else:
            found = read(args.state)
            print(
                json.dumps(
                    {
                        "authorized": found is not None,
                        "reason": found.reason if found else None,
                        "last": load(args.state / SUMMARY) or None,
                    },
                    indent=2,
                )
            )
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
