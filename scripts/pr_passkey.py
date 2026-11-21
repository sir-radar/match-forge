"""Versioned owner approval proofs for the trusted delivery controller."""

from __future__ import annotations

import hashlib
import hmac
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
ENROLLMENT_LIFETIME = 900
HEX64 = re.compile(r"[0-9a-f]{64}")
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

    def assertion_options(self, challenge: Challenge | bytes, allowed: list[bytes]) -> str:
        value = challenge if isinstance(challenge, bytes) else challenge.value
        return options_to_json(
            generate_authentication_options(
                rp_id=self.rp_id,
                challenge=value,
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
        challenge: Challenge | bytes,
        credential: Credential,
        prior_count: int,
    ) -> tuple[int, bool]:
        expected = challenge if isinstance(challenge, bytes) else challenge.value
        try:
            check_client_data(response)
            parsed = parse_authentication_credential_json(response)
            if parsed.raw_id != credential.id:
                raise ApprovalError("Unexpected credential")
            if parsed.response.user_handle not in {None, self.owner_handle}:
                raise ApprovalError("Unexpected passkey account")
            result = verify_authentication_response(
                credential=parsed,
                expected_challenge=expected,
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


def check_code(credential_id: bytes) -> str:
    """Short code shown in both the browser and the terminal for comparison."""
    value = hashlib.sha256(credential_id).hexdigest()[:8].upper()
    return f"{value[:4]}-{value[4:]}"


def session_expiry(row: sqlite3.Row) -> int:
    """Fifteen minutes to register and sign, then fifteen more for the Touch ID check."""
    return int(row["enrolled"] or row["opened"]) + ENROLLMENT_LIFETIME


def verification_value(session: str, nonce: str, issued: int) -> bytes:
    """Challenge for the post-enrollment check; never valid as a PR decision."""
    return bytes.fromhex(
        digest(
            {
                "version": VERSION,
                "purpose": "enrollment-verification",
                "session": session,
                "nonce": nonce,
                "issued": issued,
                "expires": issued + CHALLENGE_LIFETIME,
            }
        )
    )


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
CREATE TABLE IF NOT EXISTS enrollments (
    session TEXT PRIMARY KEY,
    pairing TEXT NOT NULL,
    opened INTEGER NOT NULL,
    challenge TEXT,
    challenge_issued INTEGER,
    candidate TEXT,
    credential BLOB,
    enrolled INTEGER,
    verify_challenge TEXT,
    verify_issued INTEGER,
    verified INTEGER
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

    # -- local enrollment sessions (Issue #430) ---------------------------
    #
    # `make owner-auth-enroll` opens a session bound to the SHA-256 of a
    # one-time pairing secret that only the owner's terminal and the browser
    # page it opens know. The browser registers a passkey; the terminal shows
    # the candidate and signs it with the owner-present SSH key; the browser
    # then proves the stored credential with a fresh Touch ID assertion. The
    # whole ceremony is local: no GitHub, no Admin session, no API.

    def open_enrollment(
        self, pairing: str, now: int, another: bool = False, manage: bool = False
    ) -> dict[str, Any]:
        """Open a session. With a passkey enrolled it only verifies one, unless
        `another` asks to add an authenticator; `manage` lists and revokes."""
        if not HEX64.fullmatch(pairing):
            raise ApprovalError("Invalid enrollment pairing")
        session = secrets.token_hex(32)
        enrolled = len(self.active())
        verify_only = manage or (bool(enrolled) and not another)
        with self.connect(write=True) as db:
            # Unfinished sessions go; sessions that stored or verified a passkey stay as audit.
            db.execute(
                "DELETE FROM enrollments WHERE opened <= ? AND verified IS NULL "
                "AND (enrolled IS NULL OR candidate IS NULL)",
                (now - ENROLLMENT_LIFETIME,),
            )
            recent = db.execute(
                "SELECT COUNT(*) FROM enrollments WHERE opened > ?", (now - ENROLLMENT_LIFETIME,)
            ).fetchone()[0]
            if recent >= 6:
                raise ApprovalError("Too many enrollment sessions. Try again in fifteen minutes.")
            db.execute(
                "INSERT INTO enrollments (session, pairing, opened, enrolled) VALUES (?, ?, ?, ?)",
                (session, pairing, now, now if verify_only else None),
            )
        return {
            "session": session,
            "expires": now + ENROLLMENT_LIFETIME,
            "enrolled": enrolled,
            "mode": "manage" if manage else "verify" if verify_only else "enroll",
        }

    def passkeys(self, session: str, secret: str, now: int) -> list[dict[str, Any]]:
        """Active passkeys for the local terminal; no GitHub or Admin session."""
        with self.connect() as db:
            self.paired(db, session, secret, now)
            rows = db.execute(
                "SELECT id, enrolled, backup_eligible, backed_up FROM credentials "
                "WHERE revoked IS NULL ORDER BY enrolled, id"
            ).fetchall()
        return [
            {
                "id": bytes_to_base64url(row["id"]),
                "check": check_code(row["id"]),
                "enrolled": row["enrolled"],
                "synced": bool(row["backup_eligible"]),
                "backed_up": bool(row["backed_up"]),
            }
            for row in rows
        ]

    @staticmethod
    def paired(db: sqlite3.Connection, session: str, secret: str, now: int) -> sqlite3.Row:
        if not (HEX64.fullmatch(session) and HEX64.fullmatch(secret)):
            raise ApprovalError("Invalid enrollment session")
        row = db.execute("SELECT * FROM enrollments WHERE session = ?", (session,)).fetchone()
        proof = hashlib.sha256(bytes.fromhex(secret)).hexdigest()
        if row is None or not hmac.compare_digest(proof, row["pairing"]):
            raise ApprovalError("Enrollment session is unknown or not paired with this terminal")
        if row["verified"] is None and now >= session_expiry(row):
            raise ApprovalError("Enrollment session expired. Run `make owner-auth-enroll` again.")
        return cast(sqlite3.Row, row)

    def enrollment_options(self, session: str, secret: str, now: int) -> dict[str, Any]:
        challenge = secrets.token_hex(32)
        with self.connect(write=True) as db:
            row = self.paired(db, session, secret, now)
            if row["candidate"] is not None or row["enrolled"] is not None:
                raise ApprovalError("This session already has a passkey. Continue in the terminal.")
            db.execute(
                "UPDATE enrollments SET challenge = ?, challenge_issued = ? WHERE session = ?",
                (challenge, now, session),
            )
        options = self.rp.registration_options(bytes.fromhex(challenge), self.active())
        return {"publicKey": json.loads(options)}

    def enrollment_register(
        self, session: str, secret: str, response: dict[str, Any], now: int
    ) -> dict[str, Any]:
        with self.connect(write=True) as db:
            row = self.paired(db, session, secret, now)
            if row["candidate"] is not None or row["enrolled"] is not None:
                raise ApprovalError("This session already has a passkey. Continue in the terminal.")
            if row["challenge"] is None or not (
                row["challenge_issued"] <= now < row["challenge_issued"] + CHALLENGE_LIFETIME
            ):
                raise ApprovalError("Passkey prompt expired. Start it again on this page.")
            credential = self.rp.verify_registration(response, bytes.fromhex(row["challenge"]))
            if db.execute("SELECT 1 FROM credentials WHERE id = ?", (credential.id,)).fetchone():
                raise ApprovalError("Passkey ID was already registered")
            db.execute(
                "UPDATE enrollments SET candidate = ?, credential = ?, challenge = NULL "
                "WHERE session = ?",
                (self.rp.credential_message(credential), credential.id, session),
            )
        return {"check": check_code(credential.id)}

    def enrollment_state(self, session: str, secret: str, now: int) -> dict[str, Any]:
        with self.connect() as db:
            row = self.paired(db, session, secret, now)
        state = (
            "verified"
            if row["verified"] is not None
            else "enrolled"
            if row["enrolled"] is not None
            else "candidate"
            if row["candidate"] is not None
            else "waiting"
        )
        result: dict[str, Any] = {"state": state, "expires": session_expiry(row)}
        if row["credential"] is not None:
            result["check"] = check_code(row["credential"])
        if state == "candidate":
            result["message"] = row["candidate"]
        return result

    def enrollment_finish(self, session: str, secret: str, certificate: str, now: int) -> None:
        with self.connect(write=True) as db:
            row = self.paired(db, session, secret, now)
            if row["candidate"] is None:
                raise ApprovalError("Create the passkey in the browser first")
            if row["enrolled"] is not None:
                stored = db.execute(
                    "SELECT certificate FROM credentials WHERE id = ?", (row["credential"],)
                ).fetchone()
                if stored is not None and stored[0] == certificate:
                    return  # The earlier reply was lost; the enrollment is already durable.
                raise ApprovalError("This session is already enrolled")
            info = json.loads(row["candidate"].splitlines()[3])
            credential = Credential(
                base64url_to_bytes(info["id"]),
                base64url_to_bytes(info["public_key"]),
                info["backup_eligible"],
                info["backed_up"],
                info["sign_count"],
            )
            if credential.id != row["credential"]:
                raise ApprovalError("Enrollment candidate is inconsistent")
            self.insert_credential(db, credential, certificate, now)
            db.execute("UPDATE enrollments SET enrolled = ? WHERE session = ?", (now, session))

    def verification_options(self, session: str, secret: str, now: int) -> dict[str, Any]:
        nonce = secrets.token_hex(32)
        with self.connect(write=True) as db:
            row = self.paired(db, session, secret, now)
            if row["enrolled"] is None:
                raise ApprovalError("Sign the enrollment in the terminal first")
            allowed = (
                [row["credential"]]
                if row["credential"] is not None
                else [
                    item[0]
                    for item in db.execute(
                        "SELECT id FROM credentials WHERE revoked IS NULL ORDER BY enrolled, id"
                    )
                ]
            )
            db.execute(
                "UPDATE enrollments SET verify_challenge = ?, verify_issued = ? WHERE session = ?",
                (nonce, now, session),
            )
            value = verification_value(session, nonce, now)
            return {"publicKey": json.loads(self.rp.assertion_options(value, allowed))}

    def verification_finish(
        self, session: str, secret: str, response: dict[str, Any], now: int
    ) -> None:
        with self.connect(write=True) as db:
            row = self.paired(db, session, secret, now)
            if row["enrolled"] is None or row["verify_challenge"] is None:
                raise ApprovalError("Start the Touch ID check on this page first")
            if not row["verify_issued"] <= now < row["verify_issued"] + CHALLENGE_LIFETIME:
                raise ApprovalError("Touch ID check expired. Start it again.")
            # Read back from the credential table and recheck its SSH certificate:
            # this proves the durable enrollment, not the in-memory candidate.
            credential_id = row["credential"]
            if credential_id is None:  # verify-only: any active enrolled passkey
                try:
                    credential_id = parse_authentication_credential_json(response).raw_id
                except (WebAuthnException, ValueError, KeyError, TypeError) as error:
                    raise ApprovalError("Malformed passkey assertion") from error
            credential = self.registered(db, credential_id)
            prior = db.execute(
                "SELECT counter FROM credentials WHERE id = ?", (credential.id,)
            ).fetchone()[0]
            value = verification_value(session, row["verify_challenge"], row["verify_issued"])
            counter, backed_up = self.rp.verify_assertion(response, value, credential, prior)
            db.execute(
                "UPDATE credentials SET counter = ?, backed_up = ? WHERE id = ?",
                (counter, backed_up, credential.id),
            )
            db.execute(
                "UPDATE enrollments SET verified = ?, verify_challenge = NULL, credential = ? "
                "WHERE session = ?",
                (now, credential.id, session),
            )
        LOG.info("Owner passkey enrollment verified with a user-verified assertion")

    def authorize_credential(self, credential: Credential, certificate: str, now: int) -> None:
        with self.connect(write=True) as db:
            self.insert_credential(db, credential, certificate, now)

    def insert_credential(
        self, db: sqlite3.Connection, credential: Credential, certificate: str, now: int
    ) -> None:
        if not self.verify_owner(self.rp.credential_message(credential), certificate):
            raise ApprovalError("Independent owner authorization required for enrollment")
        try:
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
