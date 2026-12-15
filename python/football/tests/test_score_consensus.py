from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import UUID

from football.product.score_consensus import (
    ConsensusObservation,
    evaluate_consensus,
    reconcile_consensus_for_fixtures,
)

NOW = datetime(2026, 12, 15, 14, 0, tzinfo=UTC)
KICKOFF = NOW - timedelta(hours=3)


def _obs(
    provider: str,
    home: int | None,
    away: int | None,
    *,
    basis: str = "REGULATION_90",
    status: str = "FINISHED",
    kickoff: datetime = KICKOFF,
    observed: datetime = NOW,
    stale: bool = False,
    snap: int = 1,
) -> ConsensusObservation:
    return ConsensusObservation(
        provider_code=provider,
        home_score=home,
        away_score=away,
        result_score_basis=basis,
        kickoff_at=kickoff,
        observed_at=observed,
        source_snapshot_id=UUID(int=snap),
        canonical_status=status,
        stale=stale,
    )


def test_majority_two_vs_one_and_three_vs_one_apply_and_trigger_verification() -> None:
    d1 = evaluate_consensus(
        [
            _obs("api_football", 2, 1, snap=1),
            _obs("soccerway", 2, 1, snap=2),
            _obs("pitchapi", 1, 1, snap=3),
        ],
        KICKOFF,
    )
    assert d1.status == "MAJORITY_APPLIED"
    assert d1.selected_score == (2, 1, "REGULATION_90")
    assert d1.agreeing_providers == ("api_football", "soccerway")
    assert d1.dissenting_providers == ("pitchapi",)
    assert d1.needs_verification is True

    d2 = evaluate_consensus(
        [
            _obs("api_football", 2, 0, snap=1),
            _obs("soccerway", 2, 0, snap=2),
            _obs("pitchapi", 2, 0, snap=3),
            _obs("fotmob", 0, 2, snap=4),
        ],
        KICKOFF,
    )
    assert d2.status == "MAJORITY_APPLIED"
    assert d2.selected_score == (2, 0, "REGULATION_90")
    assert d2.total_independent_votes == 4
    assert d2.needs_verification is True


def test_ties_pluralities_and_insufficient_consensus_do_not_force_score() -> None:
    tie = evaluate_consensus(
        [_obs("api_football", 2, 1), _obs("soccerway", 1, 1)],
        KICKOFF,
    )
    assert tie.status == "NO_MAJORITY_TIE"
    assert tie.selected_score is None
    assert tie.needs_verification is True

    tie_four = evaluate_consensus(
        [
            _obs("api_football", 2, 1),
            _obs("soccerway", 2, 1),
            _obs("pitchapi", 1, 1),
            _obs("fotmob", 1, 1),
        ],
        KICKOFF,
    )
    assert tie_four.status == "NO_MAJORITY_TIE"
    assert tie_four.selected_score is None
    assert tie_four.needs_verification is True

    plurality = evaluate_consensus(
        [
            _obs("api_football", 2, 1),
            _obs("soccerway", 2, 1),
            _obs("pitchapi", 1, 1),
            _obs("fotmob", 0, 0),
        ],
        KICKOFF,
    )
    assert plurality.status == "NO_MAJORITY_PLURALITY"
    assert plurality.selected_score is None
    assert plurality.needs_verification is True

    single = evaluate_consensus([_obs("api_football", 2, 1)], KICKOFF)
    assert single.status == "INSUFFICIENT_CONSENSUS"
    assert single.selected_score is None
    assert single.needs_verification is False


def test_provider_dedup_and_correlated_feed_family_independence() -> None:
    # api_football + soccervital share one feed family -> tie (2 independent votes).
    correlated = evaluate_consensus(
        [
            _obs("api_football", 2, 1, observed=NOW - timedelta(minutes=5)),
            _obs("api_football", 2, 1, observed=NOW),
            _obs("soccervital", 2, 1, observed=NOW - timedelta(minutes=1)),
            _obs("soccerway", 1, 1, observed=NOW),
        ],
        KICKOFF,
    )
    assert correlated.total_independent_votes == 2
    assert correlated.status == "NO_MAJORITY_TIE"
    assert correlated.selected_score is None

    # soccerway + flashscore share one feed family -> 2-1 majority across 3 independent families.
    three_families = evaluate_consensus(
        [
            _obs("soccerway", 2, 1),
            _obs("flashscore", 2, 1),
            _obs("pitchapi", 2, 1),
            _obs("api_football", 1, 1),
        ],
        KICKOFF,
    )
    assert three_families.total_independent_votes == 3
    assert three_families.status == "MAJORITY_APPLIED"
    assert three_families.selected_score == (2, 1, "REGULATION_90")


def test_invalid_stale_out_of_tolerance_and_score_basis_separation() -> None:
    decision = evaluate_consensus(
        [
            _obs("api_football", 1, 1, basis="REGULATION_90"),
            _obs("soccerway", 1, 1, basis="EXTRA_TIME"),
            _obs("pitchapi", 1, 1, basis="PENALTY_SHOOTOUT"),
            _obs("fotmob", 1, 1, status="LIVE"),
            _obs("soccervital", None, 1),
            _obs("espn", 1, 1, kickoff=KICKOFF + timedelta(hours=2)),
            _obs("understat", 1, 1, stale=True),
        ],
        KICKOFF,
    )
    assert decision.total_independent_votes == 3
    assert decision.status == "NO_MAJORITY_TIE"
    reasons = {item["provider"]: item["reason"] for item in decision.excluded_observations}
    assert reasons == {
        "fotmob": "NON_FINAL_STATUS",
        "soccervital": "INCOMPLETE_SCORE",
        "espn": "KICKOFF_OUT_OF_TOLERANCE",
        "understat": "STALE_OBSERVATION",
    }


def test_reconcile_consensus_applies_and_verification_can_correct(
    monkeypatch: object,
) -> None:
    import football.product.score_consensus as sc

    fid = UUID("00000000-0000-0000-0000-000000000501")
    snap2 = UUID("00000000-0000-0000-0000-000000000502")
    conn = Mock()
    conn.transaction.side_effect = nullcontext

    monkeypatch.setattr(sc.kickoff_authority, "_denied_canonical_providers", lambda *_a: set())  # type: ignore[attr-defined]
    monkeypatch.setattr(sc, "fixture_attribution", lambda *_a: nullcontext())  # type: ignore[attr-defined]
    monkeypatch.setattr(sc, "correct_stale_history", lambda *_a: 1)  # type: ignore[attr-defined]

    # Initial Score Refresh: fixture is SCHEDULED, 2 providers say 2-1, 1 says 1-1 -> applies 2-1.
    conn.execute.side_effect = [
        Mock(fetchall=Mock(return_value=[(fid, KICKOFF, "SCHEDULED", None, None, "UNKNOWN")])),
        Mock(
            fetchall=Mock(
                return_value=[
                    (fid, "api_football", 2, 1, "REGULATION_90", KICKOFF, NOW, snap2, "FINISHED"),
                    (fid, "soccerway", 2, 1, "REGULATION_90", KICKOFF, NOW, snap2, "FINISHED"),
                    (fid, "pitchapi", 1, 1, "REGULATION_90", KICKOFF, NOW, snap2, "FINISHED"),
                ]
            )
        ),
        Mock(fetchall=Mock(return_value=[])),
        Mock(fetchone=Mock(return_value=("SCHEDULED", None, None, "UNKNOWN"))),
        Mock(rowcount=1),
    ]
    res = reconcile_consensus_for_fixtures(conn, [fid], apply=True, allow_correction=False)
    assert res["applied"] == [str(fid)]
    assert res["verification_needed"] == [str(fid)]

    # Later verification: fresh evidence shifts majority to 1-1 -> allow_correction=True updates.
    conn.execute.side_effect = [
        Mock(fetchall=Mock(return_value=[(fid, KICKOFF, "FINISHED", 2, 1, "REGULATION_90")])),
        Mock(
            fetchall=Mock(
                return_value=[
                    (fid, "api_football", 1, 1, "REGULATION_90", KICKOFF, NOW, snap2, "FINISHED"),
                    (fid, "soccerway", 1, 1, "REGULATION_90", KICKOFF, NOW, snap2, "FINISHED"),
                    (fid, "pitchapi", 1, 1, "REGULATION_90", KICKOFF, NOW, snap2, "FINISHED"),
                ]
            )
        ),
        Mock(fetchall=Mock(return_value=[])),
        Mock(fetchone=Mock(return_value=("FINISHED", 2, 1, "REGULATION_90"))),
        Mock(rowcount=1),
    ]
    res2 = reconcile_consensus_for_fixtures(conn, [fid], apply=True, allow_correction=True)
    assert res2["corrected"] == [str(fid)]
    assert res2["decisions"][str(fid)]["previous_score"] == {
        "status": "FINISHED",
        "home": 2,
        "away": 1,
        "basis": "REGULATION_90",
    }
