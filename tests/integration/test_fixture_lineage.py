"""Forecast lineage and canonical result routing on a disposable database.

A copy absorbed before kickoff (both scheduled) must not keep the result its provider
reports later: the result routes to, or is consolidated onto, the served fixture, whose
forecasts then evaluate against it.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import fixture_lineage
from football.product.fixture_lineage import (
    consolidate_hidden_finals,
    reveal_unconsolidated_finals,
    served_fixture_for,
)
from football.product.fixture_same_event import resolve_new_fixtures
from football.product.prediction_integrity import prediction_integrity_census
from psycopg import Connection

from tests.integration.test_fixture_same_event import (
    IPSWICH_A,
    LEAGUE,
    PROVIDER_A,
    PROVIDER_B,
    SATURDAY,
    SEASON,
    SNAPSHOT_B,
    SPURS_A,
    SPURS_B,
    _fixture,
    _seed,
    forecast,
)
from tests.integration.test_team_identity_correction import isolated_database


@pytest.fixture
def c() -> Iterator[Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as c:
        _seed(c)
        c.commit()
        yield c


def _scheduled_pair(c: Connection[Any]) -> tuple[UUID, UUID, UUID]:
    served = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=True,
                      provider=PROVIDER_A)  # fmt: skip
    hidden = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=False,
                      provider=PROVIDER_B)  # fmt: skip
    issued = forecast(c, served, SATURDAY - timedelta(days=1))
    assert resolve_new_fixtures(c, [served, hidden]) == 1
    return served, hidden, issued


def _final_on_hidden(c: Connection[Any], hidden: UUID, score: tuple[int, int]) -> None:
    """The hidden copy's provider reported the final before routing existed."""
    c.execute(
        """UPDATE football.product_fixtures SET status='FINISHED',home_score=%s,away_score=%s,
               result_score_basis='REGULATION_90',updated_at=%s WHERE fixture_id=%s""",
        (*score, SATURDAY + timedelta(hours=2), hidden),
    )
    c.execute(
        """INSERT INTO football.product_provider_fixture_observations
           (semantic_sha256,provider_code,provider_match_id,provider_competition_id,
            canonical_fixture_id,source_snapshot_id,kickoff_at,canonical_status,home_score,
            away_score,provider_home_team_id,provider_away_team_id,observed_at,stale_after,
            last_fetched_at,result_score_basis)
           VALUES (md5('hidden-final')||md5('hidden-final'),'same_event_b','2','league',
                   %s,%s,%s,'FINISHED',%s,%s,
                   'home','away',%s,%s,%s,'REGULATION_90')""",
        (hidden, SNAPSHOT_B, SATURDAY, *score, *(SATURDAY + timedelta(hours=2),) * 3),
    )


def test_hidden_copys_final_is_consolidated_onto_the_served_fixture(c: Connection[Any]) -> None:
    served, hidden, issued = _scheduled_pair(c)
    _final_on_hidden(c, hidden, (2, 1))
    census = prediction_integrity_census(c)
    assert census["hidden_only_finals"] == 1
    assert census["stranded_hidden_forecasts"] == 0

    [decision] = consolidate_hidden_finals(c)
    assert decision["applied"] and decision["served_fixture_id"] == str(served)
    assert c.execute(
        "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (served,),
    ).fetchone() == ("FINISHED", 2, 1)
    assert consolidate_hidden_finals(c) == []
    assert not any(prediction_integrity_census(c).values())
    assert c.execute(
        "SELECT forecast_id FROM football.product_performance_forecasts(%s,0)", ([LEAGUE],)
    ).fetchall() == [(issued,)]


def test_disagreeing_hidden_finals_are_held(c: Connection[Any]) -> None:
    served, hidden, _ = _scheduled_pair(c)
    third = _fixture(c, 3, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=False)
    c.execute(
        """INSERT INTO football.fixture_identity_resolutions (canonical_real_fixture_id,
               member_fixture_id,representative_fixture_id,resolution_status,
               selected_competition_id,resolution_reason,evidence_json,evidence_sha256,
               resolution_version,active,created_at)
           VALUES (%s,%s,%s,'DUPLICATE_RESOLVED',%s,'test','{}',md5('t')||md5('t'),'test',
                   true,%s)""",
        (served, third, served, LEAGUE, SATURDAY - timedelta(days=2)),
    )
    # The merge happened before kickoff; both finals arrive later.
    c.commit()
    _final_on_hidden(c, hidden, (2, 1))
    c.execute(
        """UPDATE football.product_fixtures SET status='FINISHED',home_score=1,away_score=1,
               result_score_basis='REGULATION_90' WHERE fixture_id=%s""",
        (third,),
    )
    c.execute(
        """INSERT INTO football.product_provider_fixture_observations
           (semantic_sha256,provider_code,provider_match_id,provider_competition_id,
            canonical_fixture_id,source_snapshot_id,kickoff_at,canonical_status,home_score,
            away_score,provider_home_team_id,provider_away_team_id,observed_at,stale_after,
            last_fetched_at,result_score_basis)
           VALUES (md5('third-final')||md5('third-final'),'same_event_b','3','league',
                   %s,%s,%s,'FINISHED',1,1,
                   'home','away',%s,%s,%s,'REGULATION_90')""",
        (third, SNAPSHOT_B, SATURDAY, *(SATURDAY + timedelta(hours=2),) * 3),
    )
    [decision] = consolidate_hidden_finals(c)
    assert decision["refusal"] == "HIDDEN_FINALS_DISAGREE" and not decision["applied"]


def test_a_hidden_copys_native_routes_to_the_served_fixture_at_its_kickoff(
    c: Connection[Any],
) -> None:
    served, hidden, _ = _scheduled_pair(c)
    assert served_fixture_for(c, hidden, SATURDAY) == served
    # Another kickoff is not proven to be the same occurrence.
    assert served_fixture_for(c, hidden, SATURDAY + timedelta(days=1)) == hidden
    assert served_fixture_for(c, served, SATURDAY) == served


def test_a_late_final_consolidation_cannot_carry_is_shown_again(c: Connection[Any]) -> None:
    served, hidden, _ = _scheduled_pair(c)
    c.commit()  # merged before kickoff
    # The served fixture moved to another kickoff, so the copy's final cannot be carried.
    # The correction and the late final commit together: provider data is never refused.
    c.execute(
        "UPDATE football.product_fixtures SET kickoff_at=kickoff_at+interval '1 day' "
        "WHERE fixture_id=%s",
        (served,),
    )
    _final_on_hidden(c, hidden, (2, 1))
    c.commit()
    assert prediction_integrity_census(c)["unconsolidated_hidden_finals"] == 1
    # The scoped lookup (consolidation under the identity locks) finds the same copy
    # from either fixture and nothing from an unrelated one.
    for scope, expected in (([served], [hidden]), ([hidden], [hidden]), ([uuid4()], [])):
        rows = c.execute(fixture_lineage._SCOPED_FINALS, {"fixtures": scope}).fetchall()
        assert [row[0] for row in rows] == expected
    assert reveal_unconsolidated_finals(c, fixture_ids=[]) == []
    [decision] = consolidate_hidden_finals(c)
    assert decision["action"] == "REVEAL_UNCONSOLIDATED_FINAL" and decision["applied"]
    c.commit()
    assert c.execute(
        """SELECT count(*) FROM football.fixture_identity_resolutions
           WHERE member_fixture_id=%s AND active AND resolution_status='DUPLICATE_RESOLVED'
             AND representative_fixture_id<>member_fixture_id""",
        (hidden,),
    ).fetchone() == (0,)
    census = prediction_integrity_census(c)
    assert census["hidden_only_finals"] == census["unconsolidated_hidden_finals"] == 0
    # The next sync does not hide it again: reconciliation leaves the shown copy alone.
    assert consolidate_hidden_finals(c) == []


def test_a_final_hidden_behind_an_unserved_copy_is_shown_again(c: Connection[Any]) -> None:
    """A served copy resolved into a history-only row (no product fixture) left its
    final unserved before the #869 backstop refused that; it is shown again (#900)."""
    copy = _fixture(c, 3, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=False,
                    provider=PROVIDER_B)  # fmt: skip
    _final_on_hidden(c, copy, (2, 1))
    archive = uuid4()
    c.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (archive, LEAGUE, SEASON),
    )
    c.execute("SET session_replication_role = replica")  # the pre-backstop write
    c.execute(
        """INSERT INTO football.fixture_identity_resolutions (canonical_real_fixture_id,
               member_fixture_id,representative_fixture_id,resolution_status,
               selected_competition_id,resolution_reason,evidence_json,evidence_sha256,
               resolution_version,active,created_at)
           VALUES (%s,%s,%s,'DUPLICATE_RESOLVED',%s,'test','{}',md5('x')||md5('x'),
                   'RealFixtureIdentityV1:test',true,clock_timestamp())""",
        (archive, copy, archive, LEAGUE),
    )
    c.execute("SET session_replication_role = origin")
    c.commit()
    [decision] = consolidate_hidden_finals(c)
    assert decision["action"] == "REVEAL_UNSERVED_REPRESENTATIVE_FINAL" and decision["applied"]
    c.commit()
    assert c.execute(
        """SELECT count(*) FROM football.fixture_identity_resolutions
           WHERE member_fixture_id=%s AND active AND resolution_status='DUPLICATE_RESOLVED'""",
        (copy,),
    ).fetchone() == (0,)
    assert consolidate_hidden_finals(c) == []


def test_unserved_representative_suppresses_reveal_when_merged_team_is_served(
    c: Connection[Any],
) -> None:
    """A served twin under a merged team ID keeps an unserved copy hidden."""
    copy = _fixture(c, 3, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=False,
                    provider=PROVIDER_B)  # fmt: skip
    _final_on_hidden(c, copy, (2, 1))
    _fixture(c, 4, SPURS_B, IPSWICH_A, SATURDAY, score=(2, 1), verified=True,
             provider=PROVIDER_A)  # fmt: skip
    archive = uuid4()
    c.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (archive, LEAGUE, SEASON),
    )
    c.execute("SET session_replication_role = replica")
    c.execute(
        """INSERT INTO football.product_team_merge_decisions
           (absorbed_team_id,survivor_team_id,disposition,approval_reference,evidence,
            evidence_sha256,decided_at)
           VALUES (%s,%s,'MERGED','lineage test','{}',md5('m')||md5('m'),%s)""",
        (SPURS_B, SPURS_A, SATURDAY - timedelta(days=1)),
    )
    c.execute(
        """INSERT INTO football.fixture_identity_resolutions (canonical_real_fixture_id,
               member_fixture_id,representative_fixture_id,resolution_status,
               selected_competition_id,resolution_reason,evidence_json,evidence_sha256,
               resolution_version,active,created_at)
           VALUES (%s,%s,%s,'DUPLICATE_RESOLVED',%s,'test','{}',md5('y')||md5('y'),
                   'RealFixtureIdentityV1:test',true,clock_timestamp())""",
        (archive, copy, archive, LEAGUE),
    )
    c.execute("SET session_replication_role = origin")
    c.commit()
    assert consolidate_hidden_finals(c) == []
