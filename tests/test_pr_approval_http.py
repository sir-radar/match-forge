import json
import ssl
import subprocess
from http.client import HTTPSConnection
from pathlib import Path
from threading import Thread
from typing import Any

import pytest

from scripts.pr_approval_http import PATH, ApprovalHTTP
from scripts.pr_passkey import Approvals
from tests.test_pr_passkey import (
    NOW,
    ORIGIN,
    RP,
    SCOPE,
    fixture_assertion,
    register,
)


class LocalHTTP(ApprovalHTTP):
    def server_bind(self) -> None:
        self.server_address = ("127.0.0.1", 0)
        super().server_bind()


class TestView:
    __test__ = False

    def recent(self) -> list:
        return []

    def current(self, _number: int) -> tuple:
        return {}, SCOPE

    def invalidate(self) -> None:
        return


@pytest.fixture
def transport(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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
    approvals = Approvals(
        tmp_path / "approvals.sqlite3",
        RP,
        lambda _message, sig: sig == "test owner authorizes this credential",
    )
    register(approvals)
    monkeypatch.setattr("scripts.pr_approval_http.time.time", lambda: NOW)
    with LocalHTTP(
        approvals,
        TestView(),
        lambda token: token == "owner-session",
        lambda: None,
        certificate,
        key,
        False,
    ) as service:
        thread = Thread(target=service.serve_forever)
        thread.start()
        try:
            yield service.server_port, ssl.create_default_context(cafile=certificate), approvals
        finally:
            service.shutdown()
            thread.join()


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
