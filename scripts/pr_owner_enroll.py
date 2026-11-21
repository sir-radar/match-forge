"""Local owner passkey enrollment: `make owner-auth-enroll` (Issue #430).

The terminal pairs with the isolated owner-authorization service over the
pinned `https://localhost:8443` origin using a one-time secret, opens the
enrollment page in the browser, waits for the Touch ID registration, shows
the candidate credential, signs it with the owner-present SSH key, and then
waits for a second Touch ID assertion that proves the stored credential.

Nothing here contacts GitHub, the Admin web app or the API. A session lives
for fifteen minutes; rerunning the command resumes it, and the service keeps
it across restarts.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import ssl
import sys
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from typing import Any

from webauthn.helpers import base64url_to_bytes

from scripts.pr_assessment import REPOSITORY
from scripts.pr_owner_cli import (
    OwnerError,
    Paths,
    confirm,
    key_custody,
    require_owner_terminal,
    sign,
)
from scripts.pr_owner_setup import ORIGIN, PUBLIC_CERT, Setup
from scripts.pr_passkey import VERSION, check_code
from scripts.pr_policy import OwnerDecisions

ENROLL = "/admin/approvals/enroll"
POLL_SECONDS = 2.0


class ServiceDown(Exception):
    """The local service did not answer; the session survives and is retried."""


@dataclass(frozen=True)
class Service:
    """HTTPS client for the local authority, pinned to its public certificate."""

    cafile: Path = PUBLIC_CERT
    port: int = 8443

    def call(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            context = ssl.create_default_context(cafile=str(self.cafile))
        except (OSError, ssl.SSLError) as error:
            raise OwnerError(
                f"Cannot read the localhost certificate {self.cafile}. "
                "Run `make owner-auth-setup` to install it."
            ) from error
        connection = HTTPSConnection("localhost", self.port, timeout=10, context=context)
        try:
            connection.request(
                "POST",
                f"{ENROLL}/{action}",
                json.dumps(body),
                {
                    "Host": "localhost:8443",
                    "Origin": ORIGIN,
                    "Sec-Fetch-Site": "same-origin",
                    "Content-Type": "application/json",
                },
            )
            response = connection.getresponse()
            payload = response.read()
        except ssl.SSLCertVerificationError as error:
            raise OwnerError(
                f"{ORIGIN} presented a certificate other than {self.cafile}. "
                "Run `make owner-auth-doctor`; nothing was enrolled."
            ) from error
        except (OSError, HTTPException) as error:
            raise ServiceDown(str(error)) from error
        finally:
            connection.close()
        if response.status >= 500 or response.status == 429:
            raise ServiceDown(f"HTTP {response.status}")
        try:
            result = json.loads(payload)
        except json.JSONDecodeError as error:
            raise ServiceDown("unreadable reply") from error
        if response.status != 200:
            raise OwnerError(str(result.get("error", f"HTTP {response.status}")))
        return dict(result)


@dataclass
class Enrollment:
    paths: Paths
    service: Any
    signer: Callable[[str], str]
    verify: Callable[[str, str], bool]
    open_browser: Callable[[str], Any] = webbrowser.open
    ask: Callable[[str, str], None] = confirm
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    out: Callable[[str], None] = print

    @property
    def record(self) -> Path:
        return self.paths.root / "enrollment.json"

    def run(self, *, another: bool = False) -> int:
        session = self.resume()
        if session is None:
            session = self.open(another)
        url = f"{ORIGIN}{ENROLL}#s={session['session']}&k={session['secret']}"
        self.out(
            "Opening the local enrollment page. If it does not open, paste this URL into "
            f"Safari or Chrome on this Mac:\n  {url}"
        )
        self.open_browser(url)
        state = self.wait_for(session, {"candidate", "enrolled", "verified"})
        if state["state"] == "candidate":
            self.authorize(session, state)
            state = self.wait_for(session, {"enrolled", "verified"})
        if state["state"] == "enrolled":
            self.out("Stored. Confirm with Touch ID on the page to verify the passkey works.")
            state = self.wait_for(session, {"verified"})
        self.forget()
        Setup(self.paths).mark("passkey enrollment", check=state.get("check"), verified=True)
        self.out(
            f"Passkey {state.get('check')} is enrolled and verified with Touch ID. "
            "Run `make owner-auth-setup` to continue."
        )
        return 0

    # -- session lifecycle ---------------------------------------------------

    def open(self, another: bool) -> dict[str, Any]:
        secret = secrets.token_hex(32)
        pairing = hashlib.sha256(bytes.fromhex(secret)).hexdigest()
        try:
            opened = self.service.call("open", {"pairing": pairing, "another": another})
        except ServiceDown as error:
            raise OwnerError(
                f"The owner-authorization service is not answering at {ORIGIN} ({error}). "
                "Run `make owner-auth-doctor`; `make owner-auth-setup` restarts it."
            ) from error
        except OwnerError as error:
            if "Admin session" in str(error) or "Unknown approval" in str(error):
                raise OwnerError(
                    "The installed authority predates local enrollment. Run "
                    "`make owner-auth-setup` once while GitHub is reachable to install current "
                    "main, then rerun `make owner-auth-enroll`."
                ) from error
            raise
        if opened.get("mode") == "verify":
            self.out(
                f"{opened['enrolled']} passkey(s) already enrolled; this run only confirms one "
                "with Touch ID. Use `make owner-auth-enroll ANOTHER=1` to add an authenticator."
            )
        session = {"session": opened["session"], "secret": secret, "expires": opened["expires"]}
        self.remember(session)
        return session

    def resume(self) -> dict[str, Any] | None:
        if not self.record.is_file():
            return None
        session: dict[str, Any] = {}
        try:
            session = dict(json.loads(self.record.read_text()))
            if session["expires"] <= self.clock():
                raise OwnerError("expired")
            self.service.call("state", self.pairing(session))
        except ServiceDown:
            self.out("Resuming the earlier enrollment session.")
            return session  # wait_for keeps retrying while the service restarts
        except (OwnerError, ValueError, KeyError, TypeError):
            self.forget()
            return None
        self.out("Resuming the earlier enrollment session.")
        return session

    def remember(self, session: dict[str, Any]) -> None:
        self.paths.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(self.record, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            json.dump(session, handle)

    def forget(self) -> None:
        self.record.unlink(missing_ok=True)

    @staticmethod
    def pairing(session: dict[str, Any]) -> dict[str, str]:
        return {"session": session["session"], "secret": session["secret"]}

    def wait_for(self, session: dict[str, Any], targets: set[str]) -> dict[str, Any]:
        reported, down = "", False
        while self.clock() < session["expires"]:
            try:
                state = self.service.call("state", self.pairing(session))
            except ServiceDown as error:
                if not down:
                    self.out(f"The local service is not answering ({error}); retrying…")
                down = True
                self.sleep(POLL_SECONDS)
                continue
            except OwnerError:
                self.forget()
                raise
            if down:
                self.out("The local service is back; the session was kept.")
                down = False
            if state.get("expires", session["expires"]) != session["expires"]:
                session["expires"] = state["expires"]  # signing opens the Touch ID window
                self.remember(session)
            if state["state"] in targets:
                return dict(state)
            if state["state"] != reported:
                reported = state["state"]
                self.out(
                    {
                        "waiting": "Waiting for you to create the passkey with Touch ID…",
                        "candidate": "Waiting for the signature…",
                        "enrolled": "Waiting for the Touch ID check on the page…",
                    }.get(reported, f"State: {reported}")
                )
            self.sleep(POLL_SECONDS)
        self.forget()
        raise OwnerError(
            "The enrollment session expired before it finished. Nothing partial is trusted; "
            "run `make owner-auth-enroll` again."
        )

    # -- owner authorization -------------------------------------------------

    def authorize(self, session: dict[str, Any], state: dict[str, Any]) -> None:
        message = str(state["message"])
        lines = message.split("\n")
        if (
            len(lines) != 5
            or lines[0] != VERSION
            or lines[1] != REPOSITORY
            or lines[2] != "enroll"
            or lines[4] != ""
        ):
            raise OwnerError("The service returned an unexpected enrollment message")
        body = json.loads(lines[3])
        if body.get("origin") != ORIGIN or body.get("rp_id") != "localhost":
            raise OwnerError("The enrollment is not bound to the local approval origin")
        code = check_code(base64url_to_bytes(body["id"]))
        if code != state.get("check"):
            raise OwnerError("The check code does not match the candidate credential")
        self.out(
            f"\nENROLL passkey for {body['rp_id']} ({body['origin']})\n"
            f"  check code  {code}   (must match the code the page showed after Touch ID)\n"
            f"  credential  {body['id']}\n"
            f"  synced      {body['backup_eligible']}\n"
        )
        self.ask("Type enroll if the check codes match: ", "enroll")
        signature = self.signer(message)
        if not self.verify(message, signature):
            raise OwnerError("The signature does not verify against the pinned owner key")
        for attempt in range(6):
            try:
                self.service.call("finish", {**self.pairing(session), "signature": signature})
                return
            except ServiceDown as error:
                if attempt == 5:
                    raise OwnerError(
                        f"The service did not accept the signature ({error}). Rerun "
                        "`make owner-auth-enroll` within the session to resume."
                    ) from error
                self.sleep(5)


@dataclass
class Management:
    """Offline listing and SSH-signed revocation of enrolled passkeys."""

    service: Any
    signer: Callable[[str], str] | None = None
    verify: Callable[[str, str], bool] | None = None
    ask: Callable[[str, str], None] = confirm
    out: Callable[[str], None] = print

    def pairing(self) -> dict[str, str]:
        secret = secrets.token_hex(32)
        pairing = hashlib.sha256(bytes.fromhex(secret)).hexdigest()
        try:
            opened = self.service.call("open", {"pairing": pairing, "manage": True})
        except ServiceDown as error:
            raise OwnerError(
                f"The owner-authorization service is not answering at {ORIGIN} ({error}). "
                "Run `make owner-auth-doctor`; `make owner-auth-setup` restarts it."
            ) from error
        return {"session": opened["session"], "secret": secret}

    def passkeys(self, pairing: dict[str, str]) -> list[dict[str, Any]]:
        try:
            return list(self.service.call("passkeys", pairing)["passkeys"])
        except ServiceDown as error:
            raise OwnerError(
                f"The service stopped answering ({error}); rerun the command"
            ) from error

    def show(self) -> int:
        rows = self.passkeys(self.pairing())
        if not rows:
            self.out("No passkeys enrolled. Run `make owner-auth-enroll`.")
        for row in rows:
            enrolled = time.strftime("%Y-%m-%d %H:%M", time.localtime(row["enrolled"]))
            synced = "synced" if row["synced"] else "device-bound"
            self.out(f"  {row['check']}  enrolled {enrolled}  {synced}  {row['id']}")
        return 0

    def revoke(self, selector: str) -> int:
        pairing = self.pairing()
        rows = [
            row
            for row in self.passkeys(pairing)
            if selector.upper() in {row["check"], row["id"].upper()}
        ]
        if len(rows) != 1:
            raise OwnerError(
                f"No single enrolled passkey matches {selector!r}; "
                "see `make owner-auth-passkeys` for check codes"
            )
        row = rows[0]
        message = str(
            self.service.call("revocation-message", {**pairing, "id": row["id"]})["message"]
        )
        lines = message.split("\n")
        body = json.loads(lines[3]) if len(lines) == 5 else {}
        if lines[:3] != [VERSION, REPOSITORY, "revoke"] or body.get("id") != row["id"]:
            raise OwnerError("The service returned an unexpected revocation message")
        self.out(f"\nREVOKE passkey {row['check']}\n  credential  {row['id']}\n")
        if self.signer is None or self.verify is None:
            raise OwnerError("Revocation needs the owner SSH key")
        self.ask("Type revoke to sign: ", "revoke")
        signature = self.signer(message)
        if not self.verify(message, signature):
            raise OwnerError("The signature does not verify against the pinned owner key")
        self.service.call("revoke", {**pairing, "id": row["id"], "signature": signature})
        self.out(f"Passkey {row['check']} is revoked; its earlier decisions no longer count.")
        return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", type=Path, required=True)
    parser.add_argument(
        "command", nargs="?", default="enroll", choices=("enroll", "list", "revoke")
    )
    parser.add_argument("selector", nargs="?", help="check code or credential ID to revoke")
    parser.add_argument("--another", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    paths = Paths(args.local.absolute())
    try:
        if not PUBLIC_CERT.is_file():
            raise OwnerError(
                f"{PUBLIC_CERT} is missing. Run `make owner-auth-setup` to install the service."
            )
        if args.command == "list":
            raise SystemExit(Management(Service()).show())
        require_owner_terminal()
        key, pinned = paths.owner_key(), paths.pinned_key()
        if problems := key_custody(key, pinned):
            raise OwnerError("; ".join(problems))
        signer = lambda message: sign(key, message)  # noqa: E731
        verify = OwnerDecisions(pinned).verify
        if args.command == "revoke":
            if not args.selector:
                raise OwnerError("Name the passkey: `make owner-auth-revoke ID=<check code>`")
            code = Management(Service(), signer, verify).revoke(args.selector)
        else:
            code = Enrollment(paths, Service(), signer, verify).run(another=args.another)
    except OwnerError as error:
        print(f"owner-auth: {error}", file=sys.stderr)
        code = 2
    except KeyboardInterrupt:
        print("\nInterrupted. Rerun the same command to resume.", file=sys.stderr)
        code = 130
    raise SystemExit(code)


if __name__ == "__main__":
    main()
