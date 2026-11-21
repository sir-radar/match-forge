"""Serve the isolated local HTTPS origin for owner ceremonies."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import ssl
import subprocess
import time
from collections import deque
from collections.abc import Callable
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from typing import Any, cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from webauthn.helpers import base64url_to_bytes, bytes_to_base64url

from scripts.pr_approval_html import render
from scripts.pr_approval_view import ApprovalView
from scripts.pr_assessment import Blocked, unique_object
from scripts.pr_github import GitHubError, NoRedirect, private_file
from scripts.pr_passkey import MAX_RESPONSE, ApprovalError, Approvals, Kind, canonical

LOG = logging.getLogger("matchforge-delivery")
PATH = "/admin/approvals"
TOKEN = re.compile(r"[0-9]{1,12}\.[A-Za-z0-9_-]{1,64}\.[0-9a-f]{64}")
NONCE = re.compile(r"[0-9a-f]{64}")
SESSION_INVALID = {"error": "Unlock the Admin owner session.", "code": "owner_session_invalid"}
# Never treated as a valid session: an outage only changes the explanation.
VERIFIER_DOWN = {
    "error": "The Admin API could not verify the owner session. Check that it is running.",
    "code": "session_verifier_unavailable",
}


class SessionUnavailable(Exception):
    """The Admin API could not say whether an owner session is valid."""


class SessionCheck:
    def __init__(self, api: str, admin_origin: str) -> None:
        if not re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}", api):
            raise ValueError("Owner session verifier must use the loopback API")
        if not re.fullmatch(r"http://(?:127\.0\.0\.1|localhost):[1-9][0-9]{0,4}", admin_origin):
            raise ValueError("Owner session Origin must use the locally configured Admin")
        self.url, self.origin = api + "/v1/admin/owner-session", admin_origin

    def __call__(self, session: str) -> bool:
        if not TOKEN.fullmatch(session):
            return False
        request = Request(
            self.url,
            headers={
                "Origin": self.origin,
                "X-MatchForge-Owner-Session": session,
            },
        )
        try:
            with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=3) as result:
                return bool(result.status == 204)
        except HTTPError as error:
            if error.code >= 500:
                raise SessionUnavailable from None
            return False
        except (URLError, TimeoutError, OSError):
            raise SessionUnavailable from None


class ApprovalHTTP(ThreadingHTTPServer):
    def __init__(
        self,
        approvals: Approvals,
        view: ApprovalView,
        session: Callable[[str], bool],
        wake: Callable[[], None],
        certificate: Path,
        tls_key: Path,
        shadow: bool,
    ) -> None:
        self.approvals, self.view, self.session, self.wake = approvals, view, session, wake
        self.shadow = shadow
        self.rate_lock = Lock()
        self.recent_writes: deque[float] = deque()
        self.host = urlsplit(approvals.rp.origin).netloc
        port = urlsplit(approvals.rp.origin).port
        assert port is not None
        private_file(tls_key)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(certificate, tls_key)
        super().__init__(("127.0.0.1", port), Handler)
        self.context = context

    def requested_write(self) -> bool:
        now = time.monotonic()
        with self.rate_lock:
            while self.recent_writes and self.recent_writes[0] <= now - 60:
                self.recent_writes.popleft()
            if len(self.recent_writes) >= 36:
                return False
            self.recent_writes.append(now)
            return True

    def get_request(self) -> tuple[Any, Any]:
        raw, address = super().get_request()
        raw.settimeout(8)
        return self.context.wrap_socket(
            raw, server_side=True, do_handshake_on_connect=False
        ), address


class Handler(BaseHTTPRequestHandler):
    server: ApprovalHTTP

    def log_message(self, _format: str, *args: Any) -> None:
        # Request targets and user-supplied headers do not belong in audit logs.
        return

    def reply(self, status: int, value: Any, kind: str = "application/json") -> None:
        payload = (canonical(value) if kind == "application/json" else value).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Permissions-Policy",
            "publickey-credentials-get=(self), publickey-credentials-create=(self)",
        )
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        self.end_headers()
        self.wfile.write(payload)

    def host_valid(self) -> bool:
        return self.headers.get_all("Host") == [self.server.host]

    def session_valid(self, *, proxy: bool = False) -> bool:
        if proxy:
            return self.server.session(self.headers.get("X-MatchForge-Owner-Session", ""))
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            return False
        token = cookie.get("mf_owner_session")
        return self.server.session(token.value if token else "")

    def do_GET(self) -> None:
        if not self.host_valid():
            self.reply(403, {"error": "Invalid approval origin."})
            return
        path = urlsplit(self.path)
        try:
            if path.path == PATH + "/ceremony.js":
                script = Path(__file__).with_name("pr_approval_ceremony.js").read_text()
                self.reply(200, script, "text/javascript")
            elif path.path == PATH + "/ceremony.css":
                css = Path(__file__).with_name("pr_approval_ceremony.css").read_text()
                self.reply(200, css, "text/css")
            elif path.path == PATH + "/status":
                if not self.session_valid(proxy=True) and not self.session_valid():
                    self.reply(403, SESSION_INVALID)
                    return
                self.reply(
                    200, {"reviews": self.server.view.recent(), "shadow": self.server.shadow}
                )
            elif path.path == PATH:
                number = (
                    int(path.query[3:])
                    if re.fullmatch(r"pr=[1-9][0-9]{0,11}", path.query)
                    else None
                )
                self.page(number)
            else:
                self.reply(404, {"error": "Unknown approval resource."})
        except SessionUnavailable:
            self.reply(503, VERIFIER_DOWN)
        except (GitHubError, OSError, sqlite3.Error, subprocess.SubprocessError):
            self.reply(503, {"error": "Approval status is temporarily unavailable."})

    def page(self, number: int | None) -> None:
        if not self.session_valid():
            self.reply(403, render(None, [], None, self.server.shadow), "text/html")
            return
        active = [bytes_to_base64url(item) for item in self.server.approvals.active()]
        body = render(self.server.view.recent(), active, number, self.server.shadow)
        self.reply(200, body, "text/html")

    def input(self) -> dict[str, Any]:
        if self.headers.get_all("Content-Type") != ["application/json"]:
            raise ApprovalError("Content-Type must be application/json.")
        if self.headers.get("Transfer-Encoding") is not None:
            raise ApprovalError("Request must have a bounded body.")
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not re.fullmatch("[1-9][0-9]{0,5}", lengths[0]):
            raise ApprovalError("Invalid request size.")
        length = int(lengths[0])
        if length > MAX_RESPONSE:
            raise ApprovalError("Request is too large.")
        value = json.loads(self.rfile.read(length), object_pairs_hook=unique_object)
        if not isinstance(value, dict):
            raise ApprovalError("Expected an object.")
        return value

    def do_POST(self) -> None:
        try:
            allowed = self.write_allowed()
        except SessionUnavailable:
            self.reply(503, VERIFIER_DOWN)
            return
        if not allowed:
            self.reply(403, {"error": "An unlocked, same-origin Admin session is required."})
            return
        if not self.server.requested_write():
            self.reply(429, {"error": "Too many approval requests. Try again in one minute."})
            return
        try:
            result = self.mutate(self.input(), int(time.time()))
        except (GitHubError, OSError, sqlite3.Error, subprocess.SubprocessError):
            self.reply(503, {"error": "Verification is temporarily unavailable."})
            return
        except (ApprovalError, Blocked) as error:
            LOG.info("Owner ceremony rejected")
            self.reply(409, {"error": str(error)})
            return
        except (ValueError, TypeError, KeyError, RecursionError):
            self.reply(400, {"error": "Invalid approval request."})
            return
        self.reply(200, result)

    def write_allowed(self) -> bool:
        return (
            self.host_valid()
            and self.headers.get_all("Origin") == [self.server.approvals.rp.origin]
            and self.headers.get("Sec-Fetch-Site", "same-origin") == "same-origin"
            and self.session_valid()
        )

    def mutate(self, body: dict[str, Any], now: int) -> dict[str, Any]:
        action = self.path.removeprefix(PATH + "/") if self.path.startswith(PATH + "/") else ""
        if action in {"prepare", "decide"}:
            return self.decision(action, body, now)
        return self.manage(action, body, now)

    def manage(self, action: str, body: dict[str, Any], now: int) -> dict[str, Any]:
        approvals = self.server.approvals
        if action == "register":
            return approvals.start_registration(now)
        if action == "registration":
            return {"message": approvals.validate_registration(nonce(body), body["response"], now)}
        if action == "enroll":
            approvals.finish_registration(nonce(body), signature(body), now)
        elif action == "revocation-message":
            return {"message": approvals.revocation_message(credential_id(body))}
        elif action == "revoke":
            approvals.revoke(credential_id(body), signature(body), now)
        else:
            raise ApprovalError("Unknown approval action.")
        LOG.info("Owner credential action completed: %s", action)
        self.server.view.invalidate()
        self.server.wake()
        return {"completed": True}

    def decision(self, action: str, body: dict[str, Any], now: int) -> dict[str, Any]:
        number = body.get("number")
        if type(number) is not int or not 1 <= number < 10**12:
            raise ApprovalError("Invalid PR number.")
        _, scope = self.server.view.current(number)
        if body.get("binding") != scope.fingerprint:
            raise ApprovalError("The review changed. Reload Review changes.")
        approvals = self.server.approvals
        now = max(now, int(time.time()))
        if action == "prepare":
            raw = body.get("decision")
            if raw not in ("approve", "reject"):
                raise ApprovalError("Choose Approve or Reject.")
            challenge = approvals.begin(scope, cast(Kind, raw), now)
            return {
                "nonce": challenge.nonce,
                "expires": challenge.expires,
                "publicKey": json.loads(
                    approvals.rp.assertion_options(challenge, approvals.active())
                ),
            }
        decided = approvals.finish(nonce(body), scope, body["response"], now)
        LOG.info("Owner passkey %s PR #%s scope %s", decided, number, scope.fingerprint)
        self.server.view.invalidate()
        self.server.wake()
        return {"decision": decided, "shadow": self.server.shadow}


def nonce(body: dict[str, Any]) -> str:
    value = body.get("nonce")
    if not isinstance(value, str) or not NONCE.fullmatch(value):
        raise ApprovalError("Invalid approval challenge.")
    return value


def signature(body: dict[str, Any]) -> str:
    value = body.get("signature")
    if not isinstance(value, str) or len(value) > 3000:
        raise ApprovalError("Invalid owner authorization.")
    return value.strip()


def credential_id(body: dict[str, Any]) -> bytes:
    value = body.get("id")
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,1400}", value):
        raise ApprovalError("Invalid credential ID.")
    decoded = base64url_to_bytes(value)
    if bytes_to_base64url(decoded) != value:
        raise ApprovalError("Invalid credential ID.")
    return decoded
