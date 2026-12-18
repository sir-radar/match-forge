"""Focused tests for Opta Power Rankings public adapter, 5-table sync, isolation, and evaluation."""

from __future__ import annotations

import os
from contextlib import nullcontext
from datetime import UTC, date, datetime
from uuid import uuid4

import psycopg
import pytest
from football.forecasting.club_strength_evaluation import (
    ClubStrengthObservationRecord,
    EvaluationFixtureRecord,
)
from football.forecasting.opta_strength_features import (
    LeagueStrengthObservationRecord,
    evaluate_opta_and_statsultra_variants_by_gender,
    select_pre_kickoff_club_strength,
    select_pre_kickoff_league_strength,
)
from football.forecasting.pitchapi_v3 import (
    MatchHistoryFeaturesV1,
    TeamHistoryFeaturesV1,
    TransferableParametersV1,
)
from football.product.opta_power_rankings_sync import (
    _GenderedCompetitionIndex,
    _GenderedTeamIndex,
    _resolve_competition_by_name,
    build_opta_coverage_report,
    compare_opta_and_statsultra,
    reconcile_opta_identities,
    resolve_opta_club_identity,
    sync_opta_power_rankings,
)
from football.providers.opta_power_rankings import (
    OPTA_PROVIDER_CODE,
    OptaClubRating,
    OptaCredentialsMissingError,
    OptaIncompleteSnapshotError,
    OptaParseError,
    OptaPowerRankingsConfig,
    derive_league_ratings_from_clubs,
    evaluate_snapshot_freshness,
    fetch_opta_json_payload,
    parse_opta_club_rankings,
    parse_opta_league_rankings,
)


def _men_clubs_payload(
    *,
    published: str = "2026-12-17",
    updated: str = "2026-12-17T06:17:42Z",
    rating: float = 95.4,
) -> dict[str, object]:
    return {
        "source_published_date": published,
        "source_updated_at": updated,
        "expected_club_count": 2,
        "clubs": [
            {
                "contestantId": "opta-ars-1",
                "optaId": 3,
                "contestantName": "Arsenal",
                "contestantShortName": "Arsenal",
                "contestantClubName": "Arsenal FC",
                "contestantCode": "ARS",
                "country": "England",
                "confederation": "Europe",
                "leagueId": "opta-epl",
                "league": "Premier League",
                "rank": 1,
                "currentGlobalRank": 1,
                "currentRating": rating,
                "lastWeekRating": 95.0,
                "lastWeekGlobalRank": 2,
            },
            {
                "contestantId": "opta-liv-2",
                "optaId": 14,
                "contestantName": "Liverpool",
                "contestantCode": "LIV",
                "country": "England",
                "confederation": "Europe",
                "leagueId": "opta-epl",
                "league": "Premier League",
                "rank": 2,
                "currentGlobalRank": 2,
                "currentRating": 94.1,
            },
        ],
    }


def _women_clubs_payload(
    *,
    published: str = "2026-12-17",
    updated: str = "2026-12-17T06:17:43Z",
) -> dict[str, object]:
    return {
        "source_published_date": published,
        "source_updated_at": updated,
        "expected_club_count": 2,
        "clubs": [
            {
                "contestantId": "opta-ars-w",
                "optaId": 9003,
                "contestantName": "Arsenal",
                "contestantCode": "ARS",
                "country": "England",
                "confederation": "Europe",
                "leagueId": "opta-wsl",
                "league": "Women's Super League",
                "rank": 1,
                "currentGlobalRank": 1,
                "currentRating": 92.8,
            },
            {
                "contestantId": "opta-barca-w",
                "optaId": 9121,
                "contestantName": "Barcelona",
                "contestantCode": "BAR",
                "country": "Spain",
                "confederation": "Europe",
                "leagueId": "opta-ligaf",
                "league": "Primera División Femenina",
                "rank": 2,
                "currentGlobalRank": 2,
                "currentRating": 100.0,
            },
        ],
    }


def _men_leagues_payload(*, published: str = "2026-12-17") -> dict[str, object]:
    return {
        "source_published_date": published,
        "source_updated_at": f"{published}T06:17:42Z",
        "expected_league_count": 1,
        "leagues": [
            {
                "leagueId": "opta-epl",
                "leagueName": "Premier League",
                "countryName": "England",
                "confederationName": "Europe",
                "leagueSize": 20,
                "globalRank": 1,
                "lastWeekGlobalRank": 1,
                "seasonAverageRating": 88.2,
                "top10Rating": 91.5,
                "top5Rating": 93.8,
            }
        ],
    }


def test_private_tm14_requires_creds_while_public_dataviz_is_enabled_by_default() -> None:
    cfg = OptaPowerRankingsConfig.from_env({})
    assert cfg.enabled is True
    assert cfg.men_leagues_url.startswith("https://dataviz.theanalyst.com/")
    with pytest.raises(OptaCredentialsMissingError):
        fetch_opta_json_payload("https://api.performfeeds.com/soccerdata/powerrankings", cfg)


def test_opta_parsers_and_derived_leagues_validation() -> None:
    men = parse_opta_club_rankings(_men_clubs_payload(), gender="MEN")
    women = parse_opta_club_rankings(_women_clubs_payload(), gender="WOMEN")
    assert men.accepted_count == 2 and men.rejected_count == 0
    assert women.accepted_count == 2 and women.rejected_count == 0
    assert men.clubs[0].rank_7d_delta == 1
    assert men.clubs[0].rating_7d_delta == 0.4

    derived = derive_league_ratings_from_clubs(women)
    assert derived.rating_source == "derived_from_opta_club_ratings"
    assert all(
        row.rating_source == "derived_from_opta_club_ratings" for row in derived.leagues
    )

    native_leagues = parse_opta_league_rankings(_men_leagues_payload(), gender="MEN")
    assert native_leagues.leagues[0].rating_source == "source_reported"
    assert native_leagues.leagues[0].top_10_rating == 91.5

    with pytest.raises(OptaIncompleteSnapshotError):
        parse_opta_club_rankings({"clubs": []}, gender="MEN")
    with pytest.raises(OptaIncompleteSnapshotError):
        parse_opta_club_rankings(
            {
                "clubs": [
                    {
                        "contestantId": "1",
                        "contestantName": "X",
                        "currentRating": 105.0,
                        "rank": 1,
                    }
                ]
            },
            gender="MEN",
        )
    with pytest.raises(OptaParseError):
        parse_opta_club_rankings("not-json-list-or-dict", gender="MEN")


def test_freshness_distinguishes_current_awaiting_and_stale() -> None:
    now = datetime(2026, 12, 17, 6, 30, tzinfo=UTC)
    assert (
        evaluate_snapshot_freshness(
            expected_date=date(2026, 12, 17),
            source_published_date=date(2026, 12, 17),
            source_updated_at=None,
            now_utc=now,
        )
        == "CURRENT"
    )
    assert (
        evaluate_snapshot_freshness(
            expected_date=date(2026, 12, 17),
            source_published_date=date(2026, 12, 16),
            source_updated_at=None,
            now_utc=now,
        )
        == "AWAITING_PUBLICATION"
    )
    assert (
        evaluate_snapshot_freshness(
            expected_date=date(2026, 12, 17),
            source_published_date=date(2026, 12, 14),
            source_updated_at=None,
            now_utc=now,
        )
        == "STALE"
    )


def test_gender_isolated_identity_resolution_and_quarantine() -> None:
    men_arsenal = uuid4()
    women_arsenal = uuid4()
    dup_a, dup_b = uuid4(), uuid4()
    index = _GenderedTeamIndex(
        by_native_id={},
        team_genders={men_arsenal: "MEN", women_arsenal: "WOMEN", dup_a: "MEN", dup_b: "MEN"},
        by_gender_name_country={
            ("MEN", "arsenal", "england"): (men_arsenal,),
            ("WOMEN", "arsenal", "england"): (women_arsenal,),
            ("MEN", "united", "england"): (dup_a, dup_b),
        },
    )
    women_club = OptaClubRating(
        contestant_id="w-1",
        opta_id=9003,
        club_name="Arsenal",
        short_name="Arsenal",
        full_club_name="Arsenal Women",
        club_code="ARS",
        gender="WOMEN",
        country_id=None,
        country_name="England",
        confederation_id=None,
        confederation_name="Europe",
        league_id=None,
        league_name="WSL",
        global_rank=1,
        confederation_rank=1,
        league_global_rank=1,
        league_confederation_rank=1,
        current_rating=90.0,
        highest_season_rating=None,
        lowest_season_rating=None,
        season_average_rating=None,
        last_week_rating=None,
        last_week_global_rank=None,
        last_week_confederation_rank=None,
        rank_7d_delta=None,
        rating_7d_delta=None,
        tournaments=(),
        source_url=None,
    )
    tid, status = resolve_opta_club_identity(women_club, index)
    assert tid == women_arsenal and status == "MATCHED"

    ambig_club = OptaClubRating(
        contestant_id="m-dup",
        opta_id=999,
        club_name="United",
        short_name=None,
        full_club_name=None,
        club_code="UTD",
        gender="MEN",
        country_id=None,
        country_name="England",
        confederation_id=None,
        confederation_name="Europe",
        league_id=None,
        league_name="Premier League",
        global_rank=50,
        confederation_rank=None,
        league_global_rank=None,
        league_confederation_rank=None,
        current_rating=75.0,
        highest_season_rating=None,
        lowest_season_rating=None,
        season_average_rating=None,
        last_week_rating=None,
        last_week_global_rank=None,
        last_week_confederation_rank=None,
        rank_7d_delta=None,
        rating_7d_delta=None,
        tournaments=(),
        source_url=None,
    )
    tid2, status2 = resolve_opta_club_identity(ambig_club, index)
    assert tid2 is None and status2 == "AMBIGUOUS"


def test_temporal_leakage_and_gender_isolation_in_feature_selection() -> None:
    team_id = uuid4()
    comp_id = uuid4()
    kickoff = datetime(2026, 12, 17, 6, 0, tzinfo=UTC)  # Before 06:30 UTC (07:30 Lagos) refresh!

    prior_obs = ClubStrengthObservationRecord(
        provider_code=OPTA_PROVIDER_CODE,
        canonical_team_id=team_id,
        observed_date=date(2026, 12, 16),
        source_updated_at=datetime(2026, 12, 16, 6, 17, tzinfo=UTC),
        ingested_at=datetime(2026, 12, 16, 6, 31, tzinfo=UTC),
        overall_rating=86.0,
        attack_rating=None,
        defence_rating=None,
        global_rank=12,
        gender="WOMEN",
    )
    post_kickoff_obs = ClubStrengthObservationRecord(
        provider_code=OPTA_PROVIDER_CODE,
        canonical_team_id=team_id,
        observed_date=date(2026, 12, 17),
        source_updated_at=datetime(2026, 12, 17, 6, 17, tzinfo=UTC),
        ingested_at=datetime(2026, 12, 17, 6, 31, tzinfo=UTC),
        overall_rating=91.0,
        attack_rating=None,
        defence_rating=None,
        global_rank=5,
        gender="WOMEN",
    )
    wrong_gender_obs = ClubStrengthObservationRecord(
        provider_code=OPTA_PROVIDER_CODE,
        canonical_team_id=team_id,
        observed_date=date(2026, 12, 16),
        source_updated_at=datetime(2026, 12, 16, 6, 17, tzinfo=UTC),
        ingested_at=datetime(2026, 12, 16, 6, 31, tzinfo=UTC),
        overall_rating=99.0,
        attack_rating=None,
        defence_rating=None,
        global_rank=1,
        gender="MEN",
    )
    selected = select_pre_kickoff_club_strength(
        [prior_obs, post_kickoff_obs, wrong_gender_obs],
        gender="WOMEN",
        kickoff_at=kickoff,
    )
    assert selected == prior_obs

    lg_prior = LeagueStrengthObservationRecord(
        provider_code=OPTA_PROVIDER_CODE,
        gender="WOMEN",
        canonical_competition_id=comp_id,
        observed_date=date(2026, 12, 16),
        source_updated_at=datetime(2026, 12, 16, 6, 17, tzinfo=UTC),
        ingested_at=datetime(2026, 12, 16, 6, 31, tzinfo=UTC),
        average_rating=84.5,
        top_10_average_rating=None,
        top_5_average_rating=88.0,
        league_rank=2,
        club_count=12,
        rating_source="source_reported",
    )
    assert (
        select_pre_kickoff_league_strength([lg_prior], gender="MEN", kickoff_at=kickoff) is None
    )
    assert (
        select_pre_kickoff_league_strength([lg_prior], gender="WOMEN", kickoff_at=kickoff)
        == lg_prior
    )


def test_shadow_evaluation_enforces_min_sample_size_by_gender() -> None:
    t1, t2, cid = uuid4(), uuid4(), uuid4()
    rolling = TeamHistoryFeaturesV1(
        appearances=10, goals_for_mean=1.5, goals_against_mean=1.0, npxg_for_mean=1.4
    )
    fixtures = [
        EvaluationFixtureRecord(
            fixture_id=uuid4(),
            kickoff_at=datetime(2026, 12, 10 + i, 15, 0, tzinfo=UTC),
            competition_id=cid,
            competition_name="WSL",
            competition_type="LEAGUE",
            geographic_scope="England",
            home_team_id=t1,
            away_team_id=t2,
            home_country="England",
            away_country="England",
            home_score=2 if i % 2 == 0 else 1,
            away_score=1,
            features=MatchHistoryFeaturesV1(home=rolling, away=rolling),
        )
        for i in range(6)
    ]
    base_params = TransferableParametersV1(
        home_intercept=0.2,
        away_intercept=0.0,
        attack_goals_weight=0.3,
        defense_goals_weight=0.2,
        beta_xg_for=0.2,
        population_goal_mean=1.35,
        population_npxg_mean=1.25,
    )
    res = evaluate_opta_and_statsultra_variants_by_gender(
        gender="WOMEN",
        fixtures=fixtures,
        club_observations_by_team={},
        league_observations_by_comp={},
        base_parameters=base_params,
    )
    assert res["status"] == "INSUFFICIENT_EVIDENCE"


def test_opta_sync_idempotency_partial_failure_stale_handling_and_independence() -> None:
    if os.environ.get("TEST_DATABASE_URL"):
        from tests.integration.test_team_identity_correction import isolated_database

        ctx = isolated_database("20261217212221")
        is_isolated = True
    else:
        db_url = os.environ.get("DATABASE_URL")
        if not db_url:
            pytest.skip("Neither TEST_DATABASE_URL nor DATABASE_URL is set")
        ctx = nullcontext(db_url)
        is_isolated = False

    with ctx as url, psycopg.connect(url) as conn:
        try:
            _run_opta_db_sync_assertions(conn)
        finally:
            if not is_isolated:
                with conn.transaction():
                    for tbl in (
                        "football.opta_men_club_rankings",
                        "football.opta_women_club_rankings",
                        "football.opta_men_league_rankings",
                        "football.opta_women_league_rankings",
                        "football.opta_power_rankings_sync_runs",
                    ):
                        conn.execute(f"DELETE FROM {tbl} WHERE observed_date = '2025-01-15'")


def _run_opta_db_sync_assertions(conn: psycopg.Connection) -> None:
    sched = datetime(2025, 1, 15, 6, 30, tzinfo=UTC)
    offline_cfg = OptaPowerRankingsConfig(
        index_js_url="",
        men_clubs_url="https://api.performfeeds.com/men/clubs",
        women_clubs_url="https://api.performfeeds.com/women/clubs",
        men_leagues_url="https://api.performfeeds.com/men/leagues",
        women_leagues_url="https://api.performfeeds.com/women/leagues",
    )
    r1 = sync_opta_power_rankings(
        conn,
        config=offline_cfg,
        scheduled_for=sched,
        men_clubs_payload=_men_clubs_payload(
            published="2025-01-15", updated="2025-01-15T06:17:42Z"
        ),
        women_clubs_payload=_women_clubs_payload(
            published="2025-01-15", updated="2025-01-15T06:17:43Z"
        ),
        men_leagues_payload=_men_leagues_payload(published="2025-01-15"),
        women_leagues_payload=None,
        derive_missing_leagues=True,
    )
    assert r1.overall_status == "SUCCEEDED"
    by_scope = {d.dataset_scope: d for d in r1.datasets}
    assert by_scope["MEN_CLUBS"].imported_count == 2
    assert by_scope["WOMEN_CLUBS"].imported_count == 2
    assert by_scope["MEN_LEAGUES"].rating_source == "source_reported"
    assert by_scope["WOMEN_LEAGUES"].rating_source == "derived_from_opta_club_ratings"

    # Repeat run is idempotent
    r2 = sync_opta_power_rankings(
        conn,
        config=offline_cfg,
        scheduled_for=sched,
        men_clubs_payload=_men_clubs_payload(
            published="2025-01-15", updated="2025-01-15T06:17:42Z"
        ),
        women_clubs_payload=_women_clubs_payload(
            published="2025-01-15", updated="2025-01-15T06:17:43Z"
        ),
        men_leagues_payload=_men_leagues_payload(published="2025-01-15"),
        women_leagues_payload=None,
        derive_missing_leagues=True,
    )
    by_scope_2 = {d.dataset_scope: d for d in r2.datasets}
    assert by_scope_2["MEN_CLUBS"].imported_count == 0
    assert by_scope_2["MEN_CLUBS"].unchanged_count == 2

    # Partial failure (non-public URL without credentials for women's clubs; stale men's clubs)
    r3 = sync_opta_power_rankings(
        conn,
        config=offline_cfg,
        scheduled_for=datetime(2025, 1, 18, 6, 30, tzinfo=UTC),
        men_clubs_payload=_men_clubs_payload(
            published="2025-01-15", updated="2025-01-15T06:17:42Z"
        ),
        women_clubs_payload=None,
        men_leagues_payload=_men_leagues_payload(published="2025-01-15"),
        women_leagues_payload=None,
        derive_missing_leagues=False,
    )
    assert r3.overall_status == "PARTIAL"
    by_scope_3 = {d.dataset_scope: d for d in r3.datasets}
    assert by_scope_3["MEN_CLUBS"].freshness_status == "STALE"
    assert by_scope_3["MEN_CLUBS"].observed_date == date(2025, 1, 15)
    assert by_scope_3["WOMEN_CLUBS"].status == "FAILED"
    assert by_scope_3["WOMEN_LEAGUES"].status == "FAILED"

    women_rows = conn.execute(
        "SELECT count(*) FROM football.opta_women_club_rankings WHERE observed_date = '2025-01-15'"
    ).fetchone()[0]
    assert women_rows == 2

    cov = build_opta_coverage_report(conn)
    assert cov["provider_code"] == OPTA_PROVIDER_CODE
    assert len(cov["latest_sync_by_scope"]) == 4
    assert isinstance(compare_opta_and_statsultra(conn), list)

    rec1 = reconcile_opta_identities(conn)
    rec2 = reconcile_opta_identities(conn)
    assert all(st["rows_updated"] == 0 for st in rec2["datasets"].values())
    assert set(rec1["datasets"].keys()) == {
        "men_clubs",
        "women_clubs",
        "men_leagues",
        "women_leagues",
    }


def test_parse_club_recovers_missing_name_and_captures_rejection_diagnostics() -> None:
    payload = {
        "source_published_date": "2026-12-17",
        "clubs": [
            {
                "contestantId": "valid-unnamed-1",
                "optaId": 13671,
                "rank": 1013,
                "currentRating": 74.08,
                "country": "Romania",
                "league": "Romania Liga I",
            },
            {
                "contestantId": "bad-rating-row",
                "contestantName": "Bad Rating FC",
                "rank": 1014,
                "currentRating": 150.0,
            },
            {
                "contestantName": "Missing Id FC",
                "rank": 1015,
                "currentRating": 50.0,
            },
        ],
    }
    snap = parse_opta_club_rankings(payload, gender="MEN")
    assert snap.accepted_count == 1
    assert snap.rejected_count == 2
    assert snap.clubs[0].contestant_id == "valid-unnamed-1"
    assert snap.clubs[0].club_name is None
    assert len(snap.rejections) == 2
    assert snap.rejections[0].reason_code == "RATING_OUT_OF_RANGE"
    assert snap.rejections[0].contestant_id == "bad-rating-row"
    assert snap.rejections[1].reason_code == "MISSING_REQUIRED_FIELD"


def test_gendered_resolution_uses_scoped_aliases_women_tokens_and_disambiguation() -> None:
    live_arsenal = uuid4()
    orphan_arsenal = uuid4()
    comp_id = uuid4()
    comp_team = uuid4()
    women_lyon = uuid4()

    idx = _GenderedTeamIndex(
        by_native_id={},
        team_genders={
            live_arsenal: "MEN",
            orphan_arsenal: "MEN",
            comp_team: "MEN",
            women_lyon: "WOMEN",
        },
        by_gender_name_country={
            ("MEN", "arsenal", "england"): (live_arsenal, orphan_arsenal),
            ("WOMEN", "lyon", "france"): (women_lyon,),
        },
        by_gender_comp_name={
            ("MEN", comp_id, "special"): (comp_team,),
        },
        by_gender_variant_country={},
        exact_folded_names={
            live_arsenal: frozenset({"arsenal"}),
            orphan_arsenal: frozenset({"arsenal"}),
            women_lyon: frozenset({"lyon w"}),
        },
        team_categories={
            live_arsenal: frozenset(),
            orphan_arsenal: frozenset(),
            comp_team: frozenset(),
            women_lyon: frozenset({"women"}),
        },
        live_synced_roots=frozenset({live_arsenal}),
        mapped_roots=frozenset({live_arsenal}),
    )

    def _club(name: str | None, *, gender: str = "MEN", country: str = "England") -> OptaClubRating:
        return OptaClubRating(
            contestant_id="c1",
            opta_id=1,
            club_name=name,
            short_name=None,
            full_club_name=None,
            club_code=None,
            gender=gender,  # type: ignore[arg-type]
            country_id=None,
            country_name=country,
            confederation_id=None,
            confederation_name=None,
            league_id=None,
            league_name=None,
            global_rank=1,
            confederation_rank=None,
            league_global_rank=None,
            league_confederation_rank=None,
            current_rating=90.0,
            highest_season_rating=None,
            lowest_season_rating=None,
            season_average_rating=None,
            last_week_rating=None,
            last_week_global_rank=None,
            last_week_confederation_rank=None,
            rank_7d_delta=None,
            rating_7d_delta=None,
            tournaments=(),
            source_url=None,
        )

    # Prefers live-synced root over orphan duplicate
    tid, st = resolve_opta_club_identity(_club("Arsenal"), idx)
    assert (tid, st) == (live_arsenal, "MATCHED")

    # Competition-scoped alias resolves when country name lookup alone wouldn't
    tid_c, st_c = resolve_opta_club_identity(_club("Special FC"), idx, competition_id=comp_id)
    assert (tid_c, st_c) == (comp_team, "MATCHED")

    # Women's cohort strips WFC/W without crossing into MEN
    tid_w, st_w = resolve_opta_club_identity(
        _club("Lyon WFC", gender="WOMEN", country="France"), idx
    )
    assert (tid_w, st_w) == (women_lyon, "MATCHED")
    tid_cross, st_cross = resolve_opta_club_identity(
        _club("Lyon", gender="MEN", country="France"), idx
    )
    assert (tid_cross, st_cross) == (None, "UNMATCHED")


def test_competition_resolution_respects_country_demonym_and_gender() -> None:
    la_liga = uuid4()
    wsl_2 = uuid4()
    comp_idx = _GenderedCompetitionIndex(
        by_native_id={},
        comp_genders={la_liga: "MEN", wsl_2: "WOMEN"},
        by_gender_key_country={
            ("MEN", "la liga", "spain"): (la_liga,),
            ("WOMEN", "wsl 2", "england"): (wsl_2,),
        },
        by_gender_key={
            ("MEN", "la liga"): (la_liga,),
            ("WOMEN", "wsl 2"): (wsl_2,),
        },
        comp_markers={la_liga: frozenset(), wsl_2: frozenset()},
        live_synced_roots=frozenset({la_liga, wsl_2}),
    )
    assert _resolve_competition_by_name(None, "Spanish La Liga", "Spain", "MEN", comp_idx) == (
        la_liga,
        "MATCHED",
    )
    assert _resolve_competition_by_name(None, "English WSL 2", "England", "WOMEN", comp_idx) == (
        wsl_2,
        "MATCHED",
    )
    assert _resolve_competition_by_name(None, "English WSL 2", "England", "MEN", comp_idx) == (
        None,
        "UNMATCHED",
    )
