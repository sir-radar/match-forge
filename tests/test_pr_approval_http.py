import json
import ssl
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from http.client import HTTPSConnection
from pathlib import Path
from threading import Thread
from typing import Any

import pytest

from scripts.pr_approval_http import PATH, ApprovalHTTP, SessionCheck, SessionUnavailable
from scripts.pr_approval_view import Snapshot
from scripts.pr_passkey import Approvals
from tests.test_pr_passkey import (
    NOW,
    ORIGIN,
    RP,
    SCOPE,
    fixture_assertion,
    register,
)


def owner_session(token: str) -> bool:
    if token == "verifier-down":
        raise SessionUnavailable
    return token == "owner-session"


class LocalHTTP(ApprovalHTTP):
    def server_bind(self) -> None:
        self.server_address = ("127.0.0.1", 0)
        super().server_bind()


class TestView:
    __test__ = False

    def recent(self) -> list:
        return self.snapshot().reviews

    def snapshot(self) -> Snapshot:
        return Snapshot([])

    def current(self, _number: int) -> tuple:
        return {}, SCOPE

    def invalidate(self) -> None:
        return


def certificate(tmp_path: Path) -> tuple[Path, Path]:
    certificate = tmp_path / "localhost.crt"
    key = tmp_path / "localhost.key"
    config = tmp_path / "openssl.cnf"
    config.write_text(
        "[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=ext\n"
        "[dn]\nCN=localhost\n[ext]\nsubjectAltName=DNS:localhost,IP:127.0.0.1\n"
    )
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-config",
            str(config),
            "-keyout",
            str(key),
            "-out",
            str(certificate),
        ],
        check=True,
        capture_output=True,
    )
    key.chmod(0o600)
    return certificate, key


@contextmanager
def serve(
    tls: tuple[Path, Path], approvals: Approvals, view: Any, session: Any = owner_session
) -> Iterator[tuple[int, ssl.SSLContext, Approvals]]:
    with LocalHTTP(approvals, view, session, lambda: None, *tls, False) as service:
        thread = Thread(target=service.serve_forever)
        thread.start()
        try:
            yield service.server_port, ssl.create_default_context(cafile=tls[0]), approvals
        finally:
            service.shutdown()
            thread.join()


@pytest.fixture
def transport(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    approvals = Approvals(
        tmp_path / "approvals.sqlite3",
        RP,
        lambda _message, sig: sig == "test owner authorizes this credential",
    )
    register(approvals)
    monkeypatch.setattr("scripts.pr_approval_http.time.time", lambda: NOW)
    with serve(certificate(tmp_path), approvals, TestView()) as running:
        yield running


def req(
    transport: tuple,
    action: str,
    payload: dict | None,
    *,
    origin: str | None = ORIGIN,
    host: str = "localhost:8443",
    cookie: str = "owner-session",
    site: str = "same-origin",
) -> tuple[int, dict[str, Any], dict[str, str]]:
    port, context, _store = transport
    conn = HTTPSConnection("localhost", port, context=context, timeout=10)
    headers = {"Host": host, "Sec-Fetch-Site": site, "Cookie": f"mf_owner_session={cookie}"}
    if origin:
        headers["Origin"] = origin
    try:
        if payload is None:
            conn.request("GET", PATH + "/" + action, headers=headers)
        else:
            headers["Content-Type"] = "application/json"
            conn.request("POST", PATH + "/" + action, json.dumps(payload), headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read()), dict(response.headers)
    finally:
        conn.close()


@pytest.mark.parametrize(
    "headers",
    [
        {"origin": None},
        {"origin": "https://localhost:9450"},
        {"host": "localhost:9450"},
        {"cookie": ""},
        {"cookie": "unverified"},
        {"site": "cross-site"},
    ],
)
def test_write_requires_exact_origin_host_and_live_session(transport: tuple, headers: dict) -> None:
    status, _, _ = req(transport, "register", {}, **headers)
    assert status == 403


def test_secure_transport_rechecks_the_review_and_stores_a_real_assertion(transport: tuple) -> None:
    input = {"number": SCOPE.number, "binding": SCOPE.fingerprint, "decision": "approve"}
    status, prepared, headers = req(transport, "prepare", input)
    assert status == 200
    assert headers["Cache-Control"] == "private, no-store"
    assert headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert prepared["publicKey"]["userVerification"] == "required"
    from webauthn.helpers import base64url_to_bytes

    response = fixture_assertion(base64url_to_bytes(prepared["publicKey"]["challenge"]))
    request = {**input, "nonce": prepared["nonce"], "response": response}
    assert req(transport, "decide", {**request, "binding": "old"})[0] == 409
    assert req(transport, "decide", request)[:2] == (200, {"decision": "approve", "shadow": False})
    assert req(transport, "decide", request)[0] == 409
    assert transport[2].decision(SCOPE) == "approve"


def test_a_session_cannot_enroll_or_approve_without_owner_evidence(transport: tuple) -> None:
    status, registration, _ = req(transport, "register", {})
    assert status == 200
    assert (
        req(
            transport,
            "enroll",
            {
                "nonce": registration["nonce"],
                "signature": "owner session",
            },
        )[0]
        == 409
    )
    assert (
        req(
            transport,
            "decide",
            {
                "number": SCOPE.number,
                "binding": SCOPE.fingerprint,
                "nonce": "a" * 64,
                "response": {},
            },
        )[0]
        == 409
    )
    assert transport[2].decision(SCOPE) is None


def test_protected_stylesheet_is_served_from_its_runtime_path(transport: tuple) -> None:
    port, context, _store = transport
    conn = HTTPSConnection("localhost", port, context=context, timeout=10)
    try:
        conn.request("GET", PATH + "/ceremony.css", headers={"Host": "localhost:8443"})
        reply = conn.getresponse()
        assert reply.status == 200
        assert reply.getheader("Content-Type") == "text/css; charset=utf-8"
        assert b":focus-visible" in reply.read()
    finally:
        conn.close()


def test_status_distinguishes_rejected_sessions_from_verifier_outages(transport: tuple) -> None:
    status, body, _ = req(transport, "status", None, cookie="expired")
    assert (status, body["code"]) == (403, "owner_session_invalid")
    status, body, _ = req(transport, "status", None, cookie="verifier-down")
    assert (status, body["code"]) == (503, "session_verifier_unavailable")
    status, body, _ = req(transport, "decide", {}, cookie="verifier-down")
    assert (status, body["code"]) == (503, "session_verifier_unavailable")
    status, body, _ = req(transport, "status", None)
    assert status == 200 and body["reviews"] == []


@pytest.mark.parametrize(("code", "outcome"), [(204, True), (403, False), (503, None)])
def test_session_check_never_accepts_an_unverified_session(code: int, outcome: bool | None) -> None:
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class API(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args: Any) -> None:
            return

    with HTTPServer(("127.0.0.1", 0), API) as api:
        thread = Thread(target=api.handle_request)
        thread.start()
        check = SessionCheck(f"http://127.0.0.1:{api.server_port}", "http://127.0.0.1:3000")
        token = "1." + "a" * 8 + "." + "0" * 64
        try:
            if outcome is None:
                with pytest.raises(SessionUnavailable):
                    check(token)
            else:
                assert check(token) is outcome
        finally:
            thread.join()
    with pytest.raises(SessionUnavailable):
        SessionCheck(f"http://127.0.0.1:{api.server_port}", "http://127.0.0.1:3000")(token)
