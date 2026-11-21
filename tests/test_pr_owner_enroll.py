"""Issue #430: local, resumable owner passkey enrollment without GitHub."""

from __future__ import annotations

import hashlib
import json
import secrets
from pathlib import Path
from threading import Thread
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from webauthn.helpers import base64url_to_bytes

from scripts import pr_owner_enroll
from scripts.pr_approval_http import SessionUnavailable
from scripts.pr_approval_view import ReviewsUnavailable
from scripts.pr_github import GitHubError
from scripts.pr_owner_cli import OwnerError, Paths
from scripts.pr_owner_enroll import Enrollment, Service, ServiceDown
from scripts.pr_passkey import ApprovalError, Approvals, check_code
from scripts.pr_policy import OwnerDecisions
from tests.test_pr_approval_http import LocalHTTP
from tests.test_pr_owner_auth import keypair
from tests.test_pr_owner_auth import sign as ssh_sign
from tests.test_pr_passkey import (
    CREDENTIAL_ID,
    NOW,
    RP,
    SCOPE,
    fixture_assertion,
    registration_response,
)

COUNTER = 0  # the simulated authenticator's signature counter


@pytest.fixture(autouse=True)
def fresh_counter() -> None:
    global COUNTER
    COUNTER = 0


@pytest.fixture
def owner(tmp_path: Path) -> tuple[Path, OwnerDecisions]:
    key = keypair(tmp_path / "owner")
    return key, OwnerDecisions(key.with_suffix(".pub"))


@pytest.fixture
def store(tmp_path: Path, owner: tuple[Path, OwnerDecisions]) -> Approvals:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    return Approvals(state / "passkeys.sqlite3", RP, owner[1].verify)


def pair() -> tuple[str, str]:
    secret = secrets.token_hex(32)
    return secret, hashlib.sha256(bytes.fromhex(secret)).hexdigest()


def touch_id_register(call: Any, session: str, secret: str, flags: int = 69) -> dict:
    options = call("options", {"session": session, "secret": secret})
    assert options["publicKey"]["authenticatorSelection"]["userVerification"] == "required"
    response = registration_response(options["publicKey"]["challenge"], flags)
    return dict(call("register", {"session": session, "secret": secret, "response": response}))


def touch_id_verify(call: Any, session: str, secret: str, count: int | None = None) -> None:
    global COUNTER
    COUNTER = count if count is not None else COUNTER + 1
    count = COUNTER
    options = call("verify-options", {"session": session, "secret": secret})
    challenge = base64url_to_bytes(options["publicKey"]["challenge"])
    call(
        "verify",
        {
            "session": session,
            "secret": secret,
            "response": fixture_assertion(challenge, count=count),
        },
    )


class Direct:
    """The HTTP actions, called on the store as the server dispatches them."""

    def __init__(self, store: Approvals, now: int = NOW) -> None:
        self.store, self.now = store, now

    def __call__(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        store, now = self.store, self.now
        if action == "open":
            return store.open_enrollment(body["pairing"], now, body.get("another") is True)
        session, secret = body["session"], body["secret"]
        if action == "state":
            return store.enrollment_state(session, secret, now)
        if action == "options":
            return store.enrollment_options(session, secret, now)
        if action == "register":
            return store.enrollment_register(session, secret, body["response"], now)
        if action == "finish":
            store.enrollment_finish(session, secret, body["signature"], now)
            return {"completed": True}
        if action == "verify-options":
            return store.verification_options(session, secret, now)
        if action == "verify":
            store.verification_finish(session, secret, body["response"], now)
            return {"verified": True}
        raise AssertionError(action)


# -- store ----------------------------------------------------------------


def test_enrollment_persists_and_is_verified_with_a_fresh_assertion_after_restart(
    store: Approvals, owner: tuple[Path, OwnerDecisions]
) -> None:
    key, _ = owner
    secret, pairing = pair()
    call = Direct(store)
    session = call("open", {"pairing": pairing})["session"]
    with pytest.raises(ApprovalError):  # user presence without user verification
        touch_id_register(call, session, secret, flags=65)
    check = touch_id_register(call, session, secret)["check"]
    assert check == check_code(CREDENTIAL_ID)
    state = call("state", {"session": session, "secret": secret})
    assert (state["state"], state["check"]) == ("candidate", check)
    with pytest.raises(ApprovalError):  # an agent's text is not the owner key
        store.enrollment_finish(session, secret, "agent session", NOW)
    assert store.active() == []
    signature = ssh_sign(key, state["message"])
    store.enrollment_finish(session, secret, signature, NOW + 1)
    store.enrollment_finish(session, secret, signature, NOW + 2)  # a lost reply is retried
    # The service restarts; the session and credential survive in the database.
    restarted = Direct(Approvals(store.path, RP, store.verify_owner), NOW + 30)
    assert restarted("state", {"session": session, "secret": secret})["state"] == "enrolled"
    touch_id_verify(restarted, session, secret)
    assert restarted("state", {"session": session, "secret": secret})["state"] == "verified"
    assert restarted.store.active() == [CREDENTIAL_ID]
    # The enrolled passkey decides PRs; its counter advanced past the check.
    challenge = restarted.store.begin(SCOPE, "approve", NOW + 40)
    with pytest.raises(ApprovalError):
        restarted.store.finish(
            challenge.nonce, SCOPE, fixture_assertion(challenge.value, count=1), NOW + 41
        )
    restarted.store.finish(
        challenge.nonce, SCOPE, fixture_assertion(challenge.value, count=2), NOW + 41
    )
    assert restarted.store.decision(SCOPE) == "approve"


def test_session_requires_the_pairing_secret_and_expires(store: Approvals) -> None:
    secret, pairing = pair()
    session = store.open_enrollment(pairing, NOW)["session"]
    for wrong in (secrets.token_hex(32), "not-hex"):
        with pytest.raises(ApprovalError):
            store.enrollment_options(session, wrong, NOW)
    with pytest.raises(ApprovalError):
        store.enrollment_state(secrets.token_hex(32), secret, NOW)
    with pytest.raises(ApprovalError, match="expired"):
        store.enrollment_options(session, secret, NOW + 900)
    with pytest.raises(ApprovalError):
        store.open_enrollment("A" * 64, NOW)


def test_registration_prompt_expires_and_sessions_are_rate_limited(store: Approvals) -> None:
    secret, pairing = pair()
    session = store.open_enrollment(pairing, NOW)["session"]
    options = store.enrollment_options(session, secret, NOW)
    response = registration_response(options["publicKey"]["challenge"], 69)
    with pytest.raises(ApprovalError, match="expired"):
        store.enrollment_register(session, secret, response, NOW + 120)
    for _ in range(5):
        store.open_enrollment(pair()[1], NOW + 1)
    with pytest.raises(ApprovalError, match="Too many"):
        store.open_enrollment(pair()[1], NOW + 1)
    assert store.open_enrollment(pair()[1], NOW + 901)["session"]


def test_verification_assertion_is_never_a_pr_decision(
    store: Approvals, owner: tuple[Path, OwnerDecisions]
) -> None:
    secret, pairing = pair()
    call = Direct(store)
    session = call("open", {"pairing": pairing})["session"]
    touch_id_register(call, session, secret)
    message = call("state", {"session": session, "secret": secret})["message"]
    store.enrollment_finish(session, secret, ssh_sign(owner[0], message), NOW)
    options = store.verification_options(session, secret, NOW)
    proof = fixture_assertion(base64url_to_bytes(options["publicKey"]["challenge"]), count=5)
    challenge = store.begin(SCOPE, "approve", NOW)
    with pytest.raises(ApprovalError):
        store.finish(challenge.nonce, SCOPE, proof, NOW)
    with pytest.raises(ApprovalError):  # verification needs its own fresh challenge
        store.verification_finish(session, secret, fixture_assertion(challenge.value), NOW)
    assert store.decision(SCOPE) is None


# -- HTTPS transport: no Admin session, API or GitHub ------------------------


class GitHubDown:
    """Every GitHub-backed view call fails as during an outage."""

    def recent(self) -> list:
        raise GitHubError(0, "GitHub unreachable")

    def snapshot(self) -> Any:
        raise ReviewsUnavailable("GitHub could not be reached (connection timed out or failed).")

    def current(self, _number: int) -> tuple:
        raise GitHubError(0, "GitHub unreachable")

    def invalidate(self) -> None:
        return


def api_down(_token: str) -> bool:
    raise SessionUnavailable


def tls_identity(directory: Path) -> tuple[Path, Path]:
    import subprocess

    directory.mkdir()
    certificate, key, config = (directory / name for name in ("c.crt", "c.key", "c.cnf"))
    config.write_text(
        "[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=ext\n"
        "[dn]\nCN=localhost\n[ext]\nsubjectAltName=DNS:localhost\n"
    )
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:P-256",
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


class Running:
    def __init__(self, store: Approvals, certificate: Path, key: Path) -> None:
        self.server = LocalHTTP(
            store, GitHubDown(), api_down, lambda: None, certificate, key, False
        )
        self.thread = Thread(target=self.server.serve_forever)
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


def test_https_enrollment_works_while_github_and_the_admin_api_are_down(
    tmp_path: Path, store: Approvals, owner: tuple[Path, OwnerDecisions], monkeypatch
) -> None:
    monkeypatch.setattr("scripts.pr_approval_http.time.time", lambda: NOW)
    certificate, key = tls_identity(tmp_path / "tls")
    running = Running(store, certificate, key)
    try:
        client = Service(cafile=certificate, port=running.server.server_port)
        secret, pairing = pair()
        session = client.call("open", {"pairing": pairing})["session"]
        touch_id_register(client.call, session, secret)
        message = client.call("state", {"session": session, "secret": secret})["message"]
        signature = ssh_sign(owner[0], message)
        # Restart the service mid-enrollment: the client sees an outage, then resumes.
        running.stop()
        with pytest.raises(ServiceDown):
            client.call("state", {"session": session, "secret": secret})
        running = Running(Approvals(store.path, RP, store.verify_owner), certificate, key)
        client = Service(cafile=certificate, port=running.server.server_port)
        client.call("finish", {"session": session, "secret": secret, "signature": signature})
        touch_id_verify(client.call, session, secret)
        assert client.call("state", {"session": session, "secret": secret})["state"] == "verified"
        # A wrong secret or a foreign origin is refused.
        with pytest.raises(OwnerError):
            client.call("state", {"session": session, "secret": secrets.token_hex(32)})
    finally:
        running.stop()
    assert store.active() == [CREDENTIAL_ID]


def test_https_enrollment_refuses_cross_origin_requests(tmp_path: Path, store: Approvals) -> None:
    import ssl
    from http.client import HTTPSConnection

    certificate, key = tls_identity(tmp_path / "tls")
    running = Running(store, certificate, key)
    try:
        page = HTTPSConnection(
            "localhost",
            running.server.server_port,
            context=ssl.create_default_context(cafile=str(certificate)),
        )
        page.request("GET", "/admin/approvals/enroll", headers={"Host": "localhost:8443"})
        reply = page.getresponse()
        html = reply.read().decode()
        assert reply.status == 200 and "enroll.js" in html and "Create passkey" in html
        for origin in ("http://127.0.0.1:3000", "https://evil.example"):
            conn = HTTPSConnection(
                "localhost",
                running.server.server_port,
                context=ssl.create_default_context(cafile=str(certificate)),
            )
            conn.request(
                "POST",
                "/admin/approvals/enroll/open",
                json.dumps({"pairing": pair()[1]}),
                {"Host": "localhost:8443", "Origin": origin, "Content-Type": "application/json"},
            )
            assert conn.getresponse().status == 403
        # The old Admin-session enrollment actions are gone.
        conn = HTTPSConnection(
            "localhost",
            running.server.server_port,
            context=ssl.create_default_context(cafile=str(certificate)),
        )
        conn.request(
            "POST",
            "/admin/approvals/register",
            "{}",
            {"Host": "localhost:8443", "Origin": RP.origin, "Content-Type": "application/json"},
        )
        assert conn.getresponse().status in {403, 503}
    finally:
        running.stop()
    assert store.active() == []


# -- terminal workflow ------------------------------------------------------


class FakeService:
    """The local service plus a simulated browser and scripted outages."""

    def __init__(self, store: Approvals) -> None:
        self.store, self.direct = store, Direct(store)
        self.down = 0
        self.opened = 0
        self.pairing: tuple[str, str] | None = None

    def call(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        if self.down:
            self.down -= 1
            if not self.down:  # the restarted service reopens the same database
                self.direct = Direct(Approvals(self.store.path, RP, self.store.verify_owner))
            raise ServiceDown("connection refused")
        self.opened += action == "open"
        return self.direct(action, body)

    def browser(self, url: str) -> None:
        fragment = parse_qs(urlsplit(url).fragment)
        self.pairing = (fragment["s"][0], fragment["k"][0])
        assert url.startswith("https://localhost:8443/admin/approvals/enroll#")

    def tick(self, _seconds: float) -> None:
        """The owner acts in the browser between terminal polls."""
        if self.pairing is None or self.down:
            return
        session, secret = self.pairing
        state = self.direct("state", {"session": session, "secret": secret})["state"]
        if state == "waiting":
            touch_id_register(self.direct, session, secret)
        elif state == "enrolled":
            touch_id_verify(self.direct, session, secret)


def workflow(
    paths: Paths, service: FakeService, key: Path, verify: Any, **overrides: Any
) -> Enrollment:
    settings: dict[str, Any] = {
        "open_browser": service.browser,
        "ask": lambda _prompt, _expected: None,
        "clock": lambda: NOW,
        "sleep": service.tick,
        "out": lambda _line: None,
    }
    settings.update(overrides)
    return Enrollment(paths, service, lambda message: ssh_sign(key, message), verify, **settings)


def test_terminal_workflow_enrolls_verifies_and_records_setup_progress(
    tmp_path: Path, store: Approvals, owner: tuple[Path, OwnerDecisions]
) -> None:
    paths = Paths(tmp_path / "local")
    service = FakeService(store)
    assert workflow(paths, service, owner[0], owner[1].verify).run() == 0
    assert store.active() == [CREDENTIAL_ID]
    assert not (paths.root / "enrollment.json").exists()
    progress = json.loads((paths.root / "setup.json").read_text())
    assert progress["passkey enrollment"]["verified"] is True
    # Rerunning with a passkey enrolled only repeats the Touch ID check.
    (paths.root / "setup.json").unlink()
    lines: list[str] = []
    assert workflow(paths, service, owner[0], owner[1].verify, out=lines.append).run() == 0
    assert service.opened == 2 and any("only confirms one" in line for line in lines)
    assert store.active() == [CREDENTIAL_ID]
    assert json.loads((paths.root / "setup.json").read_text())["passkey enrollment"]["verified"]


def test_interrupted_enrollment_resumes_the_same_session(
    tmp_path: Path, store: Approvals, owner: tuple[Path, OwnerDecisions]
) -> None:
    paths = Paths(tmp_path / "local")
    service = FakeService(store)

    def interrupted(_prompt: str, _expected: str) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        workflow(paths, service, owner[0], owner[1].verify, ask=interrupted).run()
    record = json.loads((paths.root / "enrollment.json").read_text())
    assert (paths.root / "enrollment.json").stat().st_mode & 0o077 == 0
    assert store.active() == []
    assert workflow(paths, service, owner[0], owner[1].verify).run() == 0
    assert service.opened == 1 and service.pairing == (record["session"], record["secret"])
    assert store.active() == [CREDENTIAL_ID]


def test_service_restart_during_enrollment_is_retried_without_losing_the_session(
    tmp_path: Path, store: Approvals, owner: tuple[Path, OwnerDecisions]
) -> None:
    paths = Paths(tmp_path / "local")
    service = FakeService(store)
    lines: list[str] = []
    original = service.tick

    def restart_once(seconds: float) -> None:
        original(seconds)
        if not getattr(service, "restarted", False):
            service.restarted = True  # type: ignore[attr-defined]
            service.down = 3

    flow = workflow(paths, service, owner[0], owner[1].verify, sleep=restart_once, out=lines.append)
    assert flow.run() == 0
    assert any("not answering" in line for line in lines)
    assert any("session was kept" in line for line in lines)
    assert store.active() == [CREDENTIAL_ID]


def test_expired_session_reports_clearly_and_trusts_nothing(
    tmp_path: Path, store: Approvals, owner: tuple[Path, OwnerDecisions]
) -> None:
    paths = Paths(tmp_path / "local")
    service = FakeService(store)
    times = iter(range(NOW, NOW + 10_000, 300))
    flow = workflow(
        paths, service, owner[0], owner[1].verify, clock=lambda: next(times), sleep=lambda _s: None
    )
    with pytest.raises(OwnerError, match="expired"):
        flow.run()
    assert not (paths.root / "enrollment.json").exists()
    assert store.active() == []


def test_unreachable_service_fails_fast_with_the_repair_command(tmp_path: Path) -> None:
    class Down:
        def call(self, _action: str, _body: dict) -> dict:
            raise ServiceDown("connection refused")

    flow = Enrollment(Paths(tmp_path), Down(), lambda m: m, lambda m, s: True)
    with pytest.raises(OwnerError, match="owner-auth-doctor"):
        flow.run()


def test_a_signature_from_another_key_is_never_submitted(
    tmp_path: Path, store: Approvals, owner: tuple[Path, OwnerDecisions]
) -> None:
    (tmp_path / "other").mkdir()
    other = keypair(tmp_path / "other" / "key")
    paths = Paths(tmp_path / "local")
    service = FakeService(store)
    with pytest.raises(OwnerError, match="pinned owner key"):
        workflow(paths, service, other, owner[1].verify).run()
    assert store.active() == []


def test_enrollment_code_never_imports_a_github_client() -> None:
    source = Path(pr_owner_enroll.__file__).read_text()
    assert "pr_github" not in source and "gh_client" not in source


def test_activation_refuses_before_a_verified_enrollment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import pr_owner_setup

    monkeypatch.setattr(pr_owner_setup, "require_owner_terminal", lambda: None)

    def no_github(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("activation must not reach GitHub")

    monkeypatch.setattr(pr_owner_setup, "gh", no_github)
    setup = pr_owner_setup.Setup(Paths(tmp_path))
    with pytest.raises(OwnerError, match="owner-auth-enroll"):
        setup.activate()
    setup.mark("passkey enrollment")  # enrolled but never verified with Touch ID
    with pytest.raises(OwnerError, match="final Touch ID"):
        setup.activate()


def test_enrolled_but_unverified_passkey_can_be_verified_later(
    store: Approvals, owner: tuple[Path, OwnerDecisions]
) -> None:
    secret, pairing = pair()
    call = Direct(store)
    session = call("open", {"pairing": pairing})["session"]
    touch_id_register(call, session, secret)
    message = call("state", {"session": session, "secret": secret})["message"]
    store.enrollment_finish(session, secret, ssh_sign(owner[0], message), NOW + 800)
    # Signing opened a fresh window for the Touch ID check.
    later = Direct(store, NOW + 1000)
    assert later("state", {"session": session, "secret": secret})["expires"] == NOW + 1700
    with pytest.raises(ApprovalError, match="expired"):
        Direct(store, NOW + 1700)("state", {"session": session, "secret": secret})
    # A new run verifies the stored passkey without enrolling another one.
    retry_secret, retry_pairing = pair()
    later = Direct(store, NOW + 2000)
    opened = later("open", {"pairing": retry_pairing})
    assert opened["mode"] == "verify"
    with pytest.raises(ApprovalError):
        touch_id_register(later, opened["session"], retry_secret)
    touch_id_verify(later, opened["session"], retry_secret)
    state = later("state", {"session": opened["session"], "secret": retry_secret})
    assert (state["state"], state["check"]) == ("verified", check_code(CREDENTIAL_ID))
    assert later("open", {"pairing": pair()[1], "another": True})["mode"] == "enroll"


def enrolled_store(store: Approvals, key: Path) -> None:
    secret, pairing = pair()
    call = Direct(store)
    session = call("open", {"pairing": pairing})["session"]
    touch_id_register(call, session, secret)
    message = call("state", {"session": session, "secret": secret})["message"]
    store.enrollment_finish(session, secret, ssh_sign(key, message), NOW)


class ManagedService:
    def __init__(self, store: Approvals) -> None:
        self.store, self.direct = store, Direct(store)

    def call(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        store, now = self.store, NOW
        if action == "open":
            return store.open_enrollment(body["pairing"], now, manage=body.get("manage") is True)
        session, secret = body["session"], body["secret"]
        listed = store.passkeys(session, secret, now)
        if action == "passkeys":
            return {"passkeys": listed}
        if action == "revocation-message":
            return {"message": store.revocation_message(base64url_to_bytes(body["id"]))}
        if action == "revoke":
            store.revoke(base64url_to_bytes(body["id"]), body["signature"], now)
            return {"completed": True}
        raise AssertionError(action)


def test_offline_listing_and_ssh_signed_revocation(
    tmp_path: Path, store: Approvals, owner: tuple[Path, OwnerDecisions]
) -> None:
    from scripts.pr_owner_enroll import Management

    enrolled_store(store, owner[0])
    lines: list[str] = []
    service = ManagedService(store)
    assert Management(service, out=lines.append).show() == 0
    assert any(check_code(CREDENTIAL_ID) in line for line in lines)
    with pytest.raises(OwnerError, match="No single"):
        Management(service, out=lines.append).revoke("0000-0000")
    (tmp_path / "imposter").mkdir()  # the signing helper names files by message
    other = keypair(tmp_path / "imposter" / "key")
    imposter = Management(
        service,
        lambda m: ssh_sign(other, m),
        owner[1].verify,
        ask=lambda _p, _e: None,
        out=lines.append,
    )
    with pytest.raises(OwnerError, match="pinned owner key"):
        imposter.revoke(check_code(CREDENTIAL_ID))
    assert store.active() == [CREDENTIAL_ID]
    manager = Management(
        service,
        lambda m: ssh_sign(owner[0], m),
        owner[1].verify,
        ask=lambda _p, _e: None,
        out=lines.append,
    )
    assert manager.revoke(check_code(CREDENTIAL_ID).lower()) == 0
    assert store.active() == []


def test_manage_session_cannot_register_a_passkey(store: Approvals) -> None:
    secret, pairing = pair()
    opened = store.open_enrollment(pairing, NOW, manage=True)
    assert opened["mode"] == "manage"
    with pytest.raises(ApprovalError):
        store.enrollment_options(opened["session"], secret, NOW)


def test_admin_passkey_page_renders_while_github_is_down(tmp_path: Path, store: Approvals) -> None:
    import ssl
    from http.client import HTTPSConnection

    certificate, key = tls_identity(tmp_path / "tls")
    server = LocalHTTP(
        store, GitHubDown(), lambda token: token == "ok", lambda: None, certificate, key, False
    )
    thread = Thread(target=server.serve_forever)
    thread.start()
    try:
        conn = HTTPSConnection(
            "localhost",
            server.server_port,
            context=ssl.create_default_context(cafile=str(certificate)),
        )
        conn.request(
            "GET",
            "/admin/approvals",
            headers={"Host": "localhost:8443", "Cookie": "mf_owner_session=ok"},
        )
        reply = conn.getresponse()
        html = reply.read().decode()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert reply.status == 200
    assert "GitHub could not be reached" in html and "make owner-auth-enroll" in html
    assert "No assessed high-risk" not in html


def test_setup_completion_keeps_the_touch_id_verification(tmp_path: Path) -> None:
    from scripts import pr_owner_setup

    setup = pr_owner_setup.Setup(Paths(tmp_path))
    setup.mark("passkey enrollment", check="ABCD-1234", verified=True)
    setup.mark("passkey enrollment")  # Setup.run records the finished step afterwards
    assert setup.progress()["passkey enrollment"]["verified"] is True
