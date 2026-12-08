"""NATIVE_CONTINUITY_PRECEDENCE_V1: which disconnected teams native evidence decides."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from football.product import team_identity_reconciliation as reconciliation
from football.product import team_native_continuity
from football.product.team_identity_reconciliation import PairEvaluation

ORPHAN, TARGET, OTHER, LONE, LONE_TARGET = (UUID(int=n) for n in range(1, 6))


def _pair(left: UUID, right: UUID, status: str = "HELD", *reasons: str) -> PairEvaluation:
    return PairEvaluation((left, right), contract="ProductTeamMergeAutomationPolicyV1.1",
                          status=status, reasons=list(reasons))  # fmt: skip


@pytest.fixture
def judged(monkeypatch: pytest.MonkeyPatch) -> list[tuple[UUID, UUID | None]]:
    calls: list[tuple[UUID, UUID | None]] = []

    def evaluate(_connection: Any, absorbed: UUID, survivor: UUID | None, _native: Any) -> Any:
        calls.append((absorbed, survivor))
        contract = team_native_continuity.CONTRACT
        return PairEvaluation((absorbed, survivor or absorbed), contract=contract,
                              status="ELIGIBLE", survivor=survivor, absorbed=absorbed)  # fmt: skip

    monkeypatch.setattr(team_native_continuity, "evaluate", evaluate)
    return calls


def test_native_evidence_decides_an_orphan_whose_pairs_are_all_held(judged: list[Any]) -> None:
    held = _pair(ORPHAN, TARGET, "HELD", "SEASON_BELOW_THRESHOLD:x")
    other = _pair(ORPHAN, OTHER, "HELD", "PAIR_NOT_ONE_TO_ONE")
    orphans = {ORPHAN: (TARGET, {}), LONE: (LONE_TARGET, {})}
    result = reconciliation.native_continuity_precedence(None, [held, other], orphans)  # type: ignore[arg-type]
    added = [item for item in result if item.contract == team_native_continuity.CONTRACT]
    assert [(item.absorbed, item.survivor) for item in added] == [
        (ORPHAN, TARGET),
        (LONE, LONE_TARGET),
    ]
    assert (
        reconciliation.NATIVE_FIRST in held.reasons and reconciliation.NATIVE_FIRST in other.reasons
    )


@pytest.mark.parametrize(
    "pairs",
    [
        # An eligible pair of the orphan or its target goes first; the next plan restates.
        [_pair(ORPHAN, OTHER, "ELIGIBLE"), _pair(ORPHAN, TARGET)],
        [_pair(TARGET, OTHER, "ELIGIBLE"), _pair(ORPHAN, TARGET)],
        # The two IDs' records disagree about a shared match.
        [_pair(ORPHAN, TARGET, "HELD", "SCORE_CONFLICT:abc")],
        [_pair(ORPHAN, TARGET, "HELD", "SIDE_CONFLICT:abc")],
    ],
)
def test_native_evidence_waits_or_stays_held(
    judged: list[Any], pairs: list[PairEvaluation]
) -> None:
    result = reconciliation.native_continuity_precedence(None, pairs, {ORPHAN: (TARGET, {})})  # type: ignore[arg-type]
    assert result == pairs and not judged
    assert all(reconciliation.NATIVE_FIRST not in item.reasons for item in pairs)


def test_an_orphan_only_its_target_pairs_name_waits_as_before(judged: list[Any]) -> None:
    pairs = [_pair(TARGET, OTHER)]
    assert reconciliation.native_continuity_precedence(None, pairs, {ORPHAN: (TARGET, {})}) == pairs  # type: ignore[arg-type]
