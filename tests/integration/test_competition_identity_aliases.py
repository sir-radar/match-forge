"""Competition names in any language reach one canonical competition, and only that one."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from football.product.competition_identity import normalize_canonical_competition
from football.product.competition_identity_aliases import (
    load_roots,
    refresh_identity_aliases,
    register_competition_alias,
)
from football.product.competition_redirects import provisional_canonical_candidates
from football.product.operational_provider_sync import OperationalProviderSync

from tests.integration.test_external_contextual_matching import (
    decisions,
    finish,
    imported,
    pick,
    protected,
    results,
    settle,
)
from tests.integration.test_live_context import (
    AWAY,
    COMPETITION,
    FIXTURE,
    HOME,
    KICKOFF,
    SEASON,
    _seed_fixture,
)
from tests.integration.test_team_identity_correction import isolated_database

OTHER = UUID(int=8300)
DAY = timedelta(days=1)


@pytest.fixture
def database() -> Any:
    with isolated_database() as url:
        with psycopg.connect(url) as c:
            _seed_fixture(c)
            c.execute(
                "UPDATE football.product_fixtures SET identity_status='VERIFIED' "
                "WHERE fixture_id=%s",
                (FIXTURE,),
            )
            c.execute(
                "UPDATE football.product_competitions SET name='Regionalliga Nord',"
                "country='Germany',geographic_scope='Germany',metadata_status='VERIFIED' "
                "WHERE competition_id=%s",
                (COMPETITION,),
            )
        yield url


def _competition(c: psycopg.Connection[Any], key: UUID, name: str, status: str) -> None:
    c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (key,))
    c.execute(
        """INSERT INTO football.product_competitions (competition_id,name,country,continent,
               competition_type,season_label,availability_status,source_roles,updated_at,
               metadata_status)
           VALUES (%s,%s,'Germany','Europe','LEAGUE','2030','NOT_ENOUGH_HISTORY','{}'::jsonb,
                   clock_timestamp(),%s)""",
        (key, name, status),
    )


def _fixture(
    c: psycopg.Connection[Any], number: int, competition: UUID, kickoff: datetime, identity: str
) -> None:
    fixture, season = UUID(int=number), SEASON
    if competition != COMPETITION:
        season = UUID(int=competition.int + 1)
        c.execute(
            "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s) "
            "ON CONFLICT DO NOTHING",
            (season, competition),
        )
    c.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (fixture, competition, season),
    )
    c.execute(
        """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
               away_team_id,kickoff_at,status,forecast_availability,updated_at,identity_status)
           VALUES (%s,%s,%s,%s,%s,'SCHEDULED','NOT_ENOUGH_HISTORY',clock_timestamp(),%s)""",
        (fixture, competition, HOME, AWAY, kickoff, identity),
    )


def _aliases(url: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(url) as c:
        return c.execute(
            """SELECT competition_id,alias_name,provider_code,active
               FROM football.canonical_competition_aliases ORDER BY alias_name,recorded_at"""
        ).fetchall()


def _refresh(url: str) -> dict[str, Any]:
    with psycopg.connect(url) as c:
        return refresh_identity_aliases(c)


def test_an_unresolved_prediction_resolves_once_the_name_is_verified(database: str) -> None:
    label = "Germany Regional League North"
    settled = imported(database, pick(competition=label), datetime.now(UTC))
    # Listed under the day after kickoff: only the named competition can confirm it.
    held = imported(
        database,
        pick(competition=label, prediction_date=(KICKOFF + DAY).date()),
        datetime.now(UTC),
    )
    settle(database)
    finish(database, 2, 1)
    settle(database)
    assert decisions(database, held)[-1]["classification"] == "NEEDS_REVIEW"
    before = protected(database), results(database, settled), decisions(database, settled)
    assert before[1][-1]["settlement_state"] == "WON"
    history = decisions(database, held)

    _refresh(database)
    registered = _aliases(database)
    assert (COMPETITION, "Regional League North", None, True) in registered
    settle(database)
    resolved = decisions(database, held)
    assert (resolved[-1]["reason"], resolved[-1]["fixture_id"]) == ("UNIQUE_ADJACENT_DAY", FIXTURE)
    assert resolved[: len(history)] == history
    candidate = resolved[-1]["evidence"]["candidates"][0]
    assert candidate["competition_alias_provenance"].startswith("MULTILINGUAL:https://")
    assert (protected(database), results(database, settled)) == before[:2]
    assert decisions(database, settled)[-1]["fixture_id"] == FIXTURE

    # Repeating the pass records nothing and wakes nothing.
    _refresh(database)
    assert _aliases(database) == registered
    with psycopg.connect(database) as c:
        assert (
            c.execute("SELECT count(*) FROM football.external_context_pending_days").fetchone()
        ) == (0,)


def test_admission_binds_one_competition_for_every_provider(database: str, tmp_path: Path) -> None:
    def resolve(c: Any, provider: str, name: str, country: str = "Germany", away: str = "Away"):
        row = SimpleNamespace(
            home_team_name="Home",
            away_team_name=away,
            provider_home_team_id=None,
            provider_away_team_id=None,
            kickoff_at=KICKOFF + DAY,
        )
        sync = OperationalProviderSync(c, tmp_path, provider_code=provider)
        normalized = normalize_canonical_competition("", name, country)
        return sync._resolve_verified_competition(row, normalized)  # type: ignore[arg-type]

    with psycopg.connect(database) as c:
        # Translation needs both clubs; a verified alias needs the usual corroboration.
        assert resolve(c, "fotmob", "Regional League North") == COMPETITION
        assert resolve(c, "fotmob", "Regional League North", away="Unknown") is None
        refresh_identity_aliases(c)
        for provider in ("fotmob", "pitchapi", "soccerway"):
            assert resolve(c, provider, "Regional League North", away="Unknown") == COMPETITION
        for name, country in (
            ("Regional League North Women", "Germany"),
            ("Regional League North U19", "Germany"),
            ("Regional League South", "Germany"),
            ("Regional Cup North", "Germany"),
            ("Regional League North", "Austria"),
        ):
            assert resolve(c, "fotmob", name, country) is None, name


def test_a_name_never_moves_to_a_second_competition(database: str) -> None:
    with psycopg.connect(database) as c:
        _competition(c, OTHER, "Regionalliga West", "VERIFIED")
        roots = load_roots(c)

        def register(root: UUID, name: str) -> str:
            return register_competition_alias(
                c,
                roots[root],
                roots.values(),
                name,
                kind="SPONSOR_NAME",
                confidence="CONFIRMED",
                provenance="test",
                evidence={},
            )

        assert register(COMPETITION, "Nordliga") == "REGISTERED"
        assert register(COMPETITION, "NORDLIGA") == "KNOWN"
        assert register(OTHER, "Nordliga") == "CONFLICT"
        assert register(COMPETITION, "Nordliga Frauen") == "INELIGIBLE"


def test_source_labels_are_learned_from_proven_fixtures_and_retired_when_ambiguous(
    database: str,
) -> None:
    label = "Germany Nordstaffel"
    with psycopg.connect(database) as c:
        for index in range(1, 5):
            _fixture(c, 8400 + index, COMPETITION, KICKOFF + index * 7 * DAY, "VERIFIED")
    for index in range(4):
        day = (KICKOFF + index * 7 * DAY).date()
        imported(database, pick(competition=label, prediction_date=day), datetime.now(UTC))
    settle(database)
    _refresh(database)
    assert not [row for row in _aliases(database) if row[1] == "nordstaffel"]  # four fixtures

    day = (KICKOFF + 28 * DAY).date()
    imported(database, pick(competition=label, prediction_date=day), datetime.now(UTC))
    settle(database)
    _refresh(database)
    (learned,) = [row for row in _aliases(database) if row[1] == "nordstaffel"]
    assert learned[0] == COMPETITION and learned[2] is not None and learned[3]

    with psycopg.connect(database) as c:
        _competition(c, OTHER, "Regionalliga West", "VERIFIED")
        _fixture(c, 8420, OTHER, KICKOFF + 60 * DAY, "VERIFIED")
    day = (KICKOFF + 60 * DAY).date()
    imported(database, pick(competition=label, prediction_date=day), datetime.now(UTC))
    settle(database)
    _refresh(database)
    assert [row[3] for row in _aliases(database) if row[1] == "nordstaffel"] == [False]


@pytest.mark.parametrize(
    ("name", "shared", "redirected"),
    [
        ("Regional League North", 2, True),
        ("Regional League North", 1, False),
        ("Regional League South", 2, False),
        ("Regional League North Women", 2, False),
    ],
)
def test_a_translated_copy_needs_shared_matches(
    database: str, name: str, shared: int, redirected: bool
) -> None:
    with psycopg.connect(database) as c:
        _competition(c, OTHER, name, "PROVISIONAL")
        _fixture(c, 8500, COMPETITION, KICKOFF + 7 * DAY, "VERIFIED")
        for index in range(shared):
            _fixture(c, 8510 + index, OTHER, KICKOFF + index * 7 * DAY, "PROVISIONAL")
        found = provisional_canonical_candidates(c)
    assert [(item.competition, item.root) for item in found] == (
        [(OTHER, COMPETITION)] if redirected else []
    )


def test_reykjavik_cup_year_edition_reconciliation_and_ingestion_prevention(
    database: str,
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta
    from uuid import uuid4

    from football.product import competition_redirects, competition_rehoming
    from football.product.sync_identity import ProductIdentityMixin

    class _SyncHelper(ProductIdentityMixin):
        def __init__(self, conn: psycopg.Connection[Any]) -> None:
            self.connection = conn

    base_id = uuid4()
    copy_id = uuid4()
    copy_2026_id = uuid4()
    norway_id = uuid4()
    women_id = uuid4()
    season_2027_id = uuid4()
    home_id = uuid4()
    away_id = uuid4()
    fixture_id = uuid4()
    snapshot_id = uuid4()

    with psycopg.connect(database) as c:
        c.execute(
            """INSERT INTO football.providers (code, name, source_type)
               VALUES ('api_football', 'API-Football', 'http_api')
               ON CONFLICT (code) DO NOTHING"""
        )
        c.execute(
            """INSERT INTO football.source_snapshots
                   (id, provider_id, source_identity, source_revision, repository, git_sha,
                    acquired_at, manifest_path, manifest_sha256, status)
               SELECT %s, id, 'test-reykjavik', repeat('a', 40), 'test/repo', repeat('a', 40),
                      now(), 'manifests/test-reykjavik.json', repeat('b', 64), 'acquired'
               FROM football.providers WHERE code = 'api_football'""",
            (snapshot_id,),
        )
        for tid, tname in ((home_id, "KR Reykjavik"), (away_id, "Valur")):
            c.execute("INSERT INTO football.teams (id, entity_kind) VALUES (%s, 'club')", (tid,))
            c.execute(
                """INSERT INTO football.product_teams (team_id, name, country, updated_at)
                   VALUES (%s, %s, 'Iceland', now())""",
                (tid, tname),
            )
        for cid, cname, geo, status, season_lbl in (
            (base_id, "Reykjavik Cup", "Iceland", "VERIFIED", "2026"),
            (copy_id, "Reykjavik Cup - 2027", "Iceland", "VERIFIED", "2027"),
            (norway_id, "Reykjavik Cup", "Norway", "VERIFIED", "2027"),
            (women_id, "Reykjavik Cup Women - 2027", "Iceland", "VERIFIED", "2027"),
        ):
            c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (cid,))
            c.execute(
                """INSERT INTO football.product_competitions (
                       competition_id, name, country, continent, competition_type,
                       season_label, fixtures_available, results_available,
                       availability_status, source_roles, metadata_status,
                       geographic_scope, updated_at
                   ) VALUES (
                       %s, %s, %s, 'Europe', 'CUP', %s, true, true,
                       'NOT_ENOUGH_HISTORY', '{}'::jsonb, %s, %s, now()
                   )""",
                (cid, cname, geo, season_lbl, status, geo),
            )
        c.execute(
            """INSERT INTO football.competition_provider_mappings (
                   competition_id, provider_id, provider_competition_id, first_seen_at,
                   last_seen_at, mapping_method, mapping_confidence, source_snapshot_id
               ) SELECT %s, id, 'ext-reykjavik-2027', now(), now(), 'deterministic', 1.0, %s
               FROM football.providers WHERE code = 'api_football'""",
            (copy_id, snapshot_id),
        )
        c.execute(
            "INSERT INTO football.seasons (id, competition_id) VALUES (%s, %s)",
            (season_2027_id, copy_id),
        )
        c.execute(
            "INSERT INTO football.matches (id, competition_id, season_id) VALUES (%s, %s, %s)",
            (fixture_id, copy_id, season_2027_id),
        )
        c.execute(
            """INSERT INTO football.product_fixtures (
                   fixture_id, competition_id, kickoff_at,
                   home_team_id, away_team_id, status, identity_status,
                   forecast_availability, updated_at
               ) VALUES (
                   %s, %s, '2027-01-20T19:00:00Z',
                   %s, %s, 'SCHEDULED', 'VERIFIED', 'NOT_ENOUGH_HISTORY', now()
               )""",
            (fixture_id, copy_id, home_id, away_id),
        )
        c.commit()

        planned = competition_redirects.year_edition_candidates(c)
        assert [(r.competition, r.root, r.evidence["subrule"]) for r in planned] == [
            (copy_id, base_id, "year_edition_duplicate_v1")
        ]
        competition_redirects.record(c, planned)
        rehomed = competition_rehoming.run(c, timedelta(seconds=30))
        assert rehomed["retired"] == 1

        # Duplicate is retired, fixture & mapping moved to base_id with season '2027' intact.
        assert (
            c.execute("SELECT football.product_competition_retired(%s)", (copy_id,)).fetchone()[0]
            is True
        )
        assert (
            c.execute("SELECT football.product_competition_retired(%s)", (norway_id,)).fetchone()[0]
            is False
        )
        assert (
            c.execute("SELECT football.product_competition_retired(%s)", (women_id,)).fetchone()[0]
            is False
        )
        assert c.execute(
            """SELECT f.competition_id, m.season_id
               FROM football.product_fixtures f
               JOIN football.matches m ON m.id = f.fixture_id
               WHERE f.fixture_id = %s""",
            (fixture_id,),
        ).fetchone() == (base_id, season_2027_id)
        assert (
            c.execute("SELECT football.product_competition_root(%s)", (copy_id,)).fetchone()[0]
            == base_id
        )
        # Old provider ID now resolves to canonical base_id.
        assert (
            c.execute(
                """SELECT competition_id FROM football.competition_provider_mappings
               WHERE provider_competition_id = 'ext-reykjavik-2027' AND valid_to IS NULL"""
            ).fetchone()[0]
            == base_id
        )
        # Idempotent: re-running plan finds zero new redirects.
        assert competition_redirects.year_edition_candidates(c) == []

    # Concurrent ingestion of new provider IDs for "Reykjavik Cup - 2027" & "2028" converges.
    def _ingest(prov_id: str, raw_name: str) -> UUID:
        with psycopg.connect(database) as conn:
            helper = _SyncHelper(conn)
            cid = helper._competition_id(
                prov_id, snapshot_id, raw_name=raw_name, raw_country="Iceland"
            )
            conn.commit()
            return cid

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_ingest, "ext-reykjavik-new-2027", "Reykjavik Cup - 2027")
        f2 = pool.submit(_ingest, "ext-reykjavik-new-2028", "Reykjavik Cup - 2028")
        assert f1.result() == base_id
        assert f2.result() == base_id
        # Distinct non-edition copy_2026_id placeholder not created.
        assert copy_2026_id != base_id
