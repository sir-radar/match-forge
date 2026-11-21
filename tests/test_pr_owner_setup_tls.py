"""Issue #425: macOS localhost TLS identity and System keychain trust in setup."""

import base64
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts import pr_owner_setup as setup
from scripts.pr_authority import LABEL
from scripts.pr_owner_cli import OwnerError, Paths

PUBLIC_KEY = (
    "-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE\n-----END PUBLIC KEY-----\n"
)
OTHER_KEY = (
    "-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAF\n-----END PUBLIC KEY-----\n"
)
SECRET = "-----BEGIN EC PRIVATE KEY-----"

# `/usr/bin/openssl x509 -noout -text -certopt no_sigdump,no_serial` (LibreSSL 3.3)
GOOD_TEXT = """Certificate:
    Data:
        Version: 3 (0x2)
    Signature Algorithm: ecdsa-with-SHA256
        Issuer: CN=localhost, O=MatchForge Owner Authorization
        Validity
            Not Before: Nov 21 15:33:15 2026 GMT
            Not After : Dec 23 15:33:15 2027 GMT
        Subject: CN=localhost, O=MatchForge Owner Authorization
        Subject Public Key Info:
            Public Key Algorithm: id-ecPublicKey
                Public-Key: (256 bit)
                pub:
                    04:f8:50:2f:49
                ASN1 OID: prime256v1
                NIST CURVE: P-256
        X509v3 extensions:
            X509v3 Subject Alternative Name:
                DNS:localhost
            X509v3 Basic Constraints: critical
                CA:FALSE
            X509v3 Key Usage: critical
                Digital Signature
            X509v3 Extended Key Usage:
                TLS Web Server Authentication
"""
# The incident's certificate: `req -newkey ec -pkeyopt ...` wrote explicit parameters.
EXPLICIT_TEXT = GOOD_TEXT.replace(
    "                ASN1 OID: prime256v1\n                NIST CURVE: P-256\n",
    "                Field Type: prime-field\n"
    "                Prime:\n"
    "                Cofactor:  1 (0x1)\n",
)


def pem(tag: bytes) -> str:
    body = base64.b64encode(b"matchforge-test-certificate-" + tag).decode()
    return f"-----BEGIN CERTIFICATE-----\n{body}\n-----END CERTIFICATE-----\n"


def identity(tag: bytes = b"good", **changes: Any) -> setup.TlsIdentity:
    base = setup.TlsIdentity(pem(tag), GOOD_TEXT, PUBLIC_KEY, PUBLIC_KEY, True)
    return replace(base, **changes)


def test_valid_identity_has_no_problems() -> None:
    assert setup.tls_problems(identity()) == []
    spaced = GOOD_TEXT.replace("CN=localhost, O=", "CN = localhost, O = ")  # OpenSSL 3 style
    assert setup.tls_problems(identity(text=spaced)) == []


@pytest.mark.parametrize(
    ("changes", "needle"),
    [
        ({"text": EXPLICIT_TEXT}, "named-curve"),
        ({"key_public": OTHER_KEY}, "does not match"),
        ({"key_public": "", "cert_public": ""}, "does not match"),
        ({"fresh": False}, "expires"),
        ({"text": GOOD_TEXT.replace("DNS:localhost\n", "DNS:localhost, DNS:evil.test\n")}, "Alt"),
        ({"text": GOOD_TEXT.replace("CA:FALSE", "CA:TRUE")}, "Basic Constraints"),
        ({"text": GOOD_TEXT.replace("TLS Web Server", "TLS Web Client")}, "Extended Key"),
        ({"text": GOOD_TEXT.replace("                Digital Signature\n", "")}, "Key Usage"),
        (
            {
                "text": GOOD_TEXT.replace(
                    "Subject: CN=localhost, O=MatchForge Owner Authorization",
                    "Subject: CN=localhost",
                )
            },
            "subject",
        ),
        (
            {
                "text": GOOD_TEXT.replace(
                    "Issuer: CN=localhost, O=MatchForge Owner Authorization", "Issuer: CN=Some CA"
                )
            },
            "self-signed",
        ),
        ({"text": GOOD_TEXT.replace("ecdsa-with-SHA256", "ecdsa-with-SHA1")}, "signature"),
    ],
)
def test_invalid_identities_are_rejected(changes: dict[str, Any], needle: str) -> None:
    problems = setup.tls_problems(identity(**changes))
    assert any(needle in problem for problem in problems), problems


def test_generation_uses_named_curve_and_stages_the_pair() -> None:
    script = setup.tls_generate_script()
    assert "umask 077" in script and script.startswith("set -e;")
    assert "ecparam -name prime256v1 -param_enc named_curve -genkey -noout" in script
    assert "-pkeyopt" not in script and "-newkey" not in script
    assert "basicConstraints=critical,CA:FALSE" in script
    assert "keyUsage=critical,digitalSignature" in script
    assert "extendedKeyUsage=serverAuth" in script and "subjectAltName=DNS:localhost" in script
    assert script.index(f"-out {setup.TLS_CERT}.new") < script.index(f"mv -f {setup.TLS_KEY}.new")


def test_trust_is_ssl_and_localhost_scoped_in_the_admin_domain() -> None:
    command = setup.tls_trust_command()
    assert "trustAsRoot" not in command and command[command.index("-r") + 1] == "trustRoot"
    assert command[command.index("-p") + 1] == "ssl"
    assert command[command.index("-s") + 1] == "localhost"
    assert "-d" in command and command[command.index("-k") + 1] == setup.SYSTEM_KEYCHAIN


def completed(code: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, out, err)


def test_preflight_reports_macos_rejection_without_anchoring_trust(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_sh(*argv: str, **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return completed(1, "Cert Verify Result: CSSMERR_TP_INVALID_CERTIFICATE\n---\n")

    monkeypatch.setattr(setup, "sh", fake_sh)
    reason = setup.tls_rejected_by_macos(pem(b"x"))
    assert reason == "Cert Verify Result: CSSMERR_TP_INVALID_CERTIFICATE"
    assert calls[0][:2] == ("security", "verify-cert") and "-r" in calls[0]
    assert not Path(calls[0][calls[0].index("-c") + 1]).exists()  # temporary copy removed

    monkeypatch.setattr(setup, "sh", lambda *a, **k: completed(0))
    assert setup.tls_rejected_by_macos(pem(b"x")) == ""


def test_trust_check_uses_no_explicit_anchor(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_sh(*argv: str, **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return completed(0)

    monkeypatch.setattr(setup, "sh", fake_sh)
    assert setup.tls_trusted(Path("/x.crt"))
    assert calls == [("security", "verify-cert", "-c", "/x.crt", "-p", "ssl", "-s", "localhost")]


def test_only_superseded_matchforge_certificates_are_stale(monkeypatch: pytest.MonkeyPatch) -> None:
    current, old, foreign = pem(b"current"), pem(b"old"), pem(b"foreign")
    subjects = {
        old: "Subject: CN=localhost, O=MatchForge Owner Authorization\n",
        foreign: "Subject: CN=localhost, O=Someone Else\n",
        current: "Subject: CN=localhost, O=MatchForge Owner Authorization\n",
    }

    def fake_sh(*argv: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if argv[:2] == ("security", "find-certificate"):
            assert setup.SYSTEM_KEYCHAIN in argv and "localhost" in argv
            return completed(0, current + foreign + old)
        return completed(0, subjects[kwargs["input"]])

    monkeypatch.setattr(setup, "sh", fake_sh)
    assert setup.stale_tls_certificates(current) == [(old, setup.tls_fingerprint(old, "sha1"))]


class FakeHost:
    """Service state, public certificate and System keychain trust for install_tls."""

    def __init__(self, public: Path, current: setup.TlsIdentity | None) -> None:
        self.public = public
        self.current = current
        self.generated = identity(b"new")
        self.trusted: set[str] = set()
        self.stale: list[tuple[str, str]] = []
        self.rejected = ""
        self.trust_fails = False
        self.running = False
        self.sudo_calls: list[tuple[str, ...]] = []
        self.service_calls: list[tuple[str, ...]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(setup, "PUBLIC_CERT", self.public)
        monkeypatch.setattr(setup, "service_tls", lambda: self.current)
        monkeypatch.setattr(setup, "tls_rejected_by_macos", lambda _pem: self.rejected)
        monkeypatch.setattr(
            setup, "tls_trusted", lambda path: path.is_file() and path.read_text() in self.trusted
        )
        monkeypatch.setattr(setup, "stale_tls_certificates", lambda _pem: list(self.stale))
        monkeypatch.setattr(setup, "remove_tls_certificate", self.remove)
        monkeypatch.setattr(setup, "sudo", self.sudo)
        monkeypatch.setattr(setup, "launchd_running", lambda _domain, _label: self.running)
        monkeypatch.setattr(setup, "as_service", self.as_service)
        monkeypatch.setattr(setup.Setup, "trust_for_web", lambda _self: None)

    def as_service(self, *argv: str, input_text: str | None = None) -> str:
        self.service_calls.append(argv)
        if argv[0] == "/bin/sh":
            self.current = self.generated
        return ""

    def sudo(self, *argv: str, input_text: str | None = None) -> str:
        self.sudo_calls.append(argv)
        if argv[0] == "/bin/sh":
            self.public.write_text(input_text or "")
        if argv[:2] == ("security", "add-trusted-cert"):
            if self.trust_fails:
                raise OwnerError("`sudo security` failed: An invalid key was encountered.")
            self.trusted.add(self.public.read_text())
        return ""

    def remove(self, certificate: str, sha1: str) -> None:
        self.stale = [row for row in self.stale if row[1] != sha1]

    def keychain_calls(self) -> list[tuple[str, ...]]:
        return [call for call in self.sudo_calls if call[0] == "security"]


@pytest.fixture
def runner(tmp_path: Path) -> setup.Setup:
    return setup.Setup(Paths(local=tmp_path / "local"))


def test_fresh_install_generates_publishes_and_trusts_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runner: setup.Setup, capsys: Any
) -> None:
    host = FakeHost(tmp_path / "localhost.crt", None)
    host.install(monkeypatch)
    assert not runner.tls_ready()
    runner.install_tls()
    assert host.public.read_text() == host.generated.pem
    assert host.keychain_calls() == [setup.tls_trust_command()]
    assert runner.tls_ready()
    out = capsys.readouterr().out
    assert setup.tls_fingerprint(host.generated.pem) in out and SECRET not in out

    host.sudo_calls.clear()
    host.service_calls.clear()
    runner.install_tls()  # rerun: idempotent, nothing regenerated or re-trusted
    assert host.sudo_calls == [] and host.service_calls == []


def test_valid_identity_is_reused_after_interrupted_trust(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runner: setup.Setup
) -> None:
    host = FakeHost(tmp_path / "localhost.crt", identity(b"existing"))
    host.public.write_text(identity(b"existing").pem)  # published, trust never completed
    host.install(monkeypatch)
    runner.install_tls()
    assert host.service_calls == []  # no regeneration
    assert host.sudo_calls == [setup.tls_trust_command()]
    assert runner.tls_ready()


def test_explicit_parameter_identity_is_replaced_before_keychain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runner: setup.Setup
) -> None:
    host = FakeHost(tmp_path / "localhost.crt", identity(b"incident", text=EXPLICIT_TEXT))
    host.install(monkeypatch)
    runner.install_tls()
    assert host.service_calls == [("/bin/sh", "-c", setup.tls_generate_script())]
    assert host.public.read_text() == host.generated.pem
    assert runner.tls_ready()


def test_generation_failure_never_touches_keychain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runner: setup.Setup
) -> None:
    host = FakeHost(tmp_path / "localhost.crt", None)
    host.generated = identity(b"bad", text=EXPLICIT_TEXT)
    host.install(monkeypatch)
    with pytest.raises(OwnerError, match="generation failed.*named-curve.*Nothing was added"):
        runner.install_tls()
    assert host.sudo_calls == [] and not host.public.exists()


def test_macos_rejection_never_touches_keychain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runner: setup.Setup
) -> None:
    host = FakeHost(tmp_path / "localhost.crt", identity())
    host.rejected = "Cert Verify Result: CSSMERR_TP_INVALID_CERTIFICATE"
    host.install(monkeypatch)
    with pytest.raises(OwnerError) as error:
        runner.install_tls()
    assert "CSSMERR_TP_INVALID_CERTIFICATE" in str(error.value)
    assert setup.tls_fingerprint(identity().pem) in str(error.value)
    assert host.sudo_calls == []


def test_keychain_refusal_is_actionable_and_preserves_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runner: setup.Setup
) -> None:
    host = FakeHost(tmp_path / "localhost.crt", identity())
    host.trust_fails = True
    host.install(monkeypatch)
    with pytest.raises(OwnerError) as error:
        runner.install_tls()
    message = str(error.value)
    assert "System keychain refused" in message and setup.tls_fingerprint(identity().pem) in message
    assert "security verify-cert -c" in message and "dump-trust-settings -d" in message
    assert SECRET not in message
    host.trust_fails = False
    runner.install_tls()  # retry keeps the same identity
    assert host.service_calls == [] and runner.tls_ready()


def test_superseded_certificates_are_removed_after_new_trust(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runner: setup.Setup
) -> None:
    host = FakeHost(tmp_path / "localhost.crt", identity(fresh=False))
    host.stale = [(pem(b"old"), "OLDSHA1")]
    host.install(monkeypatch)
    assert not runner.tls_ready()
    runner.install_tls()
    assert host.stale == [] and runner.tls_ready()
    assert host.current is host.generated


def test_untrusted_after_trust_command_fails_the_step(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runner: setup.Setup
) -> None:
    host = FakeHost(tmp_path / "localhost.crt", identity())
    host.install(monkeypatch)
    monkeypatch.setattr(setup, "tls_trusted", lambda _path: False)
    with pytest.raises(OwnerError, match="does not trust it"):
        runner.install_tls()


def test_ready_requires_matching_public_certificate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runner: setup.Setup
) -> None:
    host = FakeHost(tmp_path / "localhost.crt", identity())
    host.install(monkeypatch)
    host.public.write_text(pem(b"other"))
    host.trusted.add(pem(b"other"))
    assert not runner.tls_ready()


def test_running_service_restarts_only_after_renewal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runner: setup.Setup
) -> None:
    restart = ("launchctl", "kickstart", "-k", f"system/{LABEL}")
    host = FakeHost(tmp_path / "localhost.crt", identity(fresh=False))
    host.running = True
    host.install(monkeypatch)
    runner.install_tls()
    assert host.sudo_calls[-1] == restart

    host.sudo_calls.clear()
    host.public.unlink()  # reuse path: valid identity, republish and trust only
    host.trusted.clear()
    runner.install_tls()
    assert restart not in host.sudo_calls


def test_doctor_reports_tls_trust_with_fingerprint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    public = tmp_path / "localhost.crt"
    public.write_text(pem(b"good"))
    monkeypatch.setattr(setup, "PUBLIC_CERT", public)
    monkeypatch.setattr(setup, "tls_trusted", lambda _path: True)
    monkeypatch.setattr(setup, "agent_uids", lambda: [501])
    monkeypatch.setattr(setup, "launchd_running", lambda _domain, _label: True)
    monkeypatch.setattr(setup, "key_custody", lambda *_: [])
    monkeypatch.setattr(setup, "gh", lambda *_a, **_k: (_ for _ in ()).throw(OwnerError("x")))
    monkeypatch.setattr(setup, "service_uid", lambda: 450)
    monkeypatch.setattr(setup, "https_status", lambda: 401)
    monkeypatch.setattr(setup, "delivery_pin", lambda _paths: None)
    found = {row.name: row for row in setup.doctor(Paths(local=tmp_path))}
    assert found["tls"].level == setup.OK
    assert setup.tls_fingerprint(pem(b"good")) in found["tls"].detail

    public.write_text("not a certificate")
    monkeypatch.setattr(setup, "tls_trusted", lambda _path: False)
    found = {row.name: row for row in setup.doctor(Paths(local=tmp_path))}
    assert found["tls"].level == setup.FAIL and "unreadable" in found["tls"].detail
