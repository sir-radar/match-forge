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
