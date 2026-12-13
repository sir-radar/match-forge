"""The outcome and explanation every identity decision carries.

Evidence ranks in the order ``Basis`` lists it, strongest first: a higher form always
outranks a lower one. A name is never a basis; names only propose candidates. Every
decision names its rule version, so it can be rechecked when its rule or evidence changes.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any
from uuid import UUID

RESOLVER_VERSION = "identity-resolver-v1"


class Outcome(StrEnum):
    # An operator decided it: an Admin binding, a manual mapping or an identity correction.
    CONFIRMED = "CONFIRMED"
    # Evidence in force resolves it automatically.
    RESOLVED = "RESOLVED"
    # Evidence points one way but a safety rule holds it for review.
    AMBIGUOUS = "AMBIGUOUS"
    # Evidence of equal standing names more than one entity.
    CONFLICTING = "CONFLICTING"
    NO_MATCH = "NO_MATCH"


class Basis(StrEnum):
    ADMIN_DECISION = "ADMIN_DECISION"
    PROVIDER_MAPPING = "PROVIDER_MAPPING"
    PROVIDER_ALIAS = "PROVIDER_ALIAS"
    PROVIDER_ORIGIN = "PROVIDER_ORIGIN"
    TEAM_MERGE = "TEAM_MERGE"
    RESOLVED_FIXTURES = "RESOLVED_FIXTURES"


@dataclass(frozen=True, slots=True)
class Decision:
    """What a record is, why, and whether a later run may undo it."""

    entity: str
    subject: str
    outcome: Outcome
    canonical_id: UUID | None = None
    basis: Basis | None = None
    reason: str = ""
    evidence: Mapping[str, Any] = field(default_factory=dict)
    rule: str = RESOLVER_VERSION

    @property
    def resolved(self) -> bool:
        return self.outcome in (Outcome.CONFIRMED, Outcome.RESOLVED)

    @property
    def automatic(self) -> bool:
        """Made by a rule, not an operator, so a rule may withdraw it."""
        return self.outcome is not Outcome.CONFIRMED

    def as_dict(self) -> dict[str, Any]:
        return {
            "entity": self.entity,
            "subject": self.subject,
            "outcome": self.outcome.value,
            "canonical_id": str(self.canonical_id) if self.canonical_id else None,
            "basis": self.basis.value if self.basis else None,
            "reason": self.reason,
            "evidence": dict(self.evidence),
            "rule": self.rule,
            "automatic": self.automatic,
        }
