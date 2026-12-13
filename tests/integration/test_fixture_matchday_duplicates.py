"""Resolve Duplicates for one matchday (#887): alias and kickoff differences together.

Both teams listed under other identities and names, at another kickoff, consolidate
when the schedules corroborate the teams; a similar name alone is only reported; a
dry run changes nothing; a repeat is a no-op; a reversed decision is never redone.
A final only on a split-team copy of one team's match that day is carried to the
verified survivor; candidates the evidence proves to be two matches are dismissed;
provider errors on one match (an awarded result, a mirrored side swap) do not make
two clubs (AUTONOMOUS_DUPLICATE_PREREQUISITES_V1).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import fixture_duplicate_reports as duplicates
from football.product import fixture_matchday_duplicates as matchday
from football.product.fixture_lineage import served_fixture_for
from football.product.fixture_same_day import REVERSED
from football.product.fixture_same_event import _MEMBERS, MIN_CORROBORATING_KICKOFFS, team_evidence
from psycopg import Connection
from psycopg.rows import dict_row

from tests.integration.test_fixture_duplicate_reports import OWNER, _bridge, _observe, _served
from tests.integration.test_fixture_same_event import (
    BODO,
    IPSWICH_A,
    IPSWICH_B,
    LUDOGORETS,
    OPPONENTS_A,
    PROVIDER_A,
    PROVIDER_B,
    SATURDAY,
    SNAPSHOTS,
    SPURS_A,
    SPURS_B,
    _earlier_schedule,
    _fixture,
    _seed,
    forecast,
)
from tests.integration.test_team_identity_correction import isolated_database

NAMES = {SPURS_A: "Tottenham", SPURS_B: "Tottenham Hotspur FC", IPSWICH_A: "Ipswich",
         IPSWICH_B: "Ipswich Town", BODO: "Bodø/Glimt", LUDOGORETS: "Ludogorets"}  # fmt: skip
DAY = SATURDAY.date()


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as c:
        _seed(c)
        for team, name in NAMES.items():
            c.execute("UPDATE football.product_teams SET name=%s WHERE team_id=%s", (name, team))
        c.commit()
        yield c


def _pair(c: Connection[Any]) -> tuple[UUID, UUID]:
    """The final under one provider's teams; a copy under the other's, two hours late."""
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(c, 2, SPURS_B, IPSWICH_B, SATURDAY + timedelta(hours=2), score=None,
                    verified=False, provider=PROVIDER_B)  # fmt: skip
    return final, copy


def test_aliases_and_kickoff_differ_together_and_one_click_consolidates(
    connection: Connection[Any],
) -> None:
    c = connection
    _earlier_schedule(c, MIN_CORROBORATING_KICKOFFS)
    final, copy = _pair(c)
    issued = forecast(c, copy, SATURDAY - timedelta(days=1))
    # Two clubs that merely play on the same day are not candidates.
    other = _fixture(c, 5, BODO, LUDOGORETS, SATURDAY, score=None, verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    c.commit()

    dry = matchday.resolve_matchday(c, DAY, apply=False)
    assert dry["outcomes"] == {"ELIGIBLE": 1}, dry
    assert _served(c, final, copy, other) == {final, copy, other}

    result = matchday.resolve_matchday(c, DAY, "Europe/London")
    assert result["resolved"] == 1 and result["remaining"] == [], result
    assert {(a["side"], a["name"]) for a in result["aliases"]} == {
        ("home", "Tottenham Hotspur FC"), ("away", "Ipswich Town")
    }  # fmt: skip
    assert _served(c, final, copy, other) == {final, other}
    assert served_fixture_for(c, copy, SATURDAY + timedelta(hours=2)) == final
    # The forecast published on the copy is kept and follows the survivor.
    assert c.execute(
        "SELECT fixture_id FROM football.product_forecasts WHERE forecast_id=%s", (issued,)
    ).fetchone() == (copy,)
    event = c.execute(
        """SELECT actor FROM football.resolution_review_events
           WHERE action='RESOLVE_DUPLICATE' ORDER BY recorded_at DESC LIMIT 1"""
    ).fetchone()
    assert event == (matchday.ACTOR,)
    assert DAY.isoformat() in result["affected_dates"]

    again = matchday.resolve_matchday(c, DAY)
    assert again["resolved"] == 0 and again["remaining"] == [], again


def test_a_similar_name_alone_is_reported_not_merged(connection: Connection[Any]) -> None:
    c = connection
    final, copy = _pair(c)  # no corroborating schedule
    c.commit()
    result = matchday.resolve_matchday(c, DAY)
    assert result["resolved"] == 0
    [left] = result["remaining"]
    assert set(left["fixture_ids"]) == {str(final), str(copy)}
    assert left["blockers"] or left["refusal"], left
    assert {f["home"] for f in left["fixtures"]} == {"Tottenham", "Tottenham Hotspur FC"}
    assert _served(c, final, copy) == {final, copy}
    assert not c.execute("SELECT 1 FROM football.product_team_aliases").fetchone()


def test_a_reversed_resolution_is_never_redone(connection: Connection[Any]) -> None:
    c = connection
    _earlier_schedule(c, MIN_CORROBORATING_KICKOFFS)
    final, copy = _pair(c)
    c.commit()
    assert matchday.resolve_matchday(c, DAY)["resolved"] == 1
    [submission] = _bridge(c, "duplicate_status", {"fixture_id": str(copy)})["items"]
    _bridge(c, "duplicate_reverse", {"submission_request_id": submission["request_id"],
                                     "reason": "Two matches", "request_id": str(uuid4())},
            OWNER)  # fmt: skip
    c.commit()
    assert _served(c, final, copy) == {final, copy}
    result = matchday.resolve_matchday(c, DAY)
    assert result["resolved"] == 0
    assert [r["refusal"] for r in result["remaining"]] == ["PREVIOUSLY_REVERSED_DECISION"]
    assert _served(c, final, copy) == {final, copy}


def test_a_superseded_decision_is_not_a_reversal(connection: Connection[Any]) -> None:
    """A chain re-pointed at its final survivor leaves an inactive decision behind. Lecce v
    Sassuolo and 39 other copies stayed unresolved because it read as an owner reversal."""
    c = connection
    _earlier_schedule(c, MIN_CORROBORATING_KICKOFFS)
    final, copy = _pair(c)
    c.commit()
    assert matchday.resolve_matchday(c, DAY)["resolved"] == 1

    def reversed_now() -> tuple[bool, bool]:
        """The shared check and the cluster assessment's own member query."""
        versions = [row[0] for row in c.execute(
            "SELECT resolution_version FROM football.fixture_identity_resolutions "
            "WHERE member_fixture_id=%s", (copy,))]  # fmt: skip
        shared = c.execute(f"SELECT {REVERSED.format(f='%s')}", (copy,)).fetchone()
        with c.cursor(row_factory=dict_row) as cursor:
            member = cursor.execute(_MEMBERS, (versions, [copy])).fetchone()
        assert shared is not None and member is not None
        return shared[0], member["reversed"]

    assert reversed_now() == (False, False)
    # A newer decision hides the same copy; the first is deactivated, not reversed.
    c.execute(
        "UPDATE football.fixture_identity_resolutions SET active=false WHERE member_fixture_id=%s",
        (copy,),
    )
    c.execute(
        """INSERT INTO football.fixture_identity_resolutions (canonical_real_fixture_id,
               member_fixture_id,representative_fixture_id,resolution_status,
               selected_competition_id,resolution_reason,evidence_json,evidence_sha256,
               resolution_version,active,created_at)
           SELECT canonical_real_fixture_id,member_fixture_id,representative_fixture_id,
                  resolution_status,selected_competition_id,resolution_reason,evidence_json,
                  evidence_sha256,'FixtureCrossKickoffV1:'||gen_random_uuid(),true,
                  created_at+interval '1 hour'
           FROM football.fixture_identity_resolutions
           WHERE member_fixture_id=%s AND representative_fixture_id=%s""",
        (copy, final),
    )
    c.commit()
    assert reversed_now() == (False, False)
    # With that decision withdrawn and nothing newer in force, it is a reversal again.
    c.execute(
        "UPDATE football.fixture_identity_resolutions SET active=false WHERE member_fixture_id=%s",
        (copy,),
    )
    assert reversed_now() == (True, True)
    # A newer decision may keep the copy instead (Monza v Como): still one match.
    c.execute(
        "UPDATE football.fixture_identity_resolutions SET active=false WHERE member_fixture_id=%s",
        (final,),
    )
    c.execute(
        """INSERT INTO football.fixture_identity_resolutions (canonical_real_fixture_id,
               member_fixture_id,representative_fixture_id,resolution_status,
               selected_competition_id,resolution_reason,evidence_json,evidence_sha256,
               resolution_version,active,created_at)
           SELECT DISTINCT ON (member_fixture_id) canonical_real_fixture_id,
                  representative_fixture_id,member_fixture_id,resolution_status,
                  selected_competition_id,resolution_reason,evidence_json,evidence_sha256,
                  'FixtureCrossKickoffV1:'||gen_random_uuid(),true,created_at+interval '2 hours'
           FROM football.fixture_identity_resolutions
           WHERE member_fixture_id=%s AND representative_fixture_id=%s""",
        (copy, final),
    )
    assert reversed_now() == (False, False)
    c.rollback()


def test_candidate_pairs_need_a_selected_day_copy_and_similar_sides() -> None:
    root, season = uuid4(), uuid4()

    def row(n: int, home: str, away: str, hours: int = 0) -> dict[str, Any]:
        return {"fixture_id": UUID(int=n), "kickoff_at": SATURDAY + timedelta(hours=hours),
                "root": root, "season_id": season, "home": UUID(int=100 + n),
                "away": UUID(int=200 + n), "home_name": home, "away_name": away,
                "home_aliases": [], "away_aliases": []}  # fmt: skip

    rows = [row(1, "Tottenham", "Ipswich"), row(2, "Tottenham Hotspur", "Ipswich Town", 2),
            row(3, "Arsenal", "Chelsea"), row(4, "Tottenham", "Ipswich", 40)]  # fmt: skip
    assert matchday.candidate_pairs(rows, {UUID(int=1)}) == [(UUID(int=1), UUID(int=2))]
    assert matchday.candidate_pairs(rows, {UUID(int=3)}) == []
    assert timedelta(hours=40) > duplicates.CROSS_KICKOFF_WINDOW


def _result(c: Connection[Any], fixture: UUID) -> tuple[Any, ...] | None:
    return c.execute(
        "SELECT status,home_score,away_score FROM football.product_fixtures WHERE fixture_id=%s",
        (fixture,),
    ).fetchone()


def test_a_final_on_a_split_team_copy_is_carried_to_the_verified_survivor(
    connection: Connection[Any],
) -> None:
    c = connection
    # The verified listing has no result; another provider lists the final 2.5 hours
    # later under its own Ipswich ID, with no earlier schedule to corroborate it.
    survivor = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=True,
                        provider=PROVIDER_A)  # fmt: skip
    late = SATURDAY + timedelta(minutes=150)
    final = _fixture(c, 2, SPURS_A, IPSWICH_B, late, score=(2, 0), verified=False,
                     provider=PROVIDER_B)  # fmt: skip
    _observe(c, final, PROVIDER_B, "2", late, "FINISHED", (2, 0))
    c.commit()
    result = matchday.resolve_matchday(c, DAY)
    assert result["resolved"] == 1 and result["remaining"] == [], result
    assert _served(c, survivor, final) == {survivor}
    assert _result(c, survivor) == ("FINISHED", 2, 0)
    # The uncorroborated name is reported, never written as an alias.
    assert not c.execute("SELECT 1 FROM football.product_team_aliases").fetchone()


def test_candidates_proven_to_be_two_matches_are_dismissed(connection: Connection[Any]) -> None:
    c = connection
    # Tottenham and "Tottenham Hotspur FC" have met, so they are two clubs.
    _fixture(c, 9, SPURS_A, SPURS_B, SATURDAY - timedelta(days=30), score=(1, 1), verified=True)
    first = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    second = _fixture(c, 2, SPURS_B, IPSWICH_A, SATURDAY + timedelta(hours=3), score=(0, 1),
                      verified=True, provider=PROVIDER_B)  # fmt: skip
    c.commit()
    result = matchday.resolve_matchday(c, DAY)
    assert result["remaining"] == [] and result["dispositions"]["DISMISSED"] == 1, result
    [dismissed] = result["dismissed"]
    assert set(dismissed["fixture_ids"]) == {str(first), str(second)}
    assert _served(c, first, second) == {first, second}


def test_an_awarded_result_and_a_mirrored_side_swap_are_not_two_clubs(
    connection: Connection[Any],
) -> None:
    c = connection
    week = timedelta(days=7)
    # Played 1-1, awarded 0-2 later: one provider has each.
    _fixture(c, 1, SPURS_A, OPPONENTS_A[0], SATURDAY - week, score=(1, 1), verified=True)
    awarded = _fixture(c, 2, SPURS_B, OPPONENTS_A[0], SATURDAY - week, score=(0, 2),
                       verified=False)  # fmt: skip
    c.execute("UPDATE football.product_fixtures SET status='AWARDED' WHERE fixture_id=%s",
              (awarded,))  # fmt: skip
    # One provider swapped home and away on a 2-2 draw.
    _fixture(c, 3, SPURS_A, OPPONENTS_A[1], SATURDAY - 2 * week, score=(2, 2), verified=True)
    _fixture(c, 4, OPPONENTS_A[1], SPURS_B, SATURDAY - 2 * week, score=(2, 2), verified=False)
    c.commit()
    [evidence] = team_evidence(c, [(SPURS_A, SPURS_B)]).values()
    assert evidence.contradictions == 0, evidence


def test_the_sweep_finds_a_day_whose_copies_split_both_clubs(connection: Connection[Any]) -> None:
    """Sevilla v Malaga (6 and 7 December 2026): no team ID plays twice, yet the day is
    a candidate because both sides share their names' first distinctive word."""
    c = connection
    _earlier_schedule(c, MIN_CORROBORATING_KICKOFFS)
    final, copy = _pair(c)
    c.commit()
    assert matchday.candidate_days(c, DAY, DAY) == [DAY]
    result = matchday.resolve_range(c, DAY, DAY)
    assert result["totals"].get("RESOLVED") == 1, result
    assert _served(c, final, copy) == {final}


def test_a_sweep_consolidation_keeps_external_predictions_and_routes_them(
    connection: Connection[Any],
) -> None:
    """An accepted external prediction on the copy keeps its row and follows the survivor."""
    from football.product.external_predictions import ImportedPrediction, import_predictions

    c = connection
    _earlier_schedule(c, MIN_CORROBORATING_KICKOFFS)
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(c, 2, SPURS_B, IPSWICH_B, SATURDAY + timedelta(hours=2), score=None,
                    verified=True, provider=PROVIDER_B)  # fmt: skip
    pick = ImportedPrediction(
        source_page="https://example.test/picks/2", prediction_date=DAY,
        original_date_text=DAY.isoformat(), competition="Premier League",
        home_team="Tottenham Hotspur FC", away_team="Ipswich Town", market="RESULT_1X2",
        selection="HOME_WIN", provider_code="same_event_b", provider_fixture_id="2",
        kickoff_at=SATURDAY + timedelta(hours=2),
    )  # fmt: skip
    import_predictions(c, [pick], collected_at=SATURDAY - timedelta(hours=1))
    c.commit()
    rows = "SELECT prediction_id,fixture_id,collected_at FROM football.external_predictions"
    before = c.execute(rows).fetchall()
    assert [row[1] for row in before] == [copy]

    result = matchday.resolve_range(c, DAY, DAY)
    assert result["totals"].get("RESOLVED") == 1, result
    assert c.execute(rows).fetchall() == before
    assert c.execute(
        "SELECT DISTINCT effective_fixture_id FROM football.external_prediction_effective"
    ).fetchall() == [(final,)]
    assert _served(c, final, copy) == {final}


OTHER_LEAGUE, OTHER_SEASON = UUID(int=49790), UUID(int=49791)


def _file_under_another_competition(c: Connection[Any], fixture: UUID, name: str) -> None:
    """A provider's own competition identity for a match already stored elsewhere."""
    c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (OTHER_LEAGUE,))
    c.execute("INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)",
              (OTHER_SEASON, OTHER_LEAGUE))  # fmt: skip
    c.execute(
        """INSERT INTO football.product_competitions (competition_id,name,country,continent,
               competition_type,season_label,availability_status,source_roles,updated_at)
           VALUES (%s,%s,'England','Europe','UNKNOWN','2026/2027','NOT_ENOUGH_HISTORY',
                   '{}'::jsonb,%s)""",
        (OTHER_LEAGUE, name, SATURDAY),
    )
    c.execute(
        "UPDATE football.product_fixtures SET competition_id=%s WHERE fixture_id=%s",
        (OTHER_LEAGUE, fixture),
    )
    c.execute(
        "UPDATE football.matches SET competition_id=%s,season_id=%s WHERE id=%s",
        (OTHER_LEAGUE, OTHER_SEASON, fixture),
    )


@pytest.mark.parametrize("split", [False, True])
def test_one_match_filed_under_two_competitions_consolidates(
    connection: Connection[Any], split: bool
) -> None:
    """Lowland League, 9 December 2026: the final under one competition, a stale LIVE copy
    with a forecast under another; in one case the home club is split as well."""
    c = connection
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 3), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(c, 2, SPURS_B if split else SPURS_A, IPSWICH_A, SATURDAY, score=None,
                    verified=False, provider=PROVIDER_B)  # fmt: skip
    c.execute(
        """UPDATE football.product_fixtures SET status='LIVE',home_score=1,away_score=2
           WHERE fixture_id=%s""",
        (copy,),
    )
    _file_under_another_competition(c, copy, "Highland / Lowland")
    issued = forecast(c, copy, SATURDAY - timedelta(days=1))
    c.commit()

    result = matchday.resolve_matchday(c, DAY)
    assert result["resolved"] == 1 and result["remaining"] == [], result
    assert _served(c, final, copy) == {final}
    assert _result(c, final) == ("FINISHED", 2, 3)
    assert served_fixture_for(c, copy, SATURDAY) == final
    assert c.execute(
        "SELECT fixture_id FROM football.product_forecasts WHERE forecast_id=%s", (issued,)
    ).fetchone() == (copy,)
    # Neither the competitions nor the split clubs are joined by the fixture decision.
    assert not c.execute("SELECT 1 FROM football.competition_identity_redirects").fetchone()
    assert not c.execute("SELECT 1 FROM football.product_team_aliases").fetchone()
    again = matchday.resolve_matchday(c, DAY)
    assert again["resolved"] == 0 and again["remaining"] == [], again


def test_contradicting_finals_under_two_competitions_need_the_owner(
    connection: Connection[Any],
) -> None:
    c = connection
    left = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 3), verified=True,
                    provider=PROVIDER_A)  # fmt: skip
    right = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY, score=(1, 2), verified=False,
                     provider=PROVIDER_B)  # fmt: skip
    _file_under_another_competition(c, right, "Highland / Lowland")
    c.commit()
    result = matchday.resolve_matchday(c, DAY)
    assert result["resolved"] == 0
    [conflict] = result["remaining"]
    assert conflict["disposition"] == "OWNER_DECISION", conflict
    assert "SCORE_CONFLICT" in conflict["blockers"]
    assert _served(c, left, right) == {left, right}


def test_the_verified_copy_survives_with_its_forecast_and_gains_the_history(
    connection: Connection[Any],
) -> None:
    """Arda v Hebar, 11 December 2026 (#1184): only the unverified copy had history, and
    the verified one a forecast, so hiding the verified copy was refused at commit."""
    c = connection
    verified = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(1, 0), verified=True,
                        provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY, score=(1, 0), verified=False,
                    provider=PROVIDER_B)  # fmt: skip
    _file_under_another_competition(c, copy, "Bulgarian Cup")
    _observe(c, verified, PROVIDER_A, "1", SATURDAY, "FINISHED", (1, 0))
    c.execute(
        """INSERT INTO football.product_team_match_history (fixture_id,competition_id,
               home_team_id,away_team_id,kickoff_at,home_goals,away_goals,
               source_provider_code,source_snapshot_id)
           SELECT fixture_id,competition_id,home_team_id,away_team_id,kickoff_at,1,0,
                  'same_event_b',%s FROM football.product_fixtures WHERE fixture_id=%s""",
        (SNAPSHOTS[PROVIDER_B], copy),
    )
    forecast(c, verified, SATURDAY - timedelta(days=1))
    c.commit()

    result = matchday.resolve_matchday(c, DAY)
    assert result["resolved"] == 1 and result["cluster_errors"] == [], result
    assert _served(c, verified, copy) == {verified}
    assert c.execute(
        """SELECT home_goals,away_goals,source_provider_code
           FROM football.product_team_match_history WHERE fixture_id=%s""",
        (verified,),
    ).fetchone() == (1, 0, "same_event_a")
    again = matchday.resolve_matchday(c, DAY)
    assert again["resolved"] == 0 and again["remaining"] == [], again


def test_a_refused_cluster_does_not_stop_the_day(
    connection: Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database guard refusing one pair is reported; the next pair still resolves."""
    c = connection
    refused = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(1, 0), verified=True,
                       provider=PROVIDER_A)  # fmt: skip
    refused_copy = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY, score=(1, 0), verified=False,
                            provider=PROVIDER_B)  # fmt: skip
    final = _fixture(c, 3, BODO, LUDOGORETS, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(c, 4, BODO, LUDOGORETS, SATURDAY, score=(2, 0), verified=False,
                    provider=PROVIDER_B)  # fmt: skip
    _file_under_another_competition(c, refused_copy, "Bulgarian Cup")
    c.execute(
        "UPDATE football.product_fixtures SET competition_id=%s WHERE fixture_id=%s",
        (OTHER_LEAGUE, copy),
    )
    c.execute(
        "UPDATE football.matches SET competition_id=%s,season_id=%s WHERE id=%s",
        (OTHER_LEAGUE, OTHER_SEASON, copy),
    )
    c.commit()
    consolidate = duplicates._consolidate

    def guarded(db: Connection[Any], assessment: dict[str, Any], *rest: Any) -> Any:
        outcome = consolidate(db, assessment, *rest)
        if str(refused) in assessment["fixture_ids"]:
            raise psycopg.errors.CheckViolation("would be hidden with its dependents")
        return outcome

    monkeypatch.setattr(duplicates, "_consolidate", guarded)
    result = matchday.resolve_matchday(c, DAY)
    assert result["resolved"] == 1 and result["outcomes"]["ERROR"] == 1, result
    assert len(result["cluster_errors"]) == 1 and str(refused) in result["cluster_errors"][0]
    [failure] = result["failures"]
    assert (failure["stage"], failure["class"]) == ("candidates", "DATABASE_REJECTED")
    assert _served(c, refused, refused_copy, final, copy) == {refused, refused_copy, final}


PERMISSION_REFUSED = (
    "provider same_event_b may not write fixture_identity_resolutions: CANONICAL permission "
    "is NONE (suspended (OPERATIONAL) at PROVIDER *)"
)


def _midnight_pairs(c: Connection[Any]) -> tuple[tuple[UUID, UUID], tuple[UUID, UUID]]:
    """Two matches, each listed again two hours late across midnight UTC (stage 2)."""
    night = SATURDAY.replace(hour=23)
    pairs = []
    for number, (home, away) in ((1, (SPURS_A, IPSWICH_A)), (3, (BODO, LUDOGORETS))):
        final = _fixture(c, number, home, away, night, score=(3, 1), verified=True,
                         provider=PROVIDER_A)  # fmt: skip
        copy = _fixture(c, number + 1, home, away, night + timedelta(hours=2), score=(3, 1),
                        verified=False, provider=PROVIDER_B)  # fmt: skip
        pairs.append((final, copy))
    c.commit()
    return pairs[0], pairs[1]


def test_a_permission_refusal_is_recorded_and_resolves_once_access_returns(
    connection: Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stage 2 used to stop the whole day on a database guard; now only its pair is held."""
    c = connection
    (refused, refused_copy), (final, copy) = _midnight_pairs(c)
    consolidate = duplicates._consolidate

    def guarded(db: Connection[Any], assessment: dict[str, Any], *rest: Any) -> Any:
        outcome = consolidate(db, assessment, *rest)
        if str(refused) in assessment["fixture_ids"]:
            raise psycopg.errors.CheckViolation(PERMISSION_REFUSED)
        return outcome

    monkeypatch.setattr(duplicates, "_consolidate", guarded)
    result = matchday.resolve_matchday(c, DAY)
    assert result["resolved"] == 1, result
    # Rolled back: both copies of the refused pair are still served, nothing is lost.
    assert _served(c, refused, refused_copy, final, copy) == {refused, refused_copy, final}
    [failure] = result["failures"]
    assert failure["stage"] == "cross_kickoff" and failure["class"] == "PERMISSION_REFUSED"
    assert failure["fixture_ids"] == sorted(map(str, (refused, refused_copy)))
    assert (failure["provider"], failure["level"], failure["retryable"]) == (
        "same_event_b", "NONE", True)  # fmt: skip
    assert result["permission_refusals"] == [failure]
    assert result["failure_counts"]["PERMISSION_REFUSED"] == 1
    # Not attempted twice in one run: the candidates stage skips the failed pair.
    assert "ERROR" not in result["outcomes"]

    # Access returns: the next run resolves the held pair once, and a repeat does nothing.
    monkeypatch.setattr(duplicates, "_consolidate", consolidate)
    again = matchday.resolve_matchday(c, DAY)
    assert again["resolved"] == 1 and again["failures"] == [], again
    assert _served(c, refused, refused_copy, final, copy) == {refused, final}
    third = matchday.resolve_matchday(c, DAY)
    assert third["resolved"] == 0 and third["failures"] == [] and third["remaining"] == []


@pytest.mark.parametrize(
    ("stage", "owner", "attribute"),
    [
        ("orphans", matchday, "_resolve_matchday_orphans"),
        ("same_day", matchday.same_day, "resolve_same_day"),
        ("cross_kickoff", duplicates, "resolve_cross_kickoff"),
        ("candidates", matchday, "_candidate_rows"),
        ("reschedule", matchday, "_resolve_awaiting_reschedules"),
        ("retained_scores", matchday.matchday_integrity, "recover_retained_observations"),
    ],
)
def test_a_failed_stage_is_recorded_and_the_other_stages_still_run(
    connection: Connection[Any], monkeypatch: pytest.MonkeyPatch, stage: str, owner: Any,
    attribute: str,
) -> None:  # fmt: skip
    c = connection
    _midnight_pairs(c)

    def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError(f"{stage} broke")

    monkeypatch.setattr(owner, attribute, broken)
    result = matchday.resolve_matchday(c, DAY)
    assert [(f["stage"], f["class"], f["fixture_ids"]) for f in result["failures"]] == [
        (stage, "UNEXPECTED", [])]  # fmt: skip
    # Both pairs still resolve: in stage 2, or in stage 3 when stage 2 is the one that failed.
    assert result["resolved"] == 2, result
    assert result["cluster_errors"] == [f"{stage}: UNEXPECTED: {stage} broke"]


def test_failures_in_two_stages_hold_only_their_own_pairs(
    connection: Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lock timeout in stage 1 and a dependents refusal in stage 2 on one day."""
    c = connection
    (held, held_copy), (final, copy) = _midnight_pairs(c)
    same_final = _fixture(c, 5, SPURS_B, IPSWICH_B, SATURDAY, score=(1, 0), verified=True,
                          provider=PROVIDER_A)  # fmt: skip
    same_copy = _fixture(c, 6, SPURS_B, IPSWICH_B, SATURDAY + timedelta(hours=1), score=(1, 0),
                         verified=False, provider=PROVIDER_B)  # fmt: skip
    c.commit()
    apply_same_day = matchday.same_day._apply

    def locked(db: Connection[Any], decision: Any) -> Any:
        if same_final in decision.members:
            raise psycopg.errors.LockNotAvailable("lock timeout")
        return apply_same_day(db, decision)

    consolidate = duplicates._consolidate

    def guarded(db: Connection[Any], assessment: dict[str, Any], *rest: Any) -> Any:
        if str(held) in assessment["fixture_ids"]:
            raise psycopg.errors.CheckViolation("would be hidden with its dependents")
        return consolidate(db, assessment, *rest)

    monkeypatch.setattr(matchday.same_day, "_apply", locked)
    monkeypatch.setattr(duplicates, "_consolidate", guarded)
    result = matchday.resolve_matchday(c, DAY)
    classes = {(f["stage"], f["class"], f["retryable"]) for f in result["failures"]}
    assert classes == {("same_day", "DATABASE_REJECTED", True),
                       ("cross_kickoff", "DATABASE_REJECTED", False)}, result  # fmt: skip
    assert result["resolved"] == 1
    served = _served(c, held, held_copy, final, copy, same_final, same_copy)
    assert served == {held, held_copy, final, same_final, same_copy}

    # A retry once the lock is free resolves the same-day pair and repeats nothing.
    monkeypatch.setattr(matchday.same_day, "_apply", apply_same_day)
    again = matchday.resolve_matchday(c, DAY)
    assert again["resolved"] == 1 and [f["stage"] for f in again["failures"]] == ["cross_kickoff"]
    assert same_copy not in _served(c, same_final, same_copy)


def test_a_lost_connection_is_never_contained(
    connection: Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    c = connection
    _midnight_pairs(c)

    def lost(*_: Any, **__: Any) -> Any:
        raise psycopg.OperationalError("server closed the connection unexpectedly")

    monkeypatch.setattr(duplicates, "_consolidate", lost)
    with pytest.raises(psycopg.OperationalError):
        matchday.resolve_matchday(c, DAY)
