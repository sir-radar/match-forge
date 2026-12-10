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

    class BlockedHosts:
        def __call__(self, _url: str) -> bool:
            return False

    monkeypatch.setattr(soccerway_hybrid, "_PublicHosts", BlockedHosts)  # type: ignore[attr-defined]
    assert render_soccerway_fallback("https://www.soccerway.com/england/premier-league/") == []


def test_audit_soccerway_discrepancies_classifies_all_stages() -> None:
    from football.providers.soccerway_hybrid import audit_soccerway_discrepancies

    source = [_fixture("m1"), _fixture("m2"), _fixture("m3"), _fixture("m4")]
    report = audit_soccerway_discrepancies(
        source,
        observed_ids={"m1", "m2", "m3"},
        mapped_fixture_by_match={"m1": "f1", "m2": "f2"},
        decision_by_match={"m3": ("REVIEW_REQUIRED", "no exact canonical candidate")},
        frontend_visible_fixtures={"f1"},
    )
    assert report.source_count == 4
    assert report.observed_count == 3
    assert report.mapped_count == 2
    assert report.frontend_visible_count == 1
    assert report.by_classification == {
        "ACQUISITION_OR_PERSISTENCE_GAP": 1,
        "FRONTEND_VISIBILITY_GAP": 1,
        "IDENTITY_VERIFICATION_HOLD": 1,
    }


def test_try_browser_competition_fallback_activates_and_recovers(
    tmp_path: object, monkeypatch: object
) -> None:
    from pathlib import Path
    from unittest.mock import MagicMock

    from football.product import soccerway_recovery
    from football.product.operational_provider_sync import OperationalProviderSync
    from football.product.operational_support import SyncCounts
    from football.providers.soccerway import SoccerwayCompetition, SoccerwayResponse

    sync = OperationalProviderSync(MagicMock(), Path(str(tmp_path)), provider_code="soccerway")
    run = soccerway_recovery._Run(sync, MagicMock(), SyncCounts(), {}, set(), {}, {})

    monkeypatch.setattr(soccerway_recovery, "render_soccerway_fallback", lambda _url: [])  # type: ignore[attr-defined]
    ok, comp = soccerway_recovery._try_browser_competition_fallback(
        run,
        "england/premier-league",
        "results",
        "competition-results:england/premier-league",
        incomplete=True,
    )
    assert (ok, comp) == (False, None)
    assert run.hybrid.browser_activations == 1
    assert run.hybrid.browser_failures == 1
    assert run.hybrid.activation_reasons == ["INCOMPLETE_ENUMERATION"]

    fake_resp = SoccerwayResponse(
        resource_url="https://www.soccerway.com/england/premier-league/results/",
        fetched_at=datetime(2026, 12, 9, 12, 0, tzinfo=UTC),
        sha256="abc",
        raw=b"raw",
        content_type="text/html",
        feeds=(),
    )
    monkeypatch.setattr(soccerway_recovery, "render_soccerway_fallback", lambda _url: [fake_resp])  # type: ignore[attr-defined]
    monkeypatch.setattr(soccerway_recovery, "_retain", lambda *_a, **_kw: None)  # type: ignore[attr-defined]
    monkeypatch.setattr(  # type: ignore[attr-defined]
        soccerway_recovery,
        "response_competitions",
        lambda _r: [
            SoccerwayCompetition("comp_pl", "Premier League", "England", "england/premier-league")
        ],
    )
    ok2, comp2 = soccerway_recovery._try_browser_competition_fallback(
        run,
        "england/premier-league",
        "results",
        "competition-results:england/premier-league",
        incomplete=False,
    )
    assert (ok2, comp2) == (True, "comp_pl")
    assert run.hybrid.browser_activations == 2
    assert run.hybrid.browser_successes == 1
    assert run.hybrid.pathway_used == PATHWAY_BROWSER_RENDERED


def test_extract_embedded_feeds_unpacks_schedule_tuple_and_results() -> None:
    from football.providers.soccerway import SoccerwayResponse, normalize_soccerway_matches
    from football.providers.soccerway_hybrid import _extract_embedded_feeds

    feed_body = (
        "SA÷1¬~ZA÷ENGLAND: Premier League¬ZEE÷comp1¬ZB÷198¬ZY÷England¬ZL÷/england/premier-league/¬~"
        "AA÷m123¬AD÷1796839200¬AB÷1¬CR÷1¬AC÷1¬AE÷Arsenal¬AF÷Chelsea¬PX÷h1¬PY÷a1¬~"
    )
    html = (
        f'<html><head><link rel="canonical" href="https://www.soccerway.com/england/premier-league/fixtures/"></head>'
        f"<body><script>cjs.initialFeeds['fixtures'] = {{data: `{feed_body}`}};</script>"
        f"<div>Showing <span>1</span> of <span>1</span></div></body></html>"
    ).encode()
    feeds = _extract_embedded_feeds(html)
    assert len(feeds) == 1
    assert isinstance(feeds[0], str)
    resp = SoccerwayResponse(
        resource_url="https://www.soccerway.com/england/premier-league/fixtures/",
        fetched_at=datetime(2026, 12, 9, 12, 0, tzinfo=UTC),
        sha256="x",
        raw=html,
        content_type="text/html",
        feeds=feeds,
    )
    rows = normalize_soccerway_matches(resp, {})
    assert [r.provider_match_id for r in rows] == ["m123"]


def test_extract_rendered_competition_evidence() -> None:
    from football.providers.soccerway_hybrid import extract_rendered_competition_evidence

    html = (
        '<html><head><link rel="canonical" href="https://www.soccerway.com/england/premier-league/"></head>'
        '<body><nav class="breadcrumb"><a>Football</a><a>England</a></nav>'
        "<h1>Premier League 2026/2027</h1></body></html>"
    )
    ev = extract_rendered_competition_evidence(
        html, "https://www.soccerway.com/england/premier-league/"
    )
    assert ev.canonical_url == "https://www.soccerway.com/england/premier-league/"
    assert ev.heading == "Premier League 2026/2027"
    assert ev.breadcrumbs == ("Football", "England")
