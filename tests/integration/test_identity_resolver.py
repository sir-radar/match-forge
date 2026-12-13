"""The shared identity resolver against PostgreSQL: lookups, precedence and merges."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.identity.audit import read_database, report
from football.identity.decisions import Basis, Outcome
from football.identity.resolver import IdentityResolver
from football.product.derived_standings import calculate_standings
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.schedule_corroboration import _trusted_teams
from football.product.sync_identity import ProductIdentityMixin
from football.product.sync_support import FALLBACK_PROVIDER_CODE
from psycopg.types.json import Jsonb

PROVIDER = UUID(int=7100)
SNAPSHOT = UUID(int=7101)
SS_LAZIO, LAZIO, LAZIO_FDORG, ROMA = (UUID(int=n) for n in range(7200, 7204))
SERIE_A, SERIE_A_COPY, OTHER = UUID(int=7300), UUID(int=7301), UUID(int=7302)
SEASON, SEASON_COPY = UUID(int=7400), UUID(int=7401)
NOW = datetime(2030, 1, 1, tzinfo=UTC)


@pytest.fixture
def connection() -> Iterator[psycopg.Connection[Any]]:
    with (
        psycopg.connect(os.environ["DATABASE_URL"]) as conn,
        conn.transaction(force_rollback=True),
    ):
        _seed(conn)
        yield conn


def _seed(c: psycopg.Connection[Any]) -> None:
    c.execute(
        "INSERT INTO football.providers (id,code,name,source_type) "
        "VALUES (%s,'identity_test','Identity test','http_api')",
        (PROVIDER,),
    )
    c.execute(
        """INSERT INTO football.source_snapshots (id,provider_id,source_identity,source_revision,
               acquired_at,manifest_path,manifest_sha256,status)
           VALUES (%s,%s,'identity-test','v1',%s,'tests/identity.json',%s,'validated')""",
        (SNAPSHOT, PROVIDER, NOW - timedelta(days=30), "e" * 64),
    )
    for team, name in (
        (SS_LAZIO, "SS Lazio"),
        (LAZIO, "Lazio"),
        (LAZIO_FDORG, "SS Lazio"),
        (ROMA, "AS Roma"),
    ):
        c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
        c.execute(
            "INSERT INTO football.product_teams (team_id,name,country,updated_at) "
            "VALUES (%s,%s,'Italy',clock_timestamp())",
            (team, name),
        )
    for competition, status in (
        (SERIE_A, "VERIFIED"),
        (SERIE_A_COPY, "PROVISIONAL"),
        (OTHER, "VERIFIED"),
    ):
        c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (competition,))
        c.execute(
            """INSERT INTO football.product_competitions
               (competition_id,name,country,continent,competition_type,season_label,
                availability_status,source_roles,updated_at,metadata_status)
               VALUES (%s,'Serie A','Italy','Europe','LEAGUE','2030','NOT_ENOUGH_HISTORY','{}',
                       clock_timestamp(),%s)""",
            (competition, status),
        )
    c.execute(
        "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s),(%s,%s)",
        (SEASON, SERIE_A, SEASON_COPY, SERIE_A),
    )


def _team_mapping(c: psycopg.Connection[Any], team: UUID, native: str, method: str) -> UUID:
    row = c.execute(
        """INSERT INTO football.team_provider_mappings (team_id,provider_id,provider_team_id,
               first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
           VALUES (%s,%s,%s,%s,%s,%s,1,%s) RETURNING id""",
        (team, PROVIDER, native, NOW, NOW, method, SNAPSHOT),
    ).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def _admit(c: psycopg.Connection[Any], kind: str, mapping: UUID, canonical: UUID) -> None:
    """Admit a mapping with validated source evidence, as identity admission does."""
    resource = c.execute(
        """INSERT INTO football.source_resources (source_snapshot_id,provider_path,sha256,
               size_bytes,media_type,parse_status,validation_status,acquired_at)
           VALUES (%s,%s,%s,5,'application/json','parsed','valid',%s) RETURNING id""",
        (SNAPSHOT, f"{kind}-{mapping}.json", "a" * 64, NOW),
    ).fetchone()
    assert resource is not None
    c.execute(
        """INSERT INTO football.product_identity_admissions (entity_type,mapping_id,canonical_id,
               provider_code,provider_entity_id,disposition,reason,source_snapshot_id,
               source_observed_at,evidence,evidence_sha256)
           VALUES (%s,%s,%s,'identity_test','native','CROSSWALK','test',%s,%s,%s,%s)""",
        (
            kind, mapping, canonical, SNAPSHOT, NOW,
            Jsonb({"source_resource_id": str(resource[0]), "sha256": "a" * 64,
                   "provider_entity_id": "native"}), "b" * 64,
        ),
    )  # fmt: skip


def _competition_mapping(
    c: psycopg.Connection[Any], competition: UUID, native: str, scope: str
) -> UUID:
    row = c.execute(
        """INSERT INTO football.competition_provider_mappings (competition_id,provider_id,
               provider_competition_id,provider_competition_scope,first_seen_at,last_seen_at,
               mapping_method,mapping_confidence,source_snapshot_id)
           VALUES (%s,%s,%s,%s,%s,%s,'deterministic',1,%s) RETURNING id""",
        (competition, PROVIDER, native, scope, NOW, NOW, SNAPSHOT),
    ).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def _merge(
    c: psycopg.Connection[Any],
    survivor: UUID,
    absorbed: UUID,
    reverses: UUID | None = None,
) -> UUID:
    row = c.execute(
        """INSERT INTO football.product_team_merge_decisions
               (disposition,survivor_team_id,absorbed_team_id,evidence,evidence_sha256,
                approval_reference,reverses_decision_id)
           VALUES (%s,%s,%s,%s,%s,'test',%s) RETURNING decision_id""",
        (
            "REVERSED" if reverses else "MERGED",
            survivor,
            absorbed,
            Jsonb({"contract": "ProductTeamMergeV1", "gate": {"passed": True}, "thresholds": {}}),
            "b" * 64,
            reverses,
        ),
    ).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def test_provider_team_ranks_mapping_then_alias_then_origin_through_merges(
    connection: psycopg.Connection[Any],
) -> None:
    _team_mapping(connection, LAZIO, "487", "deterministic")
    _team_mapping(connection, SS_LAZIO, "8543", "manual")
    connection.execute(
        "INSERT INTO football.product_team_aliases (provider_code,provider_team_id,"
        "normalized_name,team_id) VALUES ('identity_test','alias-only','lazio',%s)",
        (LAZIO,),
    )
    resolver = IdentityResolver(connection)
    automatic = resolver.provider_team("identity_test", "487")
    assert (automatic.outcome, automatic.basis, automatic.canonical_id) == (
        Outcome.RESOLVED,
        Basis.PROVIDER_MAPPING,
        LAZIO,
    )
    operator = resolver.provider_team("identity_test", "8543")
    assert (operator.outcome, operator.basis) == (Outcome.CONFIRMED, Basis.ADMIN_DECISION)
    assert not operator.automatic
    alias = resolver.provider_team("identity_test", "alias-only")
    assert (alias.basis, alias.canonical_id) == (Basis.PROVIDER_ALIAS, LAZIO)
    origin = resolver.provider_team("identity_test", "new", origin_id=ROMA)
    assert (origin.basis, origin.canonical_id) == (Basis.PROVIDER_ORIGIN, ROMA)
    assert resolver.provider_team("identity_test", "unknown").outcome is Outcome.NO_MATCH

    _merge(connection, SS_LAZIO, LAZIO)
    later = IdentityResolver(connection)
    assert later.provider_team("identity_test", "487").canonical_id == SS_LAZIO
    assert later.provider_team("identity_test", "alias-only").canonical_id == SS_LAZIO
    # Before the merge was decided, the provider's ID still meant the absorbed team.
    before = later.provider_team("identity_test", "487", at=datetime(2020, 1, 1, tzinfo=UTC))
    assert before.canonical_id == LAZIO
    assert later.teams([LAZIO, ROMA]) == {LAZIO: SS_LAZIO, ROMA: ROMA}


def test_fallback_provider_team_follows_merges_like_every_other_provider(
    connection: psycopg.Connection[Any],
) -> None:
    """Regression: football-data.org read its alias without the merge in force."""
    connection.execute(
        "INSERT INTO football.product_team_aliases (provider_code,provider_team_id,"
        "normalized_name,team_id) VALUES (%s,'110','ss lazio',%s)",
        (FALLBACK_PROVIDER_CODE, LAZIO_FDORG),
    )
    _merge(connection, SS_LAZIO, LAZIO_FDORG)
    sync = ProductIdentityMixin.__new__(ProductIdentityMixin)
    sync.connection = connection
    team = sync._fallback_team_id(
        {"id": 110, "name": "SS Lazio"}, SNAPSHOT, NOW + timedelta(days=1)
    )
    assert team == SS_LAZIO


def test_competitions_resolve_through_redirects_and_conflicting_mappings_resolve_to_nothing(
    connection: psycopg.Connection[Any],
) -> None:
    connection.execute(
        "SELECT football.record_competition_redirect(%s,%s,'crosswalk_successor_v1',%s,%s)",
        (SERIE_A_COPY, SERIE_A, Jsonb({"test": True}), "c" * 64),
    )
    _competition_mapping(connection, SERIE_A_COPY, "135", "")
    resolver = IdentityResolver(connection)
    found = resolver.provider_competition("identity_test", "135")
    assert (found.outcome, found.canonical_id) == (Outcome.RESOLVED, SERIE_A)
    assert resolver.competitions([SERIE_A_COPY, OTHER]) == {SERIE_A_COPY: SERIE_A, OTHER: OTHER}
    # One native ID scoped to two real competitions, read without a scope.
    _competition_mapping(connection, SERIE_A, "147", "serie c group a")
    _competition_mapping(connection, OTHER, "147", "serie c group b")
    assert resolver.provider_competition("identity_test", "147").outcome is Outcome.CONFLICTING
    scoped = resolver.provider_competition("identity_test", "147", scope="serie c group b")
    assert scoped.canonical_id == OTHER


def test_seasons_stay_apart_from_their_competition(connection: psycopg.Connection[Any]) -> None:
    connection.execute(
        """INSERT INTO football.season_redirects (source_season_id,target_season_id,
               competition_root,season_key,policy_version,evidence)
           VALUES (%s,%s,%s,'2030','test','{}')""",
        (SEASON_COPY, SEASON, SERIE_A),
    )
    resolver = IdentityResolver(connection)
    assert resolver.seasons([SEASON_COPY, SEASON]) == {SEASON_COPY: SEASON, SEASON: SEASON}
    assert resolver.competition(SERIE_A) == SERIE_A


def test_audit_runs_read_only_on_the_schema(connection: psycopg.Connection[Any]) -> None:
    rows, columns = read_database(connection)
    result = report(rows, columns)
    assert result["totals"]["team_records"] >= 4
    assert {"team_duplicates", "competition_duplicates"} <= result.keys()


def _fixture(
    c: psycopg.Connection[Any], number: int, home: UUID, away: UUID, kickoff: datetime
) -> UUID:
    fixture = UUID(int=7500 + number)
    c.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (fixture, SERIE_A, SEASON),
    )
    c.execute(
        """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
               away_team_id,kickoff_at,status,result_score_basis,forecast_availability,
               updated_at,identity_status)
           VALUES (%s,%s,%s,%s,%s,'SCHEDULED','UNKNOWN','NOT_ENOUGH_HISTORY',%s,'VERIFIED')""",
        (fixture, SERIE_A, home, away, kickoff, kickoff),
    )
    return fixture


def test_ingestion_stores_the_mapped_team_and_compares_the_merged_one(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    """A new row keeps the mapped team (a reversed merge restores it); comparisons with
    stored fixtures, which read merges, use the team it now is."""
    mapping = _team_mapping(connection, LAZIO, "487", "deterministic")
    _admit(connection, "team", mapping, LAZIO)
    _merge(connection, SS_LAZIO, LAZIO)
    sync = OperationalProviderSync(connection, tmp_path, provider_code="identity_test")
    assert sync._mapped_or_scoped_team("487") == LAZIO
    assert sync._canonical_or_scoped_team("487") == SS_LAZIO
    binding = IdentityResolver(connection).provider_team_bindings("identity_test", ["487"])["487"]
    assert (binding.effective_team_id, binding.canonical_id, binding.full) == (
        LAZIO,
        SS_LAZIO,
        True,
    )
    unknown = sync._canonical_or_scoped_team("999")
    assert unknown == sync._provider_scoped_identity("team_provider_mappings", "999")


def test_competition_bindings_keep_scopes_and_redirects_apart(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    connection.execute(
        "SELECT football.record_competition_redirect(%s,%s,'crosswalk_successor_v1',%s,%s)",
        (SERIE_A_COPY, SERIE_A, Jsonb({"test": True}), "c" * 64),
    )
    group_a = _competition_mapping(connection, SERIE_A_COPY, "147", "serie c group a")
    _admit(connection, "competition", group_a, SERIE_A_COPY)
    _competition_mapping(connection, OTHER, "147", "serie c group b")
    resolver = IdentityResolver(connection)
    scoped = resolver.provider_competition_bindings("identity_test", "147", scope="serie c group a")
    assert [(b.competition_id, b.canonical_id, b.full) for b in scoped] == [
        (SERIE_A_COPY, SERIE_A, True)
    ]
    assert len(resolver.provider_competition_bindings("identity_test", "147")) == 2


def test_a_competition_name_binds_only_when_the_rows_teams_play_in_it(
    connection: psycopg.Connection[Any], tmp_path: Path
) -> None:
    """Regression: one club's name or a shared kickoff time corroborated a name match."""
    kickoff = NOW + timedelta(days=3)
    _fixture(connection, 1, SS_LAZIO, ROMA, kickoff)
    sync = OperationalProviderSync(connection, tmp_path, provider_code="identity_test")

    def row(home: str, away: str, home_id: str = "h", away_id: str = "a") -> Any:
        return type(
            "Row",
            (),
            {
                "home_team_name": home,
                "away_team_name": away,
                "provider_home_team_id": home_id,
                "provider_away_team_id": away_id,
                "kickoff_at": kickoff,
            },
        )()

    assert not sync._competition_corroborated(row("Unknown FC", "Other FC"), SERIE_A)
    assert not sync._competition_corroborated(row("SS Lazio", "Other FC"), SERIE_A)
    assert sync._competition_corroborated(row("SS Lazio", "AS Roma"), SERIE_A)
    mapping = _team_mapping(connection, SS_LAZIO, "lazio-native", "deterministic")
    _admit(connection, "team", mapping, SS_LAZIO)
    assert sync._competition_corroborated(
        row("Lazio Roma", "Other FC", home_id="lazio-native"), SERIE_A
    )


def test_a_team_is_known_by_every_name_of_every_identity_merged_into_it(
    connection: psycopg.Connection[Any],
) -> None:
    connection.execute(
        "INSERT INTO football.product_team_aliases (provider_code,provider_team_id,"
        "normalized_name,team_id) VALUES ('identity_test','x','lazio roma',%s)",
        (LAZIO,),
    )
    merge = _merge(connection, SS_LAZIO, LAZIO)
    names = IdentityResolver(connection).team_names([SS_LAZIO, LAZIO, ROMA])
    # The survivor and the absorbed team share one name set; Roma stays apart.
    assert names[SS_LAZIO] == names[LAZIO] == {"ss lazio", "lazio", "lazio roma"}
    assert names[ROMA] == {"as roma"}
    _merge(connection, SS_LAZIO, LAZIO, reverses=merge)
    reversed_ = IdentityResolver(connection).team_names([SS_LAZIO, LAZIO])
    assert (reversed_[SS_LAZIO], reversed_[LAZIO]) == ({"ss lazio"}, {"lazio", "lazio roma"})


def test_derived_standings_count_a_merged_away_teams_results_for_its_team(
    connection: psycopg.Connection[Any],
) -> None:
    for number, (home, away, goals) in enumerate(
        ((LAZIO, ROMA, (2, 0)), (ROMA, SS_LAZIO, (1, 1))), start=1
    ):
        fixture = _fixture(connection, number, home, away, NOW - timedelta(days=number))
        connection.execute(
            """INSERT INTO football.product_match_history_decisions
               (fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,
                home_goals,away_goals,source_provider_code,source_snapshot_id,
                source_kickoff_precision,eligible,reason,source_known_at)
               SELECT fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,%s,%s,
                      'identity_test',%s,'EXACT',true,'test result',
                      statement_timestamp() - interval '1 day'
               FROM football.product_fixtures WHERE fixture_id=%s""",
            (*goals, SNAPSHOT, fixture),
        )

    def table() -> dict[UUID, int]:
        return dict(
            connection.execute(
                "SELECT team_id, points FROM football.product_standings WHERE competition_id=%s",
                (SERIE_A,),
            ).fetchall()
        )

    merge = _merge(connection, SS_LAZIO, LAZIO)
    assert calculate_standings(connection, SERIE_A, SEASON, NOW) == 2
    assert table() == {SS_LAZIO: 4, ROMA: 1}
    # Reversed, each result returns to the team it was played under; none is lost.
    _merge(connection, SS_LAZIO, LAZIO, reverses=merge)
    assert calculate_standings(connection, SERIE_A, SEASON, NOW) == 3
    assert table() == {LAZIO: 3, SS_LAZIO: 1, ROMA: 1}


def test_schedule_corroboration_compares_trusted_teams_as_they_are_now(
    connection: psycopg.Connection[Any],
) -> None:
    """Regression: a trusted mapping to a merged-away team never matched its fixtures."""
    mapping = _team_mapping(connection, LAZIO, "487", "deterministic")
    _admit(connection, "team", mapping, LAZIO)
    _merge(connection, SS_LAZIO, LAZIO)

    class InTransaction:
        """The test's connection, whose rolled-back transaction a commit must not end."""

        execute = connection.execute

        def commit(self) -> None:
            pass

    sync = type("Sync", (), {"connection": InTransaction(), "provider_code": "identity_test"})()
    observed = [type("Observed", (), {"home": "487", "away": "unknown"})()]
    assert _trusted_teams(sync, observed) == {"487": SS_LAZIO}
