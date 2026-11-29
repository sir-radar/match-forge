"""Qualification of the corners and cards count markets (V3 M07, M08).

A count market may get a modelling candidate only when its facts are both
identifiable and supported:

- rule identity: independent providers report the same count for the same match
  (a systematic disagreement means they count different things, for example taken
  versus awarded corners, or a second yellow counted once or twice);
- support: enough history, across enough calendar time, to fit and to evaluate
  out of time.

The verdict is either QUALIFIED or SUPPORT_BLOCKED with every unmet criterion and
its measured value, so the blocker is exact and re-checkable as data grows.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

QUALIFIED, SUPPORT_BLOCKED = "QUALIFIED", "SUPPORT_BLOCKED"


@dataclass(frozen=True, slots=True)
class QualificationCriteria:
    """Version 1 criteria. Rule identity needs near-exact cross-provider agreement;
    support needs two seasons of span and enough matches for out-of-time evaluation."""

    min_exact_agreement: float = 0.98
    min_paired_matches: int = 300
    min_fixtures: int = 20_000
    min_history_days: int = 730
    version: str = "count-market-qualification-v1"


@dataclass(frozen=True, slots=True)
class CountMarketEvidence:
    market: str
    fixtures_with_counts: int
    paired_matches: int
    exact_agreements: int
    first_kickoff: date | None
    last_kickoff: date | None


def qualify(
    evidence: CountMarketEvidence, criteria: QualificationCriteria | None = None
) -> dict[str, object]:
    criteria = criteria or QualificationCriteria()
    agreement = (
        evidence.exact_agreements / evidence.paired_matches if evidence.paired_matches else None
    )
    span = (
        (evidence.last_kickoff - evidence.first_kickoff).days
        if evidence.first_kickoff and evidence.last_kickoff
        else 0
    )
    unmet = []
    if evidence.paired_matches < criteria.min_paired_matches:
        unmet.append(f"paired_matches {evidence.paired_matches} < {criteria.min_paired_matches}")
    if agreement is None or agreement < criteria.min_exact_agreement:
        unmet.append(
            f"exact_agreement {agreement if agreement is None else round(agreement, 4)}"
            f" < {criteria.min_exact_agreement}"
        )
    if evidence.fixtures_with_counts < criteria.min_fixtures:
        unmet.append(f"fixtures {evidence.fixtures_with_counts} < {criteria.min_fixtures}")
    if span < criteria.min_history_days:
        unmet.append(f"history_days {span} < {criteria.min_history_days}")
    return {
        "market": evidence.market,
        "criteria": criteria.version,
        "verdict": SUPPORT_BLOCKED if unmet else QUALIFIED,
        "exact_agreement": None if agreement is None else round(agreement, 4),
        "history_days": span,
        "fixtures_with_counts": evidence.fixtures_with_counts,
        "unmet": unmet,
    }
