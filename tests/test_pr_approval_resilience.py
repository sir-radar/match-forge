"""Owner passkey management must survive GitHub outages, session handoff and restarts."""

import hashlib
import json
import logging
import secrets
import socket
import threading
import time
from http.client import HTTPSConnection
from pathlib import Path
from typing import Any

import pytest
from webauthn.helpers import base64url_to_bytes

from scripts.pr_approval_http import COOKIE, ENROLL, PATH
from scripts.pr_approval_view import ApprovalView, ReviewsUnavailable, Snapshot
from scripts.pr_github import GitHubError
from scripts.pr_passkey import Approvals
from tests.test_pr_approval_http import TestView, certificate, owner_session, serve
from tests.test_pr_passkey import (
    CREDENTIAL_ID,
    NOW,
    ORIGIN,
    RP,
    SCOPE,
    fixture_assertion,
    registration_response,
)

SIGNED = "owner SSH signature over the exact enrollment message"
TOKEN = f"{NOW + 900}.{'a' * 16}.{'0' * 64}"


def session(token: str) -> bool:
    return token == TOKEN or owner_session(token)


class GitHubDown(TestView):
    """GitHub times out: the queue and every decision fail closed."""

    def snapshot(self) -> Snapshot:
        raise ReviewsUnavailable("GitHub could not be reached (connection timed out or failed).")

    def current(self, _number: int) -> tuple:
        raise GitHubError("GET", 0, "connection or response error")


class SlowGitHub(TestView):
    def __init__(self, delay: float) -> None:
        self.delay = delay

    def snapshot(self) -> Snapshot:
        time.sleep(self.delay)
        return Snapshot([])


def store(path: Path) -> Approvals:
    signed: set[tuple[str, str]] = set()
    approvals = Approvals(path, RP, lambda message, sig: (message, sig) in signed)
    approvals.signed = signed  # type: ignore[attr-defined]
    return approvals


def call(
    running: tuple,
    method: str,
    target: str,
    payload: dict | None = None,
    *,
    cookie: str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any, dict[str, str]]:
    port, context, _ = running
    conn = HTTPSConnection("localhost", port, context=context, timeout=10)
    sent = {"Host": "localhost:8443", **(headers or {})}
    if cookie:
        sent["Cookie"] = cookie
    body = None
    if payload is not None:
        sent.update({"Content-Type": "application/json", "Origin": ORIGIN})
        sent.setdefault("Sec-Fetch-Site", "same-origin")
        body = json.dumps(payload)
    try:
        conn.request(method, target, body, sent)
        response = conn.getresponse()
        raw = response.read().decode()
        kind = response.getheader("Content-Type", "")
        return (
            response.status,
            json.loads(raw) if kind.startswith("application/json") else raw,
            {k.lower(): v for k, v in response.getheaders()},
        )
    finally:
        conn.close()


@pytest.fixture
def tls(tmp_path: Path) -> tuple[Path, Path]:
    return certificate(tmp_path)


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scripts.pr_approval_http.time.time", lambda: NOW)


def sign_in(running: tuple, pr: int | None = None) -> str:
    """Admin's server-side handoff followed by the browser redemption."""
    status, minted, _ = call(
        running, "POST", PATH + "/handoff", headers={"X-MatchForge-Owner-Session": TOKEN}
    )
    assert status == 200
    query = f"code={minted['code']}" + (f"&pr={pr}" if pr else "")
    status, page, headers = call(running, "GET", f"{PATH}/session?{query}")
    assert status == 200
    target = PATH + (f"?pr={pr}" if pr else "")
    assert f'content="0;url={target}"' in page
    cookie = headers["set-cookie"]
    assert cookie.startswith(f"{COOKIE}={TOKEN};")
    for attribute in ("Path=/", "Secure", "HttpOnly", "SameSite=Strict", "Expires="):
        assert attribute in cookie
    assert "Domain" not in cookie
    return f"{COOKIE}={TOKEN}"


def enroll(running: tuple) -> None:
    """A local Touch ID enrollment (Issue #430): no Admin session or GitHub involved."""
    secret = secrets.token_hex(32)
    pairing = hashlib.sha256(bytes.fromhex(secret)).hexdigest()
    status, opened, _ = call(running, "POST", ENROLL + "/open", {"pairing": pairing})
    assert status == 200, opened
    paired = {"session": opened["session"], "secret": secret}
    status, options, _ = call(running, "POST", ENROLL + "/options", paired)
    assert status == 200, options
    assert options["publicKey"]["authenticatorSelection"]["userVerification"] == "required"
    attestation = registration_response(options["publicKey"]["challenge"], 69)
    status, _, _ = call(running, "POST", ENROLL + "/register", {**paired, "response": attestation})
    assert status == 200
    status, state, _ = call(running, "POST", ENROLL + "/state", paired)
    assert status == 200 and state["state"] == "candidate"
    running[2].signed.add((state["message"], SIGNED))
    status, done, _ = call(running, "POST", ENROLL + "/finish", {**paired, "signature": SIGNED})
    assert (status, done) == (200, {"completed": True})
    status, check, _ = call(running, "POST", ENROLL + "/verify-options", paired)
    assert status == 200
    proof = fixture_assertion(base64url_to_bytes(check["publicKey"]["challenge"]))
    status, verified, _ = call(running, "POST", ENROLL + "/verify", {**paired, "response": proof})
    assert (status, verified) == (200, {"verified": True})


def test_enrollment_completes_while_github_is_down_and_survives_restart(
    tmp_path: Path, tls: tuple[Path, Path]
) -> None:
    path = tmp_path / "passkeys.sqlite3"
    with serve(tls, store(path), GitHubDown(), session) as running:
        cookie = sign_in(running)
        status, page, _ = call(running, "GET", PATH, cookie=cookie)
        assert status == 200
        assert "make owner-auth-enroll" in page and "Manage passkeys (0 enrolled)" in page
        assert "GitHub could not be reached" in page
        assert "do not need GitHub" in page
        enroll(running)
        status, page, _ = call(running, "GET", PATH, cookie=cookie)
        assert status == 200 and "Manage passkeys (1 enrolled)" in page
    # A service restart reopens the same owner-only store.
    with serve(tls, store(path), TestView(), session) as restarted:
        assert restarted[2].active() == [CREDENTIAL_ID]
        status, page, _ = call(restarted, "GET", PATH, cookie=cookie)
        assert status == 200 and "Manage passkeys (1 enrolled)" in page


def test_decisions_and_status_fail_closed_with_an_actionable_reason(
    tmp_path: Path, tls: tuple[Path, Path]
) -> None:
    approvals = store(tmp_path / "passkeys.sqlite3")
    with serve(tls, approvals, GitHubDown(), session) as running:
        status, body, _ = call(
            running, "GET", PATH + "/status", headers={"X-MatchForge-Owner-Session": TOKEN}
        )
        assert status == 503 and body["code"] == "github_unavailable"
        assert "connection timed out" in body["error"]
        cookie = sign_in(running)
        request = {"number": SCOPE.number, "binding": SCOPE.fingerprint, "decision": "approve"}
        status, body, _ = call(running, "POST", PATH + "/prepare", request, cookie=cookie)
        assert status == 503 and body["code"] == "github_unavailable"
        assert "No decision was recorded" in body["error"]
        assert "token" not in body["error"].lower()
        assert approvals.decision(SCOPE) is None


def test_handoff_rejects_browsers_replays_and_invalid_sessions(
    tmp_path: Path, tls: tuple[Path, Path]
) -> None:
    with serve(tls, store(tmp_path / "passkeys.sqlite3"), TestView(), session) as running:
        # A web page would always send Origin; only Admin's server may mint codes.
        status, _, _ = call(
            running,
            "POST",
            PATH + "/handoff",
            headers={"X-MatchForge-Owner-Session": TOKEN, "Origin": "https://evil.test"},
        )
        assert status == 403
        status, body, _ = call(
            running, "POST", PATH + "/handoff", headers={"X-MatchForge-Owner-Session": "forged"}
        )
        assert (status, body["code"]) == (403, "owner_session_invalid")
        status, minted, _ = call(
            running, "POST", PATH + "/handoff", headers={"X-MatchForge-Owner-Session": TOKEN}
        )
        target = f"{PATH}/session?code={minted['code']}"
        assert call(running, "GET", target)[0] == 200
        status, page, headers = call(running, "GET", target)
        assert status == 403 and "set-cookie" not in headers
        assert "Manage owner passkeys" in page
        assert call(running, "GET", f"{PATH}/session?code={'f' * 64}")[0] == 403
        # The handoff cookie is still subject to the same write protections.
        cookie = f"{COOKIE}={TOKEN}"
        status, _, _ = call(
            running,
            "POST",
            PATH + "/revocation-message",
            {},
            cookie=cookie,
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert status == 403


def test_expired_handoff_codes_are_refused(
    tmp_path: Path, tls: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    with serve(tls, store(tmp_path / "passkeys.sqlite3"), TestView(), session) as running:
        _, minted, _ = call(
            running, "POST", PATH + "/handoff", headers={"X-MatchForge-Owner-Session": TOKEN}
        )
        real = time.monotonic
        # Age the code beyond its 60-second lifetime without sleeping.
        monkeypatch.setattr("scripts.pr_approval_http.time.monotonic", lambda: real() + 61)
        status, _, headers = call(running, "GET", f"{PATH}/session?code={minted['code']}")
        assert status == 403 and "set-cookie" not in headers


def test_an_expired_cookie_explains_how_to_sign_in_again(
    tmp_path: Path, tls: tuple[Path, Path]
) -> None:
    with serve(tls, store(tmp_path / "passkeys.sqlite3"), TestView(), session) as running:
        status, page, _ = call(running, "GET", PATH, cookie=f"{COOKIE}=1.expired.{'0' * 64}")
        assert status == 403 and "expired or was not accepted" in page
        status, page, _ = call(running, "GET", PATH)
        assert status == 403 and "no owner session yet" in page


def test_a_client_that_leaves_does_not_cause_a_secondary_failure(
    tmp_path: Path, tls: tuple[Path, Path], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, "matchforge-delivery")
    with serve(tls, store(tmp_path / "passkeys.sqlite3"), SlowGitHub(0.5), session) as running:
        port, context, _ = running
        raw = socket.create_connection(("127.0.0.1", port), timeout=5)
        client = context.wrap_socket(raw, server_hostname="localhost")
        client.sendall(
            f"GET {PATH}/status HTTP/1.1\r\nHost: localhost:8443\r\n"
            f"X-MatchForge-Owner-Session: {TOKEN}\r\n\r\n".encode()
        )
        client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
        client.close()
        time.sleep(1.0)
        # The service still answers, and nothing was logged as a server error.
        status, _, _ = call(
            running, "GET", PATH + "/status", headers={"X-MatchForge-Owner-Session": TOKEN}
        )
        assert status == 200
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("disconnected" in r.getMessage() for r in caplog.records)


class FakeView(ApprovalView):
    """The real queue logic with GitHub replaced by a scripted loader."""

    def __init__(self, outcomes: list[Any]) -> None:
        self.outcomes = outcomes
        self.calls = 0
        self.lock = threading.Lock()
        self.cached = (0.0, [])
        self.good = (0.0, [])
        self.failure = None
        self.worker = None
        self.generation = 0
        self.wait, self.retry_delay = 1.0, 0.0

    def load(self) -> list[dict[str, Any]]:
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, float):
            time.sleep(outcome)
            return []
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def test_queue_retries_a_transient_github_failure() -> None:
    view = FakeView([GitHubError("GET", 0), [{"number": 1}]])
    assert view.snapshot() == Snapshot([{"number": 1}])
    assert view.calls == 2


def test_queue_reports_a_sanitized_reason_after_bounded_retries() -> None:
    view = FakeView([GitHubError("GET", 0), GitHubError("GET", 0)])
    with pytest.raises(ReviewsUnavailable, match="connection timed out"):
        view.snapshot()
    assert view.calls == 2


def test_queue_shows_the_last_good_reviews_while_github_recovers() -> None:
    view = FakeView([[{"number": 7}], GitHubError("GET", 401), GitHubError("GET", 401)])
    assert view.recent() == [{"number": 7}]
    view.invalidate()
    snapshot = view.snapshot()
    assert snapshot.reviews == [{"number": 7}]
    assert snapshot.stale_seconds is not None
    assert snapshot.notice and "refused the Owner Authorization App credentials" in snapshot.notice


def test_a_hung_github_call_cannot_hold_the_page_beyond_the_wait() -> None:
    view = FakeView([3.0])
    started = time.monotonic()
    with pytest.raises(ReviewsUnavailable, match="slowly"):
        view.snapshot()
    assert time.monotonic() - started < 2
    # The refresh is single-flight: a second page does not start another call.
    with pytest.raises(ReviewsUnavailable):
        view.snapshot()
    assert view.calls == 1
