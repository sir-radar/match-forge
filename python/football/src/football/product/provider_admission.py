"""Governed provider admission: effective permission and the provider control ledger.

The database is the authority. ``football.provider_permission()`` computes what a fetch
or write may do now, and ``football.record_provider_decision()`` is the only runtime
writer of ``football.provider_admission_decisions``; its transition trigger refuses
stale decisions and raises that need evidence the database does not record yet (see
docs/architecture/provider-integrity-center.md). The checks here refuse early, before
any source is fetched, and give composite syncs a clean skip instead of an error.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import Connection
from psycopg.types.json import Jsonb

OPERATIONS = ("FETCH", "CANONICAL", "MODEL_INPUT")
CHANNELS = ("SCHEDULED", "MANUAL", "BACKFILL")
KINDS = ("TRUST", "INTENT")
TRUST_STATES = ("TRUSTED", "CONDITIONAL", "RESTRICTED", "SUSPENDED")
INTENT_STATES = ("ENABLED", "DISABLED")
SCOPE_KINDS = ("PROVIDER", "COUNTRY", "COMPETITION", "SEASON", "DATA_TYPE", "SOURCE_REVISION")
LEVELS = ("FULL", "CONFIRMED_ONLY", "STAGING_ONLY", "NONE")
MODEL_INPUT_LEVELS = ("FULL", "CONFIRMED_ONLY", "NONE")
CAUSES = ("INTEGRITY", "LICENSING", "OPERATIONAL")
LEVEL_RANK = {level: rank for rank, level in enumerate(reversed(LEVELS))}
# SQLSTATEs raised by the ledger trigger.
PROVIDER_NOT_PERMITTED = "PROVIDER_NOT_PERMITTED"
STALE_DECISION = "MFP09"
REFUSED_TRANSITION = "MFP03"
ORIGINS = ("OPERATION", "AUTOMATED")
_ACTOR = re.compile(r"^(agent|operation|policy):[a-z0-9][a-z0-9_.:-]{0,100}$")


class ProviderSuspendedError(ValueError):
    """The provider may not run this operation now: restricted, suspended or disabled."""

    def __init__(self, provider_code: str, reason: str) -> None:
        super().__init__(
            f"provider {provider_code} is not permitted for production admission: {reason}"
        )
        self.provider_code = provider_code
        self.reason = reason


class ProviderDecisionError(ValueError):
    """The ledger refused a decision; ``stale`` when another decision came first."""

    def __init__(self, message: str, *, stale: bool) -> None:
        super().__init__(message)
        self.stale = stale


@dataclass(frozen=True)
class ProviderPermission:
    """Effective permission for one operation; ``reasons`` explain every limit."""

    provider_code: str
    operation: str
    level: str
    reasons: tuple[dict[str, Any], ...]
    control_seq: int | None

    def allows(self, minimum: str) -> bool:
        return LEVEL_RANK[self.level] >= LEVEL_RANK[minimum]

    def summary(self) -> str:
        parts = [
            f"{str(r.get('state', '')).lower()} ({r.get('cause')}) at "
            f"{r.get('scope_kind')} {r.get('scope_value')}"
            if r.get("state")
            else str(r.get("rule"))
            for r in self.reasons
        ]
        return "; ".join(parts) or self.level

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider_code,
            "operation": self.operation,
            "level": self.level,
            "reasons": list(self.reasons),
            "control_seq": self.control_seq,
        }


def provider_permission(
    connection: Connection[Any],
    provider_code: str,
    operation: str,
    *,
    channel: str | None = None,
    scope: Mapping[str, Any] | None = None,
) -> ProviderPermission:
    """Read effective permission. The database turns every error into NONE (fails closed).

    ``scope`` keys name the record's dimensions (country, competition_id, season_id,
    data_types, source_revision); a key set to None means its value is unknown. A None
    channel means unknown, so every channel's intent applies.
    """
    if operation not in OPERATIONS:
        raise ValueError(f"unknown provider permission operation: {operation}")
    if channel is not None and channel not in CHANNELS:
        raise ValueError(f"unknown provider channel: {channel}")
    row = connection.execute(
        "SELECT level, reasons, control_seq FROM football.provider_permission(%s, %s, %s, %s)",
        (provider_code, operation, channel, Jsonb(dict(scope or {}))),
    ).fetchone()
    if row is None:
        return ProviderPermission(provider_code, operation, "NONE", ({"rule": "NO_RESULT"},), None)
    reasons = row[1] if isinstance(row[1], list) else json.loads(row[1])
    return ProviderPermission(
        provider_code,
        operation,
        str(row[0]),
        tuple(reasons),
        None if row[2] is None else int(row[2]),
    )


def require_provider_permission(
    connection: Connection[Any],
    provider_code: str,
    operation: str = "FETCH",
    *,
    channel: str | None = None,
    scope: Mapping[str, Any] | None = None,
) -> ProviderPermission | None:
    """Raise ProviderSuspendedError unless ``operation`` is permitted now.

    Runs before any fetch and again at each batch boundary (file, page, date window),
    so a run stops cleanly at a checkpoint when a decision lowers the provider. FETCH
    needs STAGING_ONLY; CANONICAL and MODEL_INPUT need FULL. A provider not registered
    yet passes: importers register it on first use, and its registration decision
    (RESTRICTED, staging only) then governs every write.
    """
    registered = connection.execute(
        "SELECT 1 FROM football.providers WHERE code = %s", (provider_code,)
    ).fetchone()
    if registered is None:
        return None
    permission = provider_permission(
        connection, provider_code, operation, channel=channel, scope=scope
    )
    if not permission.allows("STAGING_ONLY" if operation == "FETCH" else "FULL"):
        raise ProviderSuspendedError(provider_code, permission.summary())
    return permission


def provider_work_claimable(connection: Connection[Any], provider_code: str) -> bool:
    """Whether provider work may be claimed now. Refused work stays queued with its
    cursor and is claimed again once a decision permits fetching; an INTEGRITY
    suspension keeps it refused until reinstatement."""
    try:
        require_provider_permission(connection, provider_code)
    except ProviderSuspendedError:
        return False
    return True


def require_provider_admitted(connection: Connection[Any], provider_code: str) -> None:
    """Raise ProviderSuspendedError when the provider may not fetch now."""
    require_provider_permission(connection, provider_code)


def suspended_skip(error: ProviderSuspendedError) -> dict[str, object]:
    """Result a composite sync records for a step whose provider is not permitted."""
    return {
        "status": PROVIDER_NOT_PERMITTED,
        "provider": error.provider_code,
        "reason": error.reason,
    }


@dataclass(frozen=True)
class ProviderDecision:
    """One decision for ``football.record_provider_decision()``, recorded as OPERATION.

    Agents and release operations write through this. It never carries an owner
    confirmation, so it can never reinstate a provider held for integrity.
    """

    provider_code: str
    kind: str
    state: str
    cause: str
    actor: str
    reason: str
    evidence: Mapping[str, Any]
    expected_control_seq: int
    channel: str = "ALL"
    scope_kind: str = "PROVIDER"
    scope_value: str = "*"
    canonical_level: str | None = None
    model_input_level: str | None = None
    approved_revision: str | None = None
    # The completed assessment that admits a provider registered after rollout.
    assessment_id: str | None = None
    origin: str = "OPERATION"
    policy_version: str | None = None
    incident_id: str | None = None
    owner_confirmation_id: str | None = None

    def validate(self) -> None:
        """Refuse a malformed decision before it reaches the ledger, which checks again."""
        trust = self.kind == "TRUST"
        checks = (
            (self.kind in KINDS, f"kind must be one of {', '.join(KINDS)}"),
            (
                self.state in (TRUST_STATES if trust else INTENT_STATES),
                f"state {self.state} does not belong to a {self.kind} decision",
            ),
            (self.cause in CAUSES, f"cause must be one of {', '.join(CAUSES)}"),
            (self.origin in ORIGINS, f"origin must be one of {', '.join(ORIGINS)}"),
            (
                bool(_ACTOR.fullmatch(self.actor)),
                "actor must be agent:<name>, operation:<id>, or policy:<version>",
            ),
            (bool(self.reason.strip()), "a decision needs a reason"),
            (bool(self.evidence), "a decision needs evidence"),
            (self.expected_control_seq >= 0, "expected_control_seq is the provider's control_seq"),
            (self.scope_kind in SCOPE_KINDS, f"scope_kind must be one of {', '.join(SCOPE_KINDS)}"),
            (
                (self.scope_kind == "PROVIDER") == (self.scope_value == "*"),
                "scope_value is '*' exactly for PROVIDER scope",
            ),
        )
        shape = (
            (
                self.channel == "ALL"
                and self.canonical_level in LEVELS
                and self.model_input_level in MODEL_INPUT_LEVELS,
                "a TRUST decision applies to every channel and needs both levels",
            )
            if trust
            else (
                self.scope_kind == "PROVIDER"
                and self.channel in ("ALL", *CHANNELS)
                and self.canonical_level is None
                and self.model_input_level is None
                and self.approved_revision is None,
                "an INTENT decision is provider-wide, per channel, and has no levels",
            )
        )
        for passed, message in (*checks, shape):
            if not passed:
                raise ValueError(message)

    def payload(self) -> dict[str, Any]:
        self.validate()
        decision: dict[str, Any] = {
            "provider_code": self.provider_code,
            "kind": self.kind,
            "channel": self.channel,
            "scope_kind": self.scope_kind,
            "scope_value": self.scope_value,
            "state": self.state,
            "cause": self.cause,
            "origin": self.origin,
            "actor": self.actor,
            "reason": self.reason,
            "evidence": dict(self.evidence),
            "expected_control_seq": self.expected_control_seq,
        }
        for key in (
            "canonical_level",
            "model_input_level",
            "approved_revision",
            "assessment_id",
            "policy_version",
            "incident_id",
            "owner_confirmation_id",
        ):
            if (value := getattr(self, key)) is not None:
                decision[key] = value
        return decision


@dataclass(frozen=True)
class RecordedDecision:
    decision_id: str
    control_seq: int
    effective_after: dict[str, Any]


def current_decisions(connection: Connection[Any], provider_code: str) -> list[dict[str, Any]]:
    """The provider's current decision per (kind, channel, scope), oldest key first."""
    cursor = connection.execute(
        """
        SELECT kind, channel, scope_kind, scope_value, state, canonical_level,
               model_input_level, approved_revision, cause, origin, actor, reason,
               decision_id::text, control_seq, decided_at
        FROM football.provider_admission_current WHERE provider_code = %s
        ORDER BY kind DESC, channel, scope_kind, scope_value
        """,
        (provider_code,),
    )
    names = [column.name for column in cursor.description or ()]
    return [
        {
            name: value.isoformat() if hasattr(value, "isoformat") else value
            for name, value in zip(names, row, strict=True)
        }
        for row in cursor.fetchall()
    ]


def held_for_integrity(connection: Connection[Any], decision: ProviderDecision) -> bool:
    """Whether the decision's key is under an INTEGRITY hold (lifted only by reinstatement)."""
    row = connection.execute(
        """
        SELECT cause, state FROM football.provider_admission_current
        WHERE provider_code = %s AND kind = %s AND channel = %s
          AND scope_kind = %s AND scope_value = %s
        """,
        (
            decision.provider_code,
            decision.kind,
            decision.channel,
            decision.scope_kind,
            decision.scope_value,
        ),
    ).fetchone()
    if row is None or decision.kind != "TRUST":
        return False
    return row[0] == "INTEGRITY" or (row[0] is None and row[1] in ("RESTRICTED", "SUSPENDED"))


def record_provider_decision(
    connection: Connection[Any], decision: ProviderDecision
) -> RecordedDecision:
    """Record one decision through the SECURITY DEFINER routine.

    Raises ProviderDecisionError when the ledger refuses it: ``stale`` when another
    decision changed the provider after ``expected_control_seq`` was read.
    """
    payload = decision.payload()
    try:
        with connection.transaction():
            row = connection.execute(
                "SELECT decision_id::text, control_seq, effective_after "
                "FROM football.record_provider_decision(%s)",
                (Jsonb(payload),),
            ).fetchone()
    except psycopg.Error as error:
        state = error.sqlstate or ""
        if state in (STALE_DECISION, REFUSED_TRANSITION) or state.startswith(("22", "23")):
            message = error.diag.message_primary or str(error)
            raise ProviderDecisionError(message, stale=state == STALE_DECISION) from error
        raise
    if row is None:
        raise ProviderDecisionError("the ledger recorded no decision", stale=False)
    return RecordedDecision(str(row[0]), int(row[1]), dict(row[2]))
