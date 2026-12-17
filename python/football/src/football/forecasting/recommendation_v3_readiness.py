from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from football.forecasting.recommendation_team_goals import RecommendationAcceptancePolicy

CapabilityStatus = Literal[
    "APPROVED_FOR_PRODUCTION",
    "SHADOW_ONLY",
    "BLOCKED",
    "PROPOSED",
]


@dataclass(frozen=True, slots=True)
class V3CapabilityAssessment:
    issue_ref: str
    capability: str
    status: CapabilityStatus
    blocked_by_gate: str | None
    reason: str


@dataclass(frozen=True, slots=True)
class V3ReadinessSummary:
    distinct_model_families: tuple[str, ...]
    genuine_multi_model_consensus_available: bool
    prospective_odds_samples: int
    ev_ranking_authorized: bool
    g4_gate_passed: bool
    assessments: tuple[V3CapabilityAssessment, ...]


def assess_v3_recommendation_readiness(
    *,
    registered_model_families: Sequence[str],
    prospective_odds_samples: int,
    g4_gate_passed: bool = False,
    policy: RecommendationAcceptancePolicy | None = None,
) -> V3ReadinessSummary:
    """Audit V3 intelligence readiness without bypassing G4 or promoting unapproved models."""
    pol = policy or RecommendationAcceptancePolicy()
    families = tuple(sorted({f.strip() for f in registered_model_families if f.strip()}))
    multi_model_ready = len(families) >= pol.min_independent_models_for_consensus
    ev_ready = prospective_odds_samples >= pol.min_prospective_odds_samples

    assessments = (
        V3CapabilityAssessment(
            issue_ref="#402",
            capability="Independent multi-model provenance & consensus scoring",
            status="SHADOW_ONLY" if not multi_model_ready else "APPROVED_FOR_PRODUCTION",
            blocked_by_gate=None if multi_model_ready else "MIN_INDEPENDENT_MODELS",
            reason=(
                f"{len(families)} independent model family registered "
                f"(need >= {pol.min_independent_models_for_consensus} for consensus)."
            ),
        ),
        V3CapabilityAssessment(
            issue_ref="#574",
            capability="Adaptive matchup intelligence & favourite vulnerability diagnostics",
            status="SHADOW_ONLY",
            blocked_by_gate="OFFLINE_ACCEPTANCE",
            reason="Diagnostics and vulnerability tracking remain shadow-only pending validation.",
        ),
        V3CapabilityAssessment(
            issue_ref="#651",
            capability="Unified adaptive football intelligence & scientific model expansion",
            status="BLOCKED" if not g4_gate_passed else "SHADOW_ONLY",
            blocked_by_gate=None if g4_gate_passed else "G4",
            reason=(
                "Deferred by V3 G4 acceptance dependency; no unapproved model fitting or promotion."
                if not g4_gate_passed
                else "G4 passed; eligible for shadow evaluation."
            ),
        ),
        V3CapabilityAssessment(
            issue_ref="#575",
            capability="EV-aware ranking & prospective SportyBet NG ROI validation",
            status="SHADOW_ONLY" if not ev_ready else "PROPOSED",
            blocked_by_gate=None if ev_ready else "MIN_PROSPECTIVE_ODDS_SAMPLES",
            reason=(
                f"{prospective_odds_samples}/{pol.min_prospective_odds_samples} "
                "prospective settled odds samples available."
            ),
        ),
    )

    return V3ReadinessSummary(
        distinct_model_families=families,
        genuine_multi_model_consensus_available=multi_model_ready,
        prospective_odds_samples=prospective_odds_samples,
        ev_ranking_authorized=ev_ready,
        g4_gate_passed=g4_gate_passed,
        assessments=assessments,
    )
