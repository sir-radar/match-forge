from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.operational_support import SyncCounts
from football.providers.pitchapi import PitchApiFixture


@pytest.mark.parametrize("season_label", [None, "", "  ", "Unknown", " uNkNoWn "])
def test_provider_scoped_fixture_requires_a_known_season(
    tmp_path: Path, season_label: str | None
) -> None:
    connection = MagicMock()
    connection.execute.return_value.fetchone.return_value = None  # no native mapping
    sync = OperationalProviderSync(connection, tmp_path, provider_code="pitchapi")
    sync._record_mapping_decision = MagicMock()  # type: ignore[method-assign]
    snapshot_id = uuid4()
    row = _fixture_observation()

    assert sync._create_provider_scoped_fixture(row, snapshot_id, season_label=season_label) is None

    connection.cursor.assert_not_called()
    sync._record_mapping_decision.assert_called_once()
    decision = sync._record_mapping_decision.call_args.args
    assert decision[2:5] == (None, "REVIEW_REQUIRED", "provider season label unavailable")
    assert decision[5]["reason_code"] == "PROVIDER_SEASON_UNAVAILABLE"
    assert decision[5]["season_label"] == season_label


def test_live_observation_without_season_is_retained_without_creating_fixture(
    tmp_path: Path,
) -> None:
    connection = MagicMock()
    sync = OperationalProviderSync(connection, tmp_path, provider_code="pitchapi")
    sync._load_geographic_scopes = MagicMock()  # type: ignore[method-assign]
    sync._resolve_fixture = MagicMock(return_value=None)  # type: ignore[method-assign]
    sync._record_mapping_decision = MagicMock()  # type: ignore[method-assign]
    sync._store_observation = MagicMock(return_value=True)  # type: ignore[method-assign]
    row = _fixture_observation()
    snapshot_id = uuid4()
    counts = SyncCounts()

    resolved = sync._ingest_observations([row], snapshot_id, counts)

    assert resolved == [(row, None)]
    sync._store_observation.assert_called_once_with(row, snapshot_id, None)
    assert counts.canonical_fixtures_created == 0
    assert counts.unmatched == 1
    assert counts.inserted == 1


def test_known_source_season_does_not_reuse_unknown_provisional_competition(
    tmp_path: Path,
) -> None:
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value.fetchone.side_effect = [
        None,
        ("Unknown", "PROVISIONAL", "Japan"),
    ]
    connection.execute.return_value.fetchone.return_value = None  # no native mapping
    sync = OperationalProviderSync(connection, tmp_path, provider_code="pitchapi")
    sync._record_mapping_decision = MagicMock()  # type: ignore[method-assign]
    sync._load_geographic_scopes = MagicMock()  # type: ignore[method-assign]

    assert (
        sync._create_provider_scoped_fixture(_fixture_observation(), uuid4(), season_label="2026")
        is None
    )

    sync._load_geographic_scopes.assert_not_called()
    assert connection.cursor.return_value.__enter__.return_value.execute.call_count == 2
    decision = sync._record_mapping_decision.call_args.args
    assert decision[3:5] == (
        "REVIEW_REQUIRED",
        "provisional competition season conflicts with the source season",
    )
    assert decision[5]["reason_code"] == "PROVISIONAL_COMPETITION_SEASON_CONFLICT"


def _fixture_observation() -> PitchApiFixture:
    return PitchApiFixture(
        provider_match_id="m_ABC123",
        provider_competition_id="l_ABC123",
        provider_home_team_id="t_HOME01",
        provider_away_team_id="t_AWAY01",
        home_team_name="Home",
        away_team_name="Away",
        kickoff_at=datetime(2026, 10, 21, 12, tzinfo=UTC),
        status="SCHEDULED",
        provider_status="scheduled",
        home_score=None,
        away_score=None,
        minute=None,
        added_time=None,
        period=None,
        source_updated_at=None,
        observed_at=datetime(2026, 10, 21, 11, tzinfo=UTC),
        provider_competition_name="League",
    )


def test_infer_competition_geography_for_soccerway() -> None:
    from football.product.competition_geography import infer_competition_geography

    assert infer_competition_geography("soccerway", "ENGLAND: Championship") == "England"
    assert (
        infer_competition_geography("soccerway", "WORLD: Friendly International Women")
        == "International"
    )
    assert infer_competition_geography("soccerway", "ASIA: AFC Champions League 2") == "Asia"
    assert (
        infer_competition_geography("soccerway", "CZECH REPUBLIC: First League") == "Czech Republic"
    )
    assert infer_competition_geography("fotmob", "ENGLAND: Championship") == "England"
    assert infer_competition_geography("soccerway", "Playoffs: Final") is None


def test_provisional_listing_season_label_infers_only_for_unmapped_competitions(
    tmp_path: Path,
) -> None:
    connection = MagicMock()
    connection.execute.return_value.fetchall.return_value = []
    connection.execute.return_value.fetchone.return_value = None
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", season_calendar_inference=True
    )
    row = _fixture_observation()
    assert sync._season_with_source(row, None) == ("2026/2027", "PROVISIONAL_LISTING_CALENDAR")

    connection.execute.return_value.fetchall.return_value = [("VERIFIED", "2026")]
    assert sync._provisional_listing_season_label(row) is None


def test_verified_mapped_competition_without_dated_season_uses_competition_label(
    tmp_path: Path,
) -> None:
    competition_id = uuid4()
    connection = MagicMock()
    connection.execute.return_value.fetchall.side_effect = [
        [(competition_id, "2026")],  # mapped VERIFIED competition
        [],  # no dated football.seasons row
        [],  # _verified_fixture_near -> no nearby verified fixture
    ]
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", season_calendar_inference=True
    )
    row = _fixture_observation()
    assert sync._season_with_source(row, None) == ("2026", "VERIFIED_COMPETITION_CALENDAR")


def test_nearby_verified_fixture_does_not_record_season_unavailable(
    tmp_path: Path,
) -> None:
    competition_id = uuid4()
    connection = MagicMock()
    sync = OperationalProviderSync(
        connection, tmp_path, provider_code="soccerway", season_calendar_inference=True
    )
    sync._season_with_source = MagicMock(return_value=(None, "PROVIDER"))  # type: ignore[method-assign]
    sync._verified_fixture_near = MagicMock(return_value=True)  # type: ignore[method-assign]
    sync._record_mapping_decision = MagicMock()  # type: ignore[method-assign]
    connection.execute.return_value.fetchone.side_effect = [
        None,  # existing_mapping in _create_provider_scoped_fixture
        None,  # existing decision in _has_nearby_verified_mapped_fixture
    ]
    connection.execute.return_value.fetchall.return_value = [(competition_id,)]

    assert sync._create_provider_scoped_fixture(_fixture_observation(), uuid4()) is None

    decision = sync._record_mapping_decision.call_args.args
    assert decision[3:5] == (
        "REVIEW_REQUIRED",
        "nearby verified fixture requires identity reconciliation",
    )
    assert decision[5]["reason_code"] == "NEARBY_VERIFIED_FIXTURE_EXISTS"


def test_competition_and_team_names_match_boundaries() -> None:
    from football.identity.names import team_names_match
    from football.product.competition_identity import competition_names_match

    national = "ENGLAND: National League"
    assert competition_names_match(national, "National League", scope_prefixed=True)
    assert not competition_names_match(national, "National League")
    assert competition_names_match("LaLiga", "La Liga")
    assert competition_names_match("J League 2", "J2 League")
    assert not competition_names_match("Premier League", "Premier League U21")
    assert not competition_names_match("Serie A", "Serie A Women")
    assert team_names_match("Real Madrid", "Real Madrid CF", frozenset())
    assert team_names_match("Man Utd", "Manchester United", frozenset({"man united"}))
    assert not team_names_match("Arsenal U19", "Arsenal", frozenset({"arsenal u19"}))
    assert not team_names_match("Arsenal W", "Arsenal", frozenset({"arsenal w"}))


def test_reconcile_exact_fixture_uses_trusted_competition_id(tmp_path: Path) -> None:
    competition_id = uuid4()
    fixture_id = uuid4()
    home_id = uuid4()
    away_id = uuid4()
    snapshot_id = uuid4()

    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [
        (
            fixture_id,
            competition_id,
            home_id,
            away_id,
            "UEFA Champions League",
            "Arsenal",
            "Real Madrid",
            "SCHEDULED",
            None,
            None,
            None,
        )
    ]
    connection.execute.return_value.fetchall.side_effect = [
        [],  # _team_aliases_for_candidates
    ]
    sync = OperationalProviderSync(connection, tmp_path, provider_code="soccerway")
    sync._trusted_competitions_for_row = MagicMock(  # type: ignore[method-assign]
        return_value={competition_id}
    )
    sync._trusted_teams_for_row = MagicMock(return_value={})  # type: ignore[method-assign]
    identity = MagicMock()
    identity.teams.side_effect = lambda ids: {team: team for team in ids}
    identity.competitions.side_effect = lambda ids: {item: item for item in ids}
    sync._identity = MagicMock(return_value=identity)  # type: ignore[method-assign]
    sync._candidate_mapping_conflict = MagicMock(return_value=None)  # type: ignore[method-assign]
    sync._fixture_parent = MagicMock(return_value=fixture_id)  # type: ignore[method-assign]
    sync._record_mapping_decision = MagicMock()  # type: ignore[method-assign]

    row = replace(
        _fixture_observation(),
        home_team_name="Arsenal",
        away_team_name="Real Madrid",
        provider_competition_name="EUROPE: Champions League - League phase",
    )
    assert sync._reconcile_exact_fixture(row, snapshot_id) is None
    decision = sync._record_mapping_decision.call_args.args
    assert decision[2:5] == (
        fixture_id,
        "REVIEW_REQUIRED",
        "explicit cross-provider evidence required",
    )
    assert decision[5]["exact_candidates"] == [str(fixture_id)]


def test_soccerway_geography_synonyms_and_team_country_tags() -> None:
    from football.product.competition_geography import infer_competition_geography
    from football.product.domain import normalize_team_name

    assert (
        infer_competition_geography("soccerway", "ANTIGUA & BARBUDA: ABFA Premier League")
        == "Antigua and Barbuda"
    )
    assert infer_competition_geography("soccerway", "NORTH MACEDONIA: 1. MFL") == "North Macedonia"
    assert infer_competition_geography("soccerway", "CZECHIA: 1. Liga") == "Czech Republic"
    assert normalize_team_name("Al Sadd (Qat)") == "al sadd"
    assert normalize_team_name("Al Ittihad (Sau)") == "al ittihad"
    assert normalize_team_name("Arsenal (W)") == "arsenal w"
    assert normalize_team_name("Sheffield Utd (U21)") == "sheffield united u21"


def test_collapse_duplicate_candidates_returns_active_representative(tmp_path: Path) -> None:
    from unittest.mock import MagicMock
    from uuid import uuid4

    from football.product.operational_provider_sync import OperationalProviderSync

    rep = uuid4()
    dup = uuid4()
    connection = MagicMock()
    connection.execute.return_value.fetchall.return_value = [(dup, rep), (rep, rep)]
    sync = OperationalProviderSync(connection, tmp_path, provider_code="soccerway")
    candidates = [(dup,), (rep,)]
    collapsed = sync._collapse_duplicate_candidates(candidates)
    assert collapsed == [(rep,)]
