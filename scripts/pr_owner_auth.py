"""The single owner-authorization policy shared by passkey and SSH decisions.

Both adapters bind the same `ReviewScope` (repository, policy, risk, PR, exact
head, live main, assessment digest and displayed scope digest). The controller,
retired Admin page and approval command resolved decisions through `OwnerAuthority`.
A valid rejection from either source wins; anything unverifiable is ignored,
so the gate fails closed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from scripts.pr_assessment import REPOSITORY
from scripts.pr_passkey import VERSION, Approvals, Kind, ReviewScope
from scripts.pr_policy import SIGNATURE, OwnerDecisions

MARKER = "<!-- matchforge-owner-decision:v2 -->"
Source = Literal["WebAuthn", "SSH"]


def ssh_message(scope: ReviewScope, kind: Kind) -> str:
    """The exact text the owner signs with namespace `matchforge-delivery`.

    Human-readable lines come first so the owner can check them before
    confirming; the fingerprint commits to the policy and both digests.
    """
    if kind not in ("approve", "reject"):
        raise ValueError("Unsupported owner decision")
    return (
        f"{VERSION}\n{REPOSITORY}\n{kind}\n{scope.number}\n{scope.head}\n{scope.base}\n"
        f"{scope.assessment_digest}\n{scope.scope_digest}\n{scope.fingerprint}\n"
    )


def ssh_comment(kind: Kind, signature: str) -> str:
    if not SIGNATURE.fullmatch(signature.strip()):
        raise ValueError("Expected one armored SSH signature")
    return f"{MARKER}\n{kind}\n{signature.strip()}"


def ssh_candidates(comments: list[dict[str, Any]]) -> list[tuple[Kind, str]]:
    found: list[tuple[Kind, str]] = []
    pattern = re.compile(rf"{re.escape(MARKER)}\n(approve|reject)\n(.+)", re.DOTALL)
    for note in reversed(comments):
        match = pattern.fullmatch(str(note.get("body", "")).strip())
        if match:
            found.append((match.group(1), match.group(2).strip()))  # type: ignore[arg-type]
    return found


@dataclass(frozen=True)
class Resolution:
    kind: Kind
    source: Source


class OwnerAuthority:
    """Resolve the owner's decision for one exact review scope."""

    def __init__(self, owner: OwnerDecisions, passkeys: Approvals | None = None) -> None:
        self.owner, self.passkeys = owner, passkeys

    def resolve(self, scope: ReviewScope, comments: list[dict[str, Any]]) -> Resolution | None:
        found: list[Resolution] = []
        if self.passkeys is not None:
            passkey = self.passkeys.decision(scope)
            if passkey is not None:
                found.append(Resolution(passkey, "WebAuthn"))
        for kind, signature in ssh_candidates(comments):
            if self.owner.verify(ssh_message(scope, kind), signature):
                found.append(Resolution(kind, "SSH"))
        for resolution in found:
            if resolution.kind == "reject":
                return resolution
        return found[0] if found else None
