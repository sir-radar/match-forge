from __future__ import annotations

from datetime import UTC, datetime

from football.providers.pitchapi import PitchApiFixture
from football.providers.soccerway_hybrid import (
    PATHWAY_BROWSER_RENDERED,
    PATHWAY_DIRECT_FEED,
    HybridPathTelemetry,
    reconcile_cross_path,
    render_soccerway_fallback,
    should_activate_browser,
)


def _fixture(
    match_id: str,
    *,
    status: str = "SCHEDULED",
    score: tuple[int | None, int | None] = (None, None),
) -> PitchApiFixture:
    return PitchApiFixture(
        provider_match_id=match_id,
        provider_competition_id="comp1",
        provider_home_team_id="h1",
        provider_away_team_id="a1",
        home_team_name="Home FC",
        away_team_name="Away FC",
        kickoff_at=datetime(2026, 12, 9, 18, 0, tzinfo=UTC),
        status=status,
        provider_status="1",
        home_score=score[0],
        away_score=score[1],
        minute=None,
        added_time=None,
        period=None,
        source_updated_at=None,
        observed_at=datetime(2026, 12, 9, 12, 0, tzinfo=UTC),
        provider_competition_name="ENGLAND: Premier League",
    )


def test_should_activate_browser_only_on_gaps_or_failures() -> None:
    assert should_activate_browser() is None
    assert should_activate_browser(primary_failed=True) == "PRIMARY_FAILED"
    assert should_activate_browser(enumeration_complete=False) == "INCOMPLETE_ENUMERATION"
    assert should_activate_browser(missing_expected=2) == "MISSING_EXPECTED_FIXTURES"
    assert should_activate_browser(ambiguous_holds=1) == "AMBIGUOUS_HOLDS"
    assert should_activate_browser(unmatched_predictions=3) == "UNMATCHED_PREDICTIONS"
    assert should_activate_browser(audit_due=True) == "SCHEDULED_AUDIT"


def test_reconcile_cross_path_recovers_unique_and_flags_discrepancies() -> None:
    primary = [_fixture("m1", status="SCHEDULED"), _fixture("m2")]
    secondary = [
        _fixture("m1", status="FINISHED", score=(2, 1)),
        _fixture("m1", status="FINISHED", score=(2, 1)),
        _fixture("m3"),
    ]
    merged, discrepancies, recovered = reconcile_cross_path(
        primary,
        secondary,
        primary_pathway=PATHWAY_DIRECT_FEED,
        secondary_pathway=PATHWAY_BROWSER_RENDERED,
    )
    assert [r.provider_match_id for r in merged] == ["m1", "m2", "m3"]
    assert recovered == 1
    assert {d.field for d in discrepancies} == {"status", "score"}


def test_hybrid_telemetry_serialization_and_safe_fallback(monkeypatch: object) -> None:
    telemetry = HybridPathTelemetry()
    telemetry.discovered_by_pathway[PATHWAY_DIRECT_FEED] = 235
    telemetry.duration_seconds_by_pathway[PATHWAY_DIRECT_FEED] = 1.2345
    data = telemetry.to_dict()
    assert data["pathway_used"] == PATHWAY_DIRECT_FEED
    assert data["browser_activations"] == 0
    assert data["duration_seconds_by_pathway"] == {PATHWAY_DIRECT_FEED: 1.234}

    from football.providers import soccerway_hybrid

    class DeniedReader:
        def __init__(self, _url: str) -> None:
            pass

        def allows(self, _url: str) -> bool:
            return False

    monkeypatch.setattr(soccerway_hybrid, "SourceReader", DeniedReader)  # type: ignore[attr-defined]
    assert render_soccerway_fallback("https://www.soccerway.com/england/premier-league/") == []
