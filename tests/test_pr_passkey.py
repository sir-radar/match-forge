import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from webauthn.helpers import bytes_to_base64url

from scripts.pr_passkey import (
    ApprovalError,
    Approvals,
    Credential,
    RelyingParty,
    ReviewScope,
)

ORIGIN = "https://localhost:8443"
NOW = 1_800_000_000
OWNER = bytes(range(32))
KEY = ec.derive_private_key(10, ec.SECP256R1())
POINT = KEY.public_key().public_numbers()
# COSE EC2 public key with ES256 over P-256, in deterministic CBOR.
COSE = (
    bytes.fromhex("a5010203262001215820")
    + POINT.x.to_bytes(32, "big")
    + bytes.fromhex("225820")
    + POINT.y.to_bytes(32, "big")
)
CREDENTIAL_ID = b"synthetic-matchforge-owner"
SCOPE = ReviewScope(
    number=383,
    head="a" * 40,
    base="b" * 40,
    assessment_digest="c" * 64,
    scope_digest="d" * 64,
)
RP = RelyingParty(ORIGIN, OWNER)


def fixture_assertion(
    challenge: bytes,
    *,
    origin: str = ORIGIN,
    rp_id: str = "localhost",
    flags: int = 5,
    count: int = 1,
    cross_origin: bool = False,
    key: ec.EllipticCurvePrivateKey = KEY,
) -> dict[str, object]:
    client = json.dumps(
        {
            "type": "webauthn.get",
            "origin": origin,
            "challenge": bytes_to_base64url(challenge),
            "crossOrigin": cross_origin,
        }
    ).encode()
    auth = hashlib.sha256(rp_id.encode()).digest() + bytes([flags]) + count.to_bytes(4, "big")
    encoded = bytes_to_base64url(CREDENTIAL_ID)
    signature = key.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
    return {
        "type": "public-key",
        "id": encoded,
        "rawId": encoded,
        "response": {
            "clientDataJSON": bytes_to_base64url(client),
            "authenticatorData": bytes_to_base64url(auth),
            "signature": bytes_to_base64url(signature),
            "userHandle": bytes_to_base64url(OWNER),
        },
    }


@pytest.fixture
def approvals(tmp_path: Path) -> Approvals:
    # Synthetic credentials are registered through the same root authorization
    # callback as production. Proofs are always verified with the real library.
    return Approvals(
        tmp_path / "approvals.sqlite3",
        RP,
        lambda message, signature: (
            signature == "test owner authorizes this credential"
            and message.startswith("matchforge-delivery/v2\n")
        ),
    )


def register(approvals: Approvals, *, backed_up: bool = False, count: int = 0) -> None:
    approvals.authorize_credential(
        Credential(CREDENTIAL_ID, COSE, backed_up, backed_up, count),
        "test owner authorizes this credential",
        NOW,
    )


def test_requires_accepted_registration_authorization(approvals: Approvals) -> None:
    with pytest.raises(ApprovalError):
        approvals.authorize_credential(
            Credential(CREDENTIAL_ID, COSE, False, False, 0), "agent session", NOW
        )
    with pytest.raises(ApprovalError):
        approvals.begin(SCOPE, "approve", NOW)


def test_original_assertion_is_reverified_after_restart(approvals: Approvals) -> None:
    register(approvals)
    challenge = approvals.begin(SCOPE, "approve", NOW)
    proof = fixture_assertion(challenge.value)
    approvals.finish(challenge.nonce, SCOPE, proof, NOW + 1)
    restarted = Approvals(approvals.path, RP, approvals.verify_owner)
    assert restarted.decision(SCOPE) == "approve"
    assert restarted.decision(replace(SCOPE, head="f" * 40)) is None
    assert restarted.decision(replace(SCOPE, base="f" * 40)) is None
    assert restarted.decision(replace(SCOPE, number=384)) is None
    assert restarted.decision(replace(SCOPE, assessment_digest="f" * 64)) is None
    assert restarted.decision(replace(SCOPE, scope_digest="e" * 64)) is None
    with pytest.raises(ApprovalError):
        restarted.finish(challenge.nonce, SCOPE, proof, NOW + 2)


@pytest.mark.parametrize(
    "options",
    [
        {"origin": "https://localhost:8444"},
        {"rp_id": "example.com"},
        {"flags": 1},
        {"flags": 4},
        {"flags": 21},
        {"flags": 13},
        {"key": ec.derive_private_key(11, ec.SECP256R1())},
        {"cross_origin": True},
    ],
)
def test_invalid_assertions_are_rejected(approvals: Approvals, options: dict) -> None:
    register(approvals)
    challenge = approvals.begin(SCOPE, "approve", NOW)
    with pytest.raises(ApprovalError):
        approvals.finish(challenge.nonce, SCOPE, fixture_assertion(challenge.value, **options), NOW)
    assert approvals.decision(SCOPE) is None


def test_stale_and_expired_challenges_are_rejected(approvals: Approvals) -> None:
    register(approvals)
    challenge = approvals.begin(SCOPE, "approve", NOW)
    proof = fixture_assertion(challenge.value)
    with pytest.raises(ApprovalError):
        approvals.finish(challenge.nonce, replace(SCOPE, base="e" * 40), proof, NOW)
    with pytest.raises(ApprovalError):
        approvals.finish(challenge.nonce, SCOPE, proof, challenge.expires)


def test_rejection_is_a_distinct_signed_decision(approvals: Approvals) -> None:
    register(approvals)
    decline = approvals.begin(SCOPE, "reject", NOW)
    approve = approvals.begin(SCOPE, "approve", NOW)
    with pytest.raises(ApprovalError):
        approvals.finish(approve.nonce, SCOPE, fixture_assertion(decline.value), NOW)
    approvals.finish(decline.nonce, SCOPE, fixture_assertion(decline.value), NOW)
    assert approvals.decision(SCOPE) == "reject"
    with pytest.raises(ApprovalError):
        approvals.finish(approve.nonce, SCOPE, fixture_assertion(approve.value, count=2), NOW)


def test_counterless_synced_credentials_can_approve_distinct_changes(approvals: Approvals) -> None:
    register(approvals, backed_up=True, count=12)
    challenge = approvals.begin(SCOPE, "approve", NOW)
    approvals.finish(
        challenge.nonce, SCOPE, fixture_assertion(challenge.value, flags=29, count=0), NOW
    )
    assert approvals.decision(SCOPE) == "approve"


def test_device_bound_counter_must_advance(approvals: Approvals) -> None:
    register(approvals, count=2)
    challenge = approvals.begin(SCOPE, "approve", NOW)
    with pytest.raises(ApprovalError):
        approvals.finish(challenge.nonce, SCOPE, fixture_assertion(challenge.value, count=2), NOW)


def registration_response(challenge: str, flags: int) -> dict:
    client = json.dumps(
        {
            "type": "webauthn.create",
            "origin": ORIGIN,
            "challenge": challenge,
        }
    ).encode()
    auth = (
        hashlib.sha256(b"localhost").digest()
        + bytes([flags])
        + bytes(20)
        + len(CREDENTIAL_ID).to_bytes(2, "big")
        + CREDENTIAL_ID
        + COSE
    )
    encoded = bytes_to_base64url(CREDENTIAL_ID)
    return {
        "type": "public-key",
        "id": encoded,
        "rawId": encoded,
        "response": {
            "clientDataJSON": bytes_to_base64url(client),
            "attestationObject": bytes_to_base64url(
                cbor2.dumps({"fmt": "none", "authData": auth, "attStmt": {}})
            ),
        },
    }


def test_enrollment_requires_uv_and_independent_certificate(tmp_path: Path) -> None:
    authorized = set()
    store = Approvals(
        tmp_path / "owner.sqlite3", RP, lambda message, sig: (message, sig) in authorized
    )
    challenge = store.start_registration(NOW)
    raw = challenge["publicKey"]["challenge"]
    nonce = challenge["nonce"]
    assert challenge["publicKey"]["authenticatorSelection"]["userVerification"] == "required"
    with pytest.raises(ApprovalError):
        store.validate_registration(nonce, registration_response(raw, 65), NOW)
    message = store.validate_registration(nonce, registration_response(raw, 69), NOW)
    with pytest.raises(ApprovalError):
        store.finish_registration(nonce, "agent session", NOW)
    assert store.active() == []
    authorized.add((message, "independent approval"))
    store.finish_registration(nonce, "independent approval", NOW)
    assert store.active() == [CREDENTIAL_ID]
    with pytest.raises(ApprovalError):
        store.finish_registration(nonce, "independent approval", NOW)


def test_revocation_invalidates_earlier_proof(approvals: Approvals) -> None:
    register(approvals)
    challenge = approvals.begin(SCOPE, "approve", NOW)
    approvals.finish(challenge.nonce, SCOPE, fixture_assertion(challenge.value), NOW)
    with pytest.raises(ApprovalError):
        approvals.revoke(CREDENTIAL_ID, "untrusted", NOW)
    assert approvals.decision(SCOPE) == "approve"
    approvals.revoke(CREDENTIAL_ID, "test owner authorizes this credential", NOW + 1)
    assert Approvals(approvals.path, RP, approvals.verify_owner).decision(SCOPE) is None
    with pytest.raises(ApprovalError):
        register(approvals)


def test_concurrent_decisions_commit_at_most_once(approvals: Approvals) -> None:
    register(approvals)
    first = approvals.begin(SCOPE, "approve", NOW)
    second = approvals.begin(SCOPE, "reject", NOW)
    proof = [fixture_assertion(challenge.value) for challenge in [first, second]]

    def accept(nonce: str, assertion: dict) -> str:
        try:
            return approvals.finish(nonce, SCOPE, assertion, NOW)
        except ApprovalError:
            return "blocked"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = [
            pool.submit(accept, item.nonce, arg)
            for item, arg in zip([first, second], proof, strict=True)
        ]
    final = approvals.decision(SCOPE)
    assert final is not None
    assert {item.result() for item in outcomes} == {"blocked", final}


def test_reverification_rejects_tampered_raw_proof_and_registration(approvals: Approvals) -> None:
    register(approvals)
    challenge = approvals.begin(SCOPE, "approve", NOW)
    raw = fixture_assertion(challenge.value)
    approvals.finish(challenge.nonce, SCOPE, raw, NOW)
    malformed = fixture_assertion(challenge.value, origin="https://localhost:8444")
    with approvals.connect(write=True) as db:
        db.execute("UPDATE proofs SET response = ?", (json.dumps(malformed),))
    assert approvals.decision(SCOPE) is None
    with approvals.connect(write=True) as db:
        db.execute("UPDATE proofs SET response = ?", (json.dumps(raw),))
        db.execute("UPDATE credentials SET certificate = 'agent supplied'")
    assert approvals.decision(SCOPE) is None
