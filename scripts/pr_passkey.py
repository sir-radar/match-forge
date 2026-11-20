"""Versioned owner approval proofs for the trusted delivery controller."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal, cast

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import (
    base64url_to_bytes,
    bytes_to_base64url,
    parse_authentication_credential_json,
)
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    CredentialDeviceType,
    PublicKeyCredentialDescriptor,
    UserVerificationRequirement,
)

from scripts.pr_assessment import REPOSITORY, unique_object

VERSION = "matchforge-delivery/v2"
POLICY = "matchforge-pr-policy/v2"
CHALLENGE_LIFETIME = 120
MAX_RESPONSE = 64 * 1024
LOG = logging.getLogger("matchforge-delivery")
Kind = Literal["approve", "reject"]


class ApprovalError(ValueError):
    """An approval ceremony or proof could not be accepted."""


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


@dataclass(frozen=True)
class ReviewScope:
    number: int
    head: str
    base: str
    assessment_digest: str
    scope_digest: str

    def __post_init__(self) -> None:
        for value, length in (
            (self.head, 40),
            (self.base, 40),
            (self.assessment_digest, 64),
            (self.scope_digest, 64),
        ):
            if not re.fullmatch(rf"[0-9a-f]{{{length}}}", value):
                raise ApprovalError("Invalid review scope")
        if type(self.number) is not int or self.number < 1:
            raise ApprovalError("Invalid PR number")

    @property
    def fingerprint(self) -> str:
        return digest(self.payload())

    def payload(self) -> dict[str, Any]:
        return {
            "repository": REPOSITORY,
            "policy": POLICY,
            "risk": "HIGH",
            **asdict(self),
        }


@dataclass(frozen=True)
class Challenge:
    scope: ReviewScope
    kind: Kind
    issued: int
    nonce: str

    @property
    def expires(self) -> int:
        return self.issued + CHALLENGE_LIFETIME

    @property
    def value(self) -> bytes:
        return bytes.fromhex(
            digest(
                {
                    "version": VERSION,
                    "review": self.scope.payload(),
                    "decision": self.kind,
                    "issued": self.issued,
                    "expires": self.expires,
                    "nonce": self.nonce,
                }
            )
        )

    def valid_at(self, timestamp: int) -> bool:
        return self.issued <= timestamp < self.expires


@dataclass(frozen=True)
class Credential:
    id: bytes
    public_key: bytes
    backup_eligible: bool
    backed_up: bool
    sign_count: int


@dataclass(frozen=True)
class RelyingParty:
    origin: str
    owner_handle: bytes

    def __post_init__(self) -> None:
        if self.origin != "https://localhost:8443":
            raise ApprovalError("Expected the dedicated HTTPS localhost approval origin")
        if len(self.owner_handle) != 32:
            raise ApprovalError("Invalid owner handle")

    @property
    def rp_id(self) -> str:
        return "localhost"

    def credential_message(self, credential: Credential, action: str = "enroll") -> str:
        body = {
            "id": bytes_to_base64url(credential.id),
            "public_key": bytes_to_base64url(credential.public_key),
            "owner_handle": bytes_to_base64url(self.owner_handle),
            "backup_eligible": credential.backup_eligible,
            "backed_up": credential.backed_up,
            "sign_count": credential.sign_count,
            "origin": self.origin,
            "rp_id": self.rp_id,
        }
        return f"{VERSION}\n{REPOSITORY}\n{action}\n{canonical(body)}\n"

    def registration_options(self, challenge: bytes, excluded: list[bytes]) -> str:
        return options_to_json(
            generate_registration_options(
                rp_id=self.rp_id,
                rp_name="MatchForge Owner Approvals",
                user_name="MatchForge owner",
                user_id=self.owner_handle,
                challenge=challenge,
                timeout=CHALLENGE_LIFETIME * 1000,
                authenticator_selection=AuthenticatorSelectionCriteria(
                    user_verification=UserVerificationRequirement.REQUIRED,
                ),
                exclude_credentials=[PublicKeyCredentialDescriptor(id=item) for item in excluded],
            )
        )

    def assertion_options(self, challenge: Challenge, allowed: list[bytes]) -> str:
        return options_to_json(
            generate_authentication_options(
                rp_id=self.rp_id,
                challenge=challenge.value,
                timeout=CHALLENGE_LIFETIME * 1000,
                allow_credentials=[PublicKeyCredentialDescriptor(id=item) for item in allowed],
                user_verification=UserVerificationRequirement.REQUIRED,
            )
        )

    def verify_registration(self, response: dict[str, Any], challenge: bytes) -> Credential:
        try:
            check_client_data(response)
            result = verify_registration_response(
                credential=response,
                expected_challenge=challenge,
                expected_rp_id=self.rp_id,
                expected_origin=self.origin,
                require_user_presence=True,
                require_user_verification=True,
            )
        except (WebAuthnException, ValueError, TypeError, KeyError, RecursionError) as error:
            raise ApprovalError("Passkey registration failed verification") from error
        return Credential(
            result.credential_id,
            result.credential_public_key,
            result.credential_device_type == CredentialDeviceType.MULTI_DEVICE,
            result.credential_backed_up,
            result.sign_count,
        )

    def verify_assertion(
        self,
        response: dict[str, Any],
        challenge: Challenge,
        credential: Credential,
        prior_count: int,
    ) -> tuple[int, bool]:
        try:
            check_client_data(response)
            parsed = parse_authentication_credential_json(response)
            if parsed.raw_id != credential.id:
                raise ApprovalError("Unexpected credential")
            if parsed.response.user_handle not in {None, self.owner_handle}:
                raise ApprovalError("Unexpected passkey account")
            result = verify_authentication_response(
                credential=parsed,
                expected_challenge=challenge.value,
                expected_rp_id=self.rp_id,
                expected_origin=self.origin,
                credential_public_key=credential.public_key,
                # Backed-up authenticators can sign on different devices. Replay
                # protection comes from the one-time transaction in both cases.
                credential_current_sign_count=0 if credential.backup_eligible else prior_count,
                require_user_verification=True,
            )
        except (WebAuthnException, ValueError, TypeError, KeyError, RecursionError) as error:
            raise ApprovalError("Passkey assertion failed verification") from error
        if (result.credential_device_type == CredentialDeviceType.MULTI_DEVICE) != (
            credential.backup_eligible
        ):
            raise ApprovalError("Passkey backup eligibility changed")
        return max(result.new_sign_count, prior_count), result.credential_backed_up


def check_client_data(response: dict[str, Any]) -> None:
    if len(canonical(response)) > MAX_RESPONSE:
        raise ApprovalError("Passkey response is too large")
    raw = response["response"]["clientDataJSON"]
    client = json.loads(base64url_to_bytes(raw), object_pairs_hook=unique_object)
    if not isinstance(client, dict):
        raise ApprovalError("Invalid passkey client data")
    if client.get("crossOrigin", False) is not False or "topOrigin" in client:
        raise ApprovalError("Cross-origin passkey ceremonies are forbidden")


SCHEMA = """
CREATE TABLE IF NOT EXISTS registrations (
    nonce TEXT PRIMARY KEY,
    issued INTEGER NOT NULL,
    candidate TEXT
) STRICT;
CREATE TABLE IF NOT EXISTS credentials (
    id BLOB PRIMARY KEY,
    public_key BLOB NOT NULL,
    backup_eligible INTEGER NOT NULL,
    initially_backed_up INTEGER NOT NULL,
    initial_count INTEGER NOT NULL,
    counter INTEGER NOT NULL,
    backed_up INTEGER NOT NULL,
    certificate TEXT NOT NULL,
    enrolled INTEGER NOT NULL,
    revoked INTEGER,
    revocation TEXT
) STRICT;
CREATE TABLE IF NOT EXISTS challenges (
    nonce TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    number INTEGER NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('approve','reject')),
    issued INTEGER NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS challenges_issued ON challenges (issued);
CREATE INDEX IF NOT EXISTS challenges_number ON challenges (number);
CREATE TABLE IF NOT EXISTS proofs (
    scope TEXT PRIMARY KEY,
    nonce TEXT NOT NULL UNIQUE REFERENCES challenges(nonce),
    credential BLOB NOT NULL REFERENCES credentials(id),
    response TEXT NOT NULL,
    prior_count INTEGER NOT NULL,
    received INTEGER NOT NULL
) STRICT;
"""


class Approvals:
    """Serialize credential and proof changes across requests and restarts."""

    def __init__(
        self, path: Path, rp: RelyingParty, verify_owner: Callable[[str, str], bool]
    ) -> None:
        self.path, self.rp, self.verify_owner = path, rp, verify_owner
        directory = path.parent.lstat()
        if (
            not stat.S_ISDIR(directory.st_mode)
            or directory.st_uid != os.getuid()
            or directory.st_mode & 0o077
        ):
            raise ApprovalError("Approval state requires an owner-only directory")
        fd = os.open(path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDONLY, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ApprovalError("Approval database must be a regular owner-only file")
        finally:
            os.close(fd)
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    def start_registration(self, now: int) -> dict[str, Any]:
        nonce = secrets.token_hex(32)
        with self.connect(write=True) as db:
            db.execute("DELETE FROM registrations WHERE issued <= ?", (now - 600,))
            if db.execute("SELECT COUNT(*) FROM registrations").fetchone()[0] >= 6:
                raise ApprovalError("Too many enrollment attempts. Try again in ten minutes.")
            db.execute("INSERT INTO registrations VALUES (?, ?, NULL)", (nonce, now))
        return {
            "nonce": nonce,
            "publicKey": json.loads(
                self.rp.registration_options(bytes.fromhex(nonce), self.active())
            ),
        }

    def validate_registration(self, nonce: str, response: dict[str, Any], now: int) -> str:
        with self.connect(write=True) as db:
            row = db.execute("SELECT * FROM registrations WHERE nonce = ?", (nonce,)).fetchone()
            if (
                row is None
                or row["candidate"] is not None
                or not (row["issued"] <= now < row["issued"] + CHALLENGE_LIFETIME)
            ):
                raise ApprovalError("Enrollment challenge is missing, expired or used")
            credential = self.rp.verify_registration(response, bytes.fromhex(nonce))
            message = self.rp.credential_message(credential)
            db.execute("UPDATE registrations SET candidate = ? WHERE nonce = ?", (message, nonce))
            return message

    def finish_registration(self, nonce: str, signature: str, now: int) -> None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM registrations WHERE nonce = ?", (nonce,)).fetchone()
        if (
            row is None
            or row["candidate"] is None
            or not row["issued"] <= now < row["issued"] + 600
        ):
            raise ApprovalError("Enrollment authorization expired")
        info = json.loads(row["candidate"].splitlines()[3])
        self.authorize_credential(
            Credential(
                base64url_to_bytes(info["id"]),
                base64url_to_bytes(info["public_key"]),
                info["backup_eligible"],
                info["backed_up"],
                info["sign_count"],
            ),
            signature,
            now,
        )

    def authorize_credential(self, credential: Credential, certificate: str, now: int) -> None:
        if not self.verify_owner(self.rp.credential_message(credential), certificate):
            raise ApprovalError("Independent owner authorization required for enrollment")
        try:
            with self.connect(write=True) as db:
                db.execute(
                    "INSERT INTO credentials VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
                    (
                        credential.id,
                        credential.public_key,
                        credential.backup_eligible,
                        credential.backed_up,
                        credential.sign_count,
                        credential.sign_count,
                        credential.backed_up,
                        certificate,
                        now,
                    ),
                )
        except sqlite3.IntegrityError as error:
            raise ApprovalError("Passkey ID was already registered") from error

    def revocation_message(self, credential_id: bytes) -> str:
        with self.connect() as db:
            return self.rp.credential_message(self.registered(db, credential_id), "revoke")

    def revoke(self, credential_id: bytes, signature: str, now: int) -> None:
        with self.connect(write=True) as db:
            credential = self.registered(db, credential_id)
            if not self.verify_owner(self.rp.credential_message(credential, "revoke"), signature):
                raise ApprovalError("Independent owner authorization required for revocation")
            db.execute(
                "UPDATE credentials SET revoked = ?, revocation = ? WHERE id = ?",
                (now, signature, credential_id),
            )

    def active(self) -> list[bytes]:
        with self.connect() as db:
            return [
                row[0]
                for row in db.execute(
                    "SELECT id FROM credentials WHERE revoked IS NULL ORDER BY enrolled, id"
                )
            ]

    def registered(self, db: sqlite3.Connection, credential_id: bytes) -> Credential:
        row = db.execute("SELECT * FROM credentials WHERE id = ?", (credential_id,)).fetchone()
        if row is None or row["revoked"] is not None:
            raise ApprovalError("Passkey is unknown or revoked")
        credential = Credential(
            row["id"],
            row["public_key"],
            bool(row["backup_eligible"]),
            bool(row["initially_backed_up"]),
            row["initial_count"],
        )
        if not self.verify_owner(self.rp.credential_message(credential), row["certificate"]):
            raise ApprovalError("Passkey enrollment certificate could not be verified")
        return credential

    def begin(self, scope: ReviewScope, kind: Kind, now: int) -> Challenge:
        issue = Challenge(scope, kind, now, secrets.token_hex(32))
        with self.connect(write=True) as db:
            if db.execute("SELECT 1 FROM proofs WHERE scope = ?", (scope.fingerprint,)).fetchone():
                raise ApprovalError("A decision already exists for this review")
            if not db.execute("SELECT 1 FROM credentials WHERE revoked IS NULL LIMIT 1").fetchone():
                raise ApprovalError("Enroll a passkey before deciding")
            db.execute(
                "DELETE FROM challenges WHERE issued <= ? "
                "AND nonce NOT IN (SELECT nonce FROM proofs)",
                (now - CHALLENGE_LIFETIME,),
            )
            recent = db.execute(
                "SELECT COUNT(*) FROM challenges WHERE issued > ?", (now - CHALLENGE_LIFETIME,)
            ).fetchone()[0]
            if recent >= 20:
                raise ApprovalError("Too many pending decisions. Try again in two minutes.")
            db.execute(
                "INSERT INTO challenges VALUES (?, ?, ?, ?, ?)",
                (issue.nonce, scope.fingerprint, scope.number, kind, now),
            )
        return issue

    def finish(self, nonce: str, scope: ReviewScope, response: dict[str, Any], now: int) -> Kind:
        with self.connect(write=True) as db:
            row = db.execute("SELECT * FROM challenges WHERE nonce = ?", (nonce,)).fetchone()
            challenge = self.bound_challenge(row, scope, now)
            if db.execute("SELECT 1 FROM proofs WHERE scope = ?", (scope.fingerprint,)).fetchone():
                raise ApprovalError("A decision already exists for this review")
            try:
                credential_id = parse_authentication_credential_json(response).raw_id
            except (WebAuthnException, ValueError, KeyError, TypeError) as error:
                raise ApprovalError("Malformed passkey assertion") from error
            enrolled = self.registered(db, credential_id)
            prior_count = db.execute(
                "SELECT counter FROM credentials WHERE id = ?", (credential_id,)
            ).fetchone()[0]
            counter, backed_up = self.rp.verify_assertion(
                response, challenge, enrolled, prior_count
            )
            db.execute(
                "INSERT INTO proofs VALUES (?, ?, ?, ?, ?, ?)",
                (scope.fingerprint, nonce, credential_id, canonical(response), prior_count, now),
            )
            db.execute(
                "UPDATE credentials SET counter = ?, backed_up = ? WHERE id = ?",
                (counter, backed_up, credential_id),
            )
        LOG.info(
            "Owner decision recorded for PR #%s after %s seconds",
            scope.number,
            now - challenge.issued,
        )
        return challenge.kind

    @staticmethod
    def bound_challenge(row: sqlite3.Row | None, scope: ReviewScope, now: int) -> Challenge:
        if row is None or row["scope"] != scope.fingerprint:
            raise ApprovalError("Decision challenge is missing or stale")
        challenge = Challenge(scope, cast(Kind, row["decision"]), row["issued"], row["nonce"])
        if not challenge.valid_at(now):
            raise ApprovalError("Decision challenge expired")
        return challenge

    def recent_decisions(self) -> list[int]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT number, MAX(received) AS latest FROM proofs JOIN challenges "
                "USING (nonce, scope) GROUP BY number ORDER BY latest DESC, number DESC LIMIT 30"
            )
            return [row["number"] for row in rows]

    def has_decision(self, number: int) -> bool:
        with self.connect() as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM proofs JOIN challenges USING (nonce, scope) WHERE number = ?",
                    (number,),
                ).fetchone()
            )

    def decision(self, scope: ReviewScope) -> Kind | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM proofs JOIN challenges USING (nonce, scope) WHERE scope = ?",
                (scope.fingerprint,),
            ).fetchone()
            if row is None:
                return None
            try:
                challenge = self.bound_challenge(row, scope, row["received"])
                credential = self.registered(db, row["credential"])
                self.rp.verify_assertion(
                    json.loads(row["response"]), challenge, credential, row["prior_count"]
                )
            except (ApprovalError, json.JSONDecodeError):
                return None
            return challenge.kind
