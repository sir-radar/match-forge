"""ProductTeamNativeContinuityMergeV1: a re-pointed provider mapping never leaves history
disconnected (AUTHORIZE_EVIDENCE_VERIFIED_TEAM_IDENTITY_RECONCILIATION_V1)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from football.product import team_identity_reconciliation as reconciliation
from football.product import team_native_continuity as native
from football.product.domain import stable_id

from tests.integration.test_team_identity_correction import isolated_database
from tests.integration.test_v3_team_identity_reconciliation import (
    EARLY,
    EARLY_KICKOFF,
    LATE,
    OPPONENTS,
    PROVIDER_A,
    SNAPSHOT_A,
    _seed,
    _team,
)


@pytest.fixture
def database() -> Iterator[str]:
    with isolated_database() as url:
        yield url


def _repoint(
    c: psycopg.Connection[Any], provider: Any, native_id: str, team: Any, snapshot: Any = SNAPSHOT_A
) -> None:
    """What a crosswalk or verified admission does: close the mapping, open another."""
    c.execute(
        """UPDATE football.team_provider_mappings SET valid_to=clock_timestamp()
            WHERE provider_id=%s AND provider_team_id=%s AND valid_to IS NULL""",
        (provider, native_id),
    )
    c.execute(
        """INSERT INTO football.team_provider_mappings (team_id,provider_id,provider_team_id,
               valid_from,first_seen_at,last_seen_at,mapping_method,mapping_confidence,
               source_snapshot_id)
           VALUES (%s,%s,%s,clock_timestamp(),%s,%s,'explicit_crosswalk',1,%s)""",
        (team, provider, native_id, EARLY_KICKOFF, EARLY_KICKOFF, snapshot),
    )


def _merged_into(c: psycopg.Connection[Any], team: Any) -> Any:
    return c.execute(
        "SELECT football.product_team_merge_at(%s, statement_timestamp())", (team,)
    ).fetchone()[0]


def test_a_repointed_native_merges_its_disconnected_team(database: str) -> None:
    with psycopg.connect(database) as c:
        _seed(c, late_name="Southampton")
        _repoint(c, PROVIDER_A, "ta", LATE)
        c.commit()

        (evaluation,) = native.evaluations(c)
        assert (evaluation.absorbed, evaluation.survivor) == (EARLY, LATE)
        assert evaluation.eligible, evaluation.reasons
        assert evaluation.evidence["native"]["natives"] == [["cont_a", "ta"]]

        result = reconciliation.run_batch(c, [evaluation], 3)

        assert result["stopped"] is None
        (applied,) = result["applied"]
        assert applied["apply"]["status"] == "APPLIED"
        assert _merged_into(c, EARLY) == LATE
        assert (
            c.execute(
                """SELECT contract, approval_reference FROM football.product_team_merge_decisions
                WHERE absorbed_team_id=%s""",
                (EARLY,),
            )
            .fetchone()[1]
            .startswith(f"{native.CONTRACT}:{native.DECISION}:")
        )
        # Nothing is left disconnected, and a second run changes nothing.
        assert native.evaluations(c) == []


def test_natives_resolving_to_several_teams_are_held(database: str) -> None:
    with psycopg.connect(database) as c:
        _seed(c, late_name="Southampton")
        c.execute(
            """INSERT INTO football.team_provider_mappings (team_id,provider_id,provider_team_id,
                   first_seen_at,last_seen_at,mapping_method,mapping_confidence,
                   source_snapshot_id)
               VALUES (%s,%s,'ta2',%s,%s,'deterministic',1,%s)""",
            (EARLY, PROVIDER_A, EARLY_KICKOFF, EARLY_KICKOFF, SNAPSHOT_A),
        )
        _repoint(c, PROVIDER_A, "ta", LATE)
        _repoint(c, PROVIDER_A, "ta2", OPPONENTS[0])
        c.commit()

        (evaluation,) = native.evaluations(c)
        assert not evaluation.eligible
        assert evaluation.reasons == ["NATIVES_RESOLVE_TO_SEVERAL_TEAMS"]
        assert _merged_into(c, EARLY) == EARLY


# A displayed country corrected after creation (a club first filed under World) keeps the
# origin country the deterministic ID was derived from.
@pytest.mark.parametrize("displayed", [None, "Wales"])
def test_a_never_mapped_name_based_team_is_traced_to_its_native(
    database: str, displayed: str | None
) -> None:
    with psycopg.connect(database) as c:
        _seed(c, late_name="Southampton")
        provider = c.execute(
            "SELECT id FROM football.providers WHERE code='openfootball'"
        ).fetchone()
        if provider is None:
            provider = c.execute(
                """INSERT INTO football.providers (code,name,source_type)
                   VALUES ('openfootball','OpenFootball','http_api') RETURNING id"""
            ).fetchone()
        orphan = stable_id("team", "openfootball", "Southampton", "England")
        _team(c, orphan, "Southampton")
        c.execute("UPDATE football.product_teams SET country='England' WHERE team_id=%s", (orphan,))
        if displayed is not None:
            c.execute(
                "UPDATE football.product_teams SET country=%s WHERE team_id=%s", (displayed, orphan)
            )
        c.execute(
            "UPDATE football.product_fixtures SET home_team_id=%s WHERE home_team_id=%s",
            (orphan, EARLY),
        )
        snapshot = c.execute(
            """INSERT INTO football.source_snapshots (id,provider_id,source_identity,
                   source_revision,acquired_at,manifest_path,manifest_sha256,status)
               VALUES (gen_random_uuid(),%s,'native-test','v1',%s,'tests/native.json',%s,
                       'validated') RETURNING id""",
            (provider[0], EARLY_KICKOFF, "e" * 64),
        ).fetchone()[0]
        _repoint(c, provider[0], "Southampton", LATE, snapshot)
        c.commit()

        found = native.discover(c)
        survivor, evidence = found[orphan]
        assert survivor == LATE
        assert evidence["native_from_deterministic_id"] is True
        assert evidence["natives"] == [["openfootball", "Southampton"]]
