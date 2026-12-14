"""V3 R08_ID: automatic team identity reconciliation under the approved contracts.

One club recorded under two IDs in consecutive seasons (``ProductTeamContinuityMergeV1``)
merges only with provider continuity, independent corroboration, a shared boundary
and agreeing category markers; the contradictions it explains close as outcomes,
and a failed after-merge check reverses the merge and reopens them.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import team_identity_reconciliation as reconciliation
from football.product.domain import sha256_json
from psycopg.types.json import Jsonb

from tests.integration.test_team_identity_correction import isolated_database

COMPETITION = UUID(int=9700)
SEASON = UUID(int=9701)
EARLY = UUID(int=9702)  # e.g. openfootball's "Southampton FC" until one season
LATE = UUID(int=9703)  # e.g. API-Football's "Southampton" from the next season
OPPONENTS = [UUID(int=9710 + n) for n in range(8)]
PROVIDER_A = UUID(int=9720)  # one source family: maps its team ID to EARLY
PROVIDER_B = UUID(int=9721)  # an independent family: maps its team ID to LATE
SNAPSHOT_A = UUID(int=9722)
SNAPSHOT_B = UUID(int=9723)
EARLY_KICKOFF = datetime(2023, 8, 12, 14, tzinfo=UTC)
LATE_KICKOFF = datetime(2024, 8, 17, 14, tzinfo=UTC)


def _fixture_id(team: UUID, n: int) -> UUID:
    return UUID(int=team.int * 100 + n)


def _team(c: psycopg.Connection[Any], team: UUID, name: str) -> None:
    c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
    c.execute(
        "INSERT INTO football.product_teams (team_id,name,updated_at) VALUES (%s,%s,%s)",
        (team, name, EARLY_KICKOFF),
    )


def _mapping(c: psycopg.Connection[Any], team: UUID, provider: UUID, native: str) -> None:
    snapshot = SNAPSHOT_A if provider == PROVIDER_A else SNAPSHOT_B
    c.execute(
        """INSERT INTO football.team_provider_mappings (team_id,provider_id,provider_team_id,
               first_seen_at,last_seen_at,mapping_method,mapping_confidence,source_snapshot_id)
           VALUES (%s,%s,%s,%s,%s,'deterministic',1,%s)""",
        (team, provider, native, EARLY_KICKOFF, EARLY_KICKOFF, snapshot),
    )


def _fixture(
    c: psycopg.Connection[Any],
    fixture: UUID,
    home: UUID,
    away: UUID,
    kickoff: datetime,
    *,
    finished: bool = True,
) -> None:
    c.execute(
        "INSERT INTO football.matches (id,competition_id,season_id) VALUES (%s,%s,%s)",
        (fixture, COMPETITION, SEASON),
    )
    c.execute(
        """INSERT INTO football.product_fixtures (fixture_id,competition_id,home_team_id,
               away_team_id,kickoff_at,status,home_score,away_score,result_score_basis,
               forecast_availability,updated_at,identity_status)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'NOT_ENOUGH_HISTORY',%s,'VERIFIED')""",
        (
            fixture,
            COMPETITION,
            home,
            away,
            kickoff,
            "FINISHED" if finished else "SCHEDULED",
            1 if finished else None,
            0 if finished else None,
            "REGULATION_90" if finished else "UNKNOWN",
            kickoff - timedelta(days=1),
        ),
    )


def _observe(
    c: psycopg.Connection[Any],
    provider: str,
    native_match: str,
    home_native: str,
    away_native: str,
    kickoff: datetime,
) -> None:
    snapshot = SNAPSHOT_A if provider == "cont_a" else SNAPSHOT_B
    semantic = sha256_json([provider, native_match, kickoff.isoformat()])
    c.execute(
        """INSERT INTO football.product_provider_fixture_observations (
               semantic_sha256,provider_code,provider_match_id,provider_competition_id,
               provider_home_team_id,provider_away_team_id,source_snapshot_id,kickoff_at,
               canonical_status,observed_at,stale_after,last_fetched_at)
           VALUES (%s,%s,%s,'league',%s,%s,%s,%s,'FINISHED',%s,%s,%s)""",
        (
            semantic,
            provider,
            native_match,
            home_native,
            away_native,
            snapshot,
            kickoff,
            kickoff + timedelta(hours=3),
            kickoff + timedelta(days=1),
            kickoff + timedelta(hours=3),
        ),
    )


def _seed(c: psycopg.Connection[Any], *, corroborated: bool = True, late_name: str) -> None:
    c.execute(
        """CREATE OR REPLACE FUNCTION football.product_mapping_trusted(
               kind text, mapping_key uuid, canonical_key uuid)
           RETURNS boolean LANGUAGE sql STABLE AS 'SELECT true'"""
    )
    c.execute(
        """INSERT INTO football.providers (id,code,name,source_type)
           VALUES (%s,'cont_a','Continuity A','http_api'),
                  (%s,'cont_b','Continuity B','http_api')""",
        (PROVIDER_A, PROVIDER_B),
    )
    for snapshot, provider in ((SNAPSHOT_A, PROVIDER_A), (SNAPSHOT_B, PROVIDER_B)):
        c.execute(
            """INSERT INTO football.source_snapshots (id,provider_id,source_identity,
                   source_revision,acquired_at,manifest_path,manifest_sha256,status)
               VALUES (%s,%s,'continuity-test','v1',%s,'tests/continuity.json',%s,'validated')""",
            (snapshot, provider, EARLY_KICKOFF, "d" * 64),
        )
    c.execute("INSERT INTO football.competitions (id) VALUES (%s)", (COMPETITION,))
    c.execute(
        "INSERT INTO football.seasons (id,competition_id) VALUES (%s,%s)", (SEASON, COMPETITION)
    )
    c.execute(
        """INSERT INTO football.product_competitions (competition_id,name,country,continent,
               competition_type,season_label,availability_status,source_roles,updated_at)
           VALUES (%s,'Continuity League','Test','Other','LEAGUE','2024','NOT_ENOUGH_HISTORY',
                   '{}'::jsonb,%s)""",
        (COMPETITION, EARLY_KICKOFF),
    )
    _team(c, EARLY, "Southampton FC")
    _team(c, LATE, late_name)
    for n, opponent in enumerate(OPPONENTS):
        _team(c, opponent, f"Opponent {n}")
        _mapping(c, opponent, PROVIDER_A, f"oa{n}")
        _mapping(c, opponent, PROVIDER_B, f"ob{n}")
    _mapping(c, EARLY, PROVIDER_A, "ta")
    _mapping(c, LATE, PROVIDER_B, "tb")
    for n in range(6):
        early = EARLY_KICKOFF + timedelta(days=7 * n)
        late = LATE_KICKOFF + timedelta(days=7 * n)
        _fixture(c, _fixture_id(EARLY, n), EARLY, OPPONENTS[n], early)
        _fixture(c, _fixture_id(LATE, n), LATE, OPPONENTS[n], late)
        # Provider A's single team ID plays LATE's matches (provider continuity) ...
        _observe(c, "cont_a", f"a-late-{n}", "ta", f"oa{n}", late)
        # ... and provider B's single team ID played EARLY's (independent corroboration).
        if corroborated and n < 4:
            _observe(c, "cont_b", f"b-early-{n}", "tb", f"ob{n}", early)
    upcoming = datetime.now(UTC) + timedelta(days=10)
    _fixture(c, _fixture_id(LATE, 9), LATE, OPPONENTS[7], upcoming, finished=False)


def _contradict(c: psycopg.Connection[Any], n: int) -> UUID:
    """Provider A's native for LATE's match n contradicts its mapping to EARLY."""
    row = c.execute(
        """INSERT INTO football.product_provider_mapping_decisions (semantic_sha256,provider_code,
               provider_match_id,candidate_fixture_id,disposition,reason,evidence,
               source_snapshot_id,observed_at)
           VALUES (%s,'cont_a',%s,%s,'CONTRADICTORY',%s,'{}',%s,%s) RETURNING decision_id""",
        (
            sha256_json(["contradiction", n]),
            f"a-late-{n}",
            _fixture_id(LATE, n),
            reconciliation.TEAM_CONTRADICTION,
            SNAPSHOT_A,
            LATE_KICKOFF + timedelta(days=7 * n, hours=3),
        ),
    ).fetchone()
    assert row is not None
    return row[0]


def _state(c: psycopg.Connection[Any], n: int) -> str:
    row = c.execute(
        """SELECT state FROM football.native_identity_states
           WHERE provider_code='cont_a' AND provider_match_id=%s""",
        (f"a-late-{n}",),
    ).fetchone()
    assert row is not None
    return str(row[0])


@pytest.fixture
def database() -> Iterator[str]:
    with isolated_database() as url:
        yield url


def _seeded(url: str, **options: Any) -> psycopg.Connection[Any]:
    connection = psycopg.connect(url)
    _seed(connection, late_name=options.pop("late_name", "Southampton"), **options)
    for n in range(3):
        _contradict(connection, n)
    connection.commit()
    return connection


def _evaluation(c: psycopg.Connection[Any]) -> reconciliation.PairEvaluation:
    census = {"candidates": []}
    pairs = reconciliation.discover(c, census)
    assert set(pairs) == {tuple(sorted((EARLY, LATE)))}
    (evaluation,) = reconciliation.evaluate(c, pairs, census)
    return evaluation


def test_continuity_pair_merges_and_closes_the_contradictions_it_explains(database: str) -> None:
    with _seeded(database) as c:
        assert [_state(c, n) for n in range(3)] == ["CONTRADICTED"] * 3
        assert c.execute(
            "SELECT football.native_contradiction_explained_by('cont_a','a-late-0',%s,%s)",
            (EARLY, LATE),
        ).fetchone() == (True,)
        evaluation = _evaluation(c)
        assert evaluation.contract == reconciliation.CONTINUITY_CONTRACT
        assert evaluation.reasons == [] and evaluation.eligible
        assert (evaluation.survivor, evaluation.absorbed) == (LATE, EARLY)
        assert evaluation.evidence["name_support"]["shared_words"] == ["southampton"]
        families = {row["family"] for row in evaluation.evidence["provider_continuity"]}
        assert families == {"cont_a", "cont_b"}

        result = reconciliation.run_batch(c, [evaluation], 3)

        assert result["stopped"] is None
        (applied,) = result["applied"]
        assert applied["apply"]["status"] == "APPLIED"
        assert applied["closed_contradictions"] == 3
        decision = c.execute(
            """SELECT contract,survivor_team_id,absorbed_team_id,approval_reference
               FROM football.product_team_merge_decisions WHERE disposition='MERGED'"""
        ).fetchone()
        assert decision[:3] == (reconciliation.CONTINUITY_CONTRACT, LATE, EARLY)
        assert decision[3].startswith(
            f"{reconciliation.CONTINUITY_CONTRACT}:{reconciliation.CONTINUITY_DECISION}:"
        )
        assert [_state(c, n) for n in range(3)] == ["RECONCILED"] * 3
        # Decisions stay append-only: every contradiction is still recorded.
        assert c.execute(
            """SELECT count(*) FROM football.product_provider_mapping_decisions
               WHERE disposition='CONTRADICTORY'"""
        ).fetchone() == (3,)
        # Re-planning finds nothing left to merge for this pair.
        assert reconciliation.discover(c, {"candidates": []}) == {}


def test_a_plan_is_the_same_on_parallel_read_only_connections(database: str) -> None:
    with _seeded(database) as c, psycopg.connect(database) as a, psycopg.connect(database) as b:
        c.commit()
        a.read_only = b.read_only = True
        lanes = reconciliation.PlanLanes([a, b], lambda: 2)
        checkpoint = reconciliation.PlanCheckpoint(lanes=lanes)
        parallel = reconciliation.plan(c, checkpoint=checkpoint)
        sequential = reconciliation.plan(c)
        assert checkpoint.done and parallel["pairs"] == sequential["pairs"] > 0
        assert [item.record() for item in parallel["evaluations"]] == [
            item.record() for item in sequential["evaluations"]
        ]


def test_a_merge_batch_never_rebuilds_the_whole_history(database: str) -> None:
    """12 December 2026: four whole-history reads per merge held a 30-minute batch to
    about 20 merges. Every check reads only the merging teams' history."""
    with _seeded(database) as c:
        evaluation = _evaluation(c)
        c.execute(
            """CREATE OR REPLACE FUNCTION football.product_eligible_history_at(
                   knowledge_time timestamptz)
               RETURNS TABLE(fixture_id uuid, competition_id uuid, home_team_id uuid,
                   away_team_id uuid, kickoff_at timestamptz, home_goals smallint,
                   away_goals smallint, home_xg double precision, away_xg double precision,
                   source_provider_code text, source_snapshot_id uuid,
                   source_kickoff_precision text, known_at timestamptz)
               LANGUAGE plpgsql STABLE AS
               $$ BEGIN RAISE EXCEPTION 'whole history read during a merge'; END $$"""
        )
        c.commit()
        result = reconciliation.run_batch(c, [evaluation], 3)
        assert result["stopped"] is None
        (applied,) = result["applied"]
        assert applied["apply"]["status"] == "APPLIED"
        assert applied["unit_seconds"] <= result["longest_unit_seconds"]


def test_one_provider_alone_never_merges(database: str) -> None:
    with _seeded(database, corroborated=False) as c:
        evaluation = _evaluation(c)
        assert "CONTINUITY_NO_INDEPENDENT_CORROBORATION" in evaluation.reasons
        assert not evaluation.eligible
        assert reconciliation.run_batch(c, [evaluation], 3) == {
            "applied": [],
            "stopped": None,
            "review_required": False,
            "reversals": [],
            "lock_waits": 0,
            "longest_unit_seconds": 0.0,
        }
        assert [_state(c, n) for n in range(3)] == ["CONTRADICTED"] * 3


def test_category_markers_and_renames(database: str) -> None:
    with _seeded(database, late_name="Southampton Women") as c:
        assert "CATEGORY_MARKERS_DIFFER" in _evaluation(c).reasons
    with isolated_database() as url, _seeded(url, late_name="The Saints") as c:
        # A rename shares no word: names are supporting evidence only, never required.
        evaluation = _evaluation(c)
        assert evaluation.evidence["name_support"]["shared_words"] == []
        assert evaluation.eligible


def test_interleaved_histories_are_settled_by_provider_evidence(database: str) -> None:
    # EXPAND_TEAM_IDENTITY_DISCOVERY_BEYOND_SHARED_HISTORY_V1: an overlap without a
    # shared day is decided by the same provider continuity evidence.
    with _seeded(database) as c:
        _fixture(c, _fixture_id(EARLY, 50), EARLY, OPPONENTS[6], LATE_KICKOFF + timedelta(days=3))
        c.commit()
        evaluation = _evaluation(c)
        assert evaluation.evidence["mode"] == reconciliation.INTERLEAVED_MODE
        assert evaluation.evidence["shared_days"] == 0
        assert evaluation.eligible, evaluation.reasons
    with isolated_database() as url, _seeded(url) as c:
        # A shared match day never takes the interleaved path: the shared-history
        # contract must pair the fixtures, and here it cannot.
        _fixture(c, _fixture_id(EARLY, 50), EARLY, OPPONENTS[6], LATE_KICKOFF + timedelta(hours=3))
        c.commit()
        evaluation = _evaluation(c)
        assert evaluation.evidence.get("mode") != reconciliation.INTERLEAVED_MODE
        assert not evaluation.eligible


def test_failed_after_merge_check_reverses_and_reopens(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _seeded(database) as c:
        evaluation = _evaluation(c)
        monkeypatch.setattr(reconciliation, "verify", lambda *args: ["SURVIVOR_MATCH_TWICE:1"])
        result = reconciliation.run_batch(c, [evaluation], 3)
        c.commit()
        # #1163: one failure is quarantined; the batch is not stopped for it.
        assert result["stopped"] is None and result["applied"][0]["reversed"]
        assert result["reversals"][0]["reversal_decision_ids"] == [
            result["applied"][0]["reversal_decision_id"]
        ]
        assert c.execute(
            """SELECT disposition FROM football.product_team_merge_decisions
               ORDER BY decided_at,decision_id"""
        ).fetchall() == [("MERGED",), ("REVERSED",)]
        assert [_state(c, n) for n in range(3)] == ["CONTRADICTED"] * 3


def test_a_contradiction_involving_a_third_team_is_not_explained(database: str) -> None:
    with _seeded(database) as c:
        third = UUID(int=9790)
        _team(c, third, "Third Club")
        c.execute(
            """UPDATE football.product_fixtures SET away_team_id=%s WHERE fixture_id=%s""",
            (third, _fixture_id(LATE, 0)),
        )
        assert c.execute(
            "SELECT football.native_contradiction_explained_by('cont_a','a-late-0',%s,%s)",
            (EARLY, LATE),
        ).fetchone() == (False,)
        assert c.execute(
            "SELECT football.native_contradiction_explained_by('cont_a','a-late-1',%s,%s)",
            (EARLY, LATE),
        ).fetchone() == (True,)


def test_a_duplicate_slot_the_survivor_already_held_does_not_reverse_the_merge(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Production 2026-11-30: General Caballero already held two matches on one date
    # in one competition (a 00:00 placeholder kickoff); the merge did not create it.
    held = {(COMPETITION, (LATE_KICKOFF + timedelta(days=60)).date())}
    new = {(COMPETITION, LATE_KICKOFF.date())}
    merged = {"done": False}
    real_apply = reconciliation._apply_unit

    def apply(connection: Any, unit: Any) -> Any:
        merged["done"] = True
        return real_apply(connection, unit)

    def slots(_connection: Any, team: UUID) -> set[Any]:
        return set(held) if team == LATE else set()

    monkeypatch.setattr(reconciliation, "_apply_unit", apply)
    monkeypatch.setattr(reconciliation, "duplicate_dates", slots)
    with _seeded(database) as c:
        evaluation = _evaluation(c)
        result = reconciliation.run_batch(c, [evaluation], 3)
        assert merged["done"]
        assert result["stopped"] is None
        assert result["applied"][0]["apply"]["status"] == "APPLIED"
        # Without the pre-merge slots the same state fails; a new slot always fails.
        before = reconciliation.snapshot(c)
        assert reconciliation.verify(c, LATE, EARLY, before) == ["SURVIVOR_MATCH_TWICE:1"]
        assert reconciliation.verify(c, LATE, EARLY, before, frozenset(held)) == []
        monkeypatch.setattr(reconciliation, "duplicate_dates", lambda _c, _t: held | new)
        assert reconciliation.verify(c, LATE, EARLY, before, frozenset(held)) == [
            "SURVIVOR_MATCH_TWICE:1"
        ]


def _forecast(c: psycopg.Connection[Any], fixture: UUID) -> str:
    forecast = uuid4()
    c.execute(
        """INSERT INTO football.product_forecasts
           (forecast_id,semantic_sha256,fixture_id,model_label,model_algorithm_version,
            model_artifact_sha256,created_at,football_cutoff,knowledge_cutoff,knowledge_mode,
            expected_home_goals,expected_away_goals,probabilities,score_matrix,payload_sha256,
            publication_mode,forecast_horizon,predictive_input_snapshot_sha256,
            context_snapshot_sha256,revision_reason_codes,new_information_ids)
           VALUES (%s,%s,%s,'MVP_FORECAST','test-only',%s,%s,%s,%s,'bitemporal',
                   1.2,1.1,'{}','[]',%s,'MVP_OWNER_AUTHORIZED','24H',%s,%s,
                   '["INITIAL_FORECAST"]','[]')""",
        (forecast, sha256_json(["forecast", str(forecast)]), fixture, "f" * 64,
         *[EARLY_KICKOFF - timedelta(days=1)] * 3, "1" * 64, "2" * 64, "3" * 64),
    )  # fmt: skip
    return str(forecast)


def test_scoped_snapshot_takes_only_what_the_merge_can_reach(database: str) -> None:
    """A merge's before-state covers the pair's fixtures, not the whole table (#900)."""
    with _seeded(database) as c:
        unrelated = UUID(int=9800)
        _fixture(c, unrelated, OPPONENTS[0], OPPONENTS[1], EARLY_KICKOFF + timedelta(days=1))
        reached = _forecast(c, _fixture_id(EARLY, 0))
        other = _forecast(c, unrelated)
        scoped = reconciliation.snapshot(c, [EARLY, LATE])
        assert scoped["forecast_ids"] == [reached]
        assert other in reconciliation.snapshot(c)["forecast_ids"]
        result = reconciliation.run_batch(c, [_evaluation(c)], 3)
        assert result["stopped"] is None
        assert result["applied"][0]["apply"]["status"] == "APPLIED"


def test_a_unit_refused_at_commit_stays_held_and_the_batch_goes_on(database: str) -> None:
    """A deferred backstop refusing the COMMIT rolls back that unit only (#900)."""
    with _seeded(database) as c:
        c.execute(
            """CREATE FUNCTION pg_temp.refuse() RETURNS trigger LANGUAGE plpgsql AS $$
               BEGIN RAISE EXCEPTION 'would be hidden with its dependents (RESULT_STRANDED)'
                     USING ERRCODE = 'check_violation'; END $$;
               CREATE CONSTRAINT TRIGGER refuse_merge AFTER INSERT
                   ON football.product_team_merge_decisions
                   DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
                   EXECUTE FUNCTION pg_temp.refuse()"""
        )
        c.commit()
        result = reconciliation.run_batch(c, [_evaluation(c)], 3)
        assert result["stopped"] is None
        (refused,) = result["applied"]
        assert refused["apply"]["status"] == "REFUSED_AT_COMMIT"
        assert not refused["apply"]["applied"]
        assert "RESULT_STRANDED" in refused["apply"]["reason"]
        assert c.execute(
            "SELECT count(*) FROM football.product_team_merge_decisions"
        ).fetchone() == (0,)
        assert [_state(c, n) for n in range(3)] == ["CONTRADICTED"] * 3


def test_merged_pairs_are_restated_between_merge_roots(database: str) -> None:
    with _seeded(database) as c:
        reconciliation.run_batch(c, [_evaluation(c)], 3)
        third = UUID("00000000-0000-4000-8000-0000000000f3")
        _team(c, third, "Southampton Town")
        pair = tuple(sorted((EARLY, LATE)))
        census = {"candidates": [{"teams": [str(t) for t in pair]}]}
        # The census still finds the stored pair; it is already merged, so it is settled.
        assert reconciliation.discover(c, census) == {}
        # A candidate naming the absorbed team is evaluated against its survivor.
        absorbed = tuple(sorted((EARLY, third)))
        assert reconciliation.discover(c, {"candidates": []}, [absorbed]) == {
            tuple(sorted((LATE, third))): 0
        }


THIRD = UUID(int=9704)  # a later candidate for the club EARLY was merged into
FOURTH = UUID(int=9705)


def _merged(c: psycopg.Connection[Any], third_name: str = "Southampton") -> str:
    """EARLY merged into LATE, and a third team with no merge history."""
    reconciliation.run_batch(c, [_evaluation(c)], 3)
    _team(c, THIRD, third_name)
    row = c.execute(
        "SELECT decision_id::text FROM football.product_team_merge_decisions"
    ).fetchone()
    assert row is not None
    return str(row[0])


def test_a_clean_lineage_root_may_survive_a_later_merge(database: str) -> None:
    with _seeded(database) as c:
        decision = _merged(c)
        assert reconciliation.merge_lineage(c, LATE) == [(decision, EARLY)]
        assert reconciliation.merge_lineage(c, EARLY) is None  # absorbed
        assert reconciliation.merge_lineage(c, THIRD) == []
        pair = (LATE, THIRD)
        # The earlier merge no longer blocks the pair categorically.
        assert reconciliation.merge_lineage_holds(c, pair, LATE) == ([], (decision,))
        # The lineage root survives: existing redirects are never re-pointed.
        assert reconciliation._survivor(c, pair) == (LATE, [])
        assert reconciliation.merge_lineage_holds(c, pair, THIRD)[0] == [
            f"LINEAGE_ROOT_NOT_SURVIVOR:{LATE}"
        ]
        # A team that was absorbed still holds as an earlier merge decision.
        assert reconciliation.merge_lineage_holds(c, (EARLY, THIRD), THIRD)[0] == [
            f"EARLIER_MERGE_DECISION:{EARLY}"
        ]


def test_a_later_merge_is_checked_against_every_absorbed_member(database: str) -> None:
    with _seeded(database) as c:
        _merged(c)
        early = EARLY_KICKOFF + timedelta(hours=1)
        # THIRD holds a copy of a match only the absorbed EARLY holds: the root's
        # gate would not pair it, so the merged club would hold the match twice.
        _fixture(c, _fixture_id(THIRD, 0), THIRD, OPPONENTS[0], early)
        holds, _ = reconciliation.merge_lineage_holds(c, (LATE, THIRD), LATE)
        assert holds == [f"LINEAGE_UNPAIRED_MEMBER_MATCH:{EARLY}:1"]
        # Two teams that played each other are never one club.
        _fixture(c, _fixture_id(THIRD, 1), THIRD, EARLY, early + timedelta(days=60))
        holds, _ = reconciliation.merge_lineage_holds(c, (LATE, THIRD), LATE)
        assert f"LINEAGE_MEMBERS_MEET:{EARLY}:{THIRD}" in holds
    with isolated_database() as url, _seeded(url) as c:
        _merged(c, "Southampton Women")
        holds, _ = reconciliation.merge_lineage_holds(c, (LATE, THIRD), LATE)
        assert holds == [f"LINEAGE_CATEGORY_MARKERS_DIFFER:{EARLY}"]


def test_reversed_and_competing_lineages_stay_held(database: str) -> None:
    with _seeded(database) as c:
        _merged(c)
        _team(c, FOURTH, "Southampton")
        # A second clean root: joining two lineages would re-point a redirect.
        c.execute(
            """INSERT INTO football.product_team_merge_decisions (disposition,survivor_team_id,
                   absorbed_team_id,evidence,evidence_sha256,approval_reference)
               VALUES ('MERGED',%s,%s,%s,%s,'test')""",
            (
                THIRD,
                FOURTH,
                Jsonb(
                    {"contract": "ProductTeamMergeV1", "gate": {"passed": True}, "thresholds": {}}
                ),
                "e" * 64,
            ),
        )
        assert reconciliation.merge_lineage_holds(c, (LATE, THIRD), LATE)[0] == [
            "MULTIPLE_LINEAGE_ROOTS"
        ]
        assert reconciliation._survivor(c, (LATE, THIRD)) == (None, ["MULTIPLE_LINEAGE_ROOTS"])
        # A reversed merge keeps both of its teams held.
        reconciliation.team_merge.reverse_merge(c, EARLY, "test reversal", confirm=True)
        holds, lineage = reconciliation.merge_lineage_holds(c, (EARLY, LATE), LATE)
        assert holds == [f"EARLIER_MERGE_DECISION:{EARLY}", f"EARLIER_MERGE_DECISION:{LATE}"]
        assert lineage == ()


def test_apply_revalidates_the_lineage_under_the_fence(database: str) -> None:
    with _seeded(database) as c:
        decision = _merged(c)
        pair = (LATE, THIRD)
        evaluation = reconciliation.PairEvaluation(
            pair,
            contract=reconciliation.SHARED_POLICY,
            status="ELIGIBLE",
            survivor=LATE,
            absorbed=THIRD,
            evidence_sha256="f" * 64,
            lineage=(decision,),
        )
        assert reconciliation._approval(evaluation).startswith(
            f"{reconciliation.LINEAGE_DECISION}:"
        )
        assert reconciliation.PairEvaluation.from_record(evaluation.record()) == evaluation
        # The lineage the plan saw is gone: the merge is refused, nothing is written.
        reconciliation.team_merge.reverse_merge(c, EARLY, "test reversal", confirm=True)
        result = reconciliation.apply(c, evaluation)
        assert result["status"] == "REFUSED_LINEAGE_CHANGED" and not result["applied"]
        assert c.execute(
            """SELECT count(*) FROM football.product_team_merge_decisions
               WHERE absorbed_team_id=%s""",
            (THIRD,),
        ).fetchone() == (0,)


def test_a_split_provider_team_proposes_its_canonical_duplicates(database: str) -> None:
    from football.product import schedule_corroboration

    with psycopg.connect(database) as c:
        _seed(c, late_name="Southampton")
        c.execute(
            """INSERT INTO football.product_provider_competition_alignments
                   (provider_code, provider_competition_id, status, reason, evidence)
               VALUES ('soccerway', 'TstSplit', 'ALIGNED', 'ALIGNED', %s)""",
            (Jsonb({"canonical_duplicate_team_groups": {"pS": [str(LATE), str(EARLY)]}}),),
        )
        c.commit()
        pair = tuple(sorted((EARLY, LATE)))
        assert schedule_corroboration.split_team_pairs(c) == [pair]
        assert reconciliation.discover(c, {"candidates": []}) == {}
        proposed = schedule_corroboration.split_team_pairs(c)
        assert set(reconciliation.discover(c, {"candidates": []}, proposed)) == {pair}


def _failed_merge(c: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> UUID:
    """Merge EARLY into LATE and fail its after-merge check; returns the reversal."""
    with monkeypatch.context() as patch:
        patch.setattr(reconciliation, "verify", lambda *args: ["RESULTS_HIDDEN:1"])
        result = reconciliation.run_batch(c, [_evaluation(c)], 3)
    c.commit()
    return UUID(result["applied"][0]["reversal_decision_id"])


def _eligible(*teams: UUID, group: str | None = None) -> reconciliation.PairEvaluation:
    item = reconciliation.PairEvaluation(teams, contract="ProductTeamMergeV1", status="ELIGIBLE")
    item.survivor, item.absorbed, item.group = teams[0], teams[1], group
    return item


def test_a_reversed_merge_is_quarantined_across_restarts_routes_and_workers(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1163: the failed pair, and any route that rejoins it, stays held from every
    plan and batch, on any connection, until the owner releases that reversal."""
    third, fourth, fifth = UUID(int=9790), UUID(int=9791), UUID(int=9792)
    with _seeded(database) as c:
        for team, name in ((third, "Third"), (fourth, "Fourth"), (fifth, "Fifth")):
            _team(c, team, name)
        c.commit()
        reversal = _failed_merge(c, monkeypatch)
    # A new connection (a restarted or second worker) reads the same quarantine.
    with psycopg.connect(database) as c:
        (held,) = reconciliation.quarantined_merges(c)
        assert (held.reversal, {held.survivor, held.absorbed}) == (reversal, {EARLY, LATE})
        assert "RESULTS_HIDDEN:1" in held.reason
        direct = _eligible(LATE, EARLY)
        # Another grouping: EARLY into THIRD, then THIRD into LATE, makes them one club.
        route = [_eligible(third, EARLY), _eligible(LATE, third)]
        unrelated = _eligible(fourth, fifth)
        plan = [direct, *route, unrelated]
        assert reconciliation.hold_quarantined(c, plan) == [held]
        hold = f"{reconciliation.QUARANTINE_HOLD}:{reversal}"
        assert all(item.status == "HELD" and hold in item.reasons for item in [direct, *route])
        assert unrelated.eligible
        # A stale plan from before the failure is held at execution, not applied.
        result = reconciliation.run_batch(c, [_eligible(LATE, EARLY), _eligible(fourth, fifth)], 5)
        c.commit()
        statuses = [row["apply"]["status"] for row in result["applied"]]
        assert statuses[0] == "HELD_QUARANTINED" and result["applied"][0]["apply"][
            "reversal_decision_id"
        ] == str(reversal)
        assert c.execute(
            """SELECT count(*) FROM football.product_team_merge_decisions
               WHERE absorbed_team_id=%s AND disposition='MERGED'""",
            (EARLY,),
        ).fetchone() == (1,), "the failed pair was never merged again"
        # The owner's release lets a fresh plan judge the pair again; nothing else does.
        again = [_eligible(LATE, EARLY), _eligible(third, EARLY)]
        assert reconciliation.hold_quarantined(c, again, frozenset({reversal})) == []
        assert all(item.eligible for item in again)
        assert reconciliation.quarantined_merges(c, frozenset({uuid4()})) == [held]


def test_a_released_pair_that_fails_again_is_quarantined_again(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _seeded(database) as c:
        first = _failed_merge(c, monkeypatch)
        # The re-entry after an owner's release merges again and fails its check again.
        c.execute(
            """INSERT INTO football.product_team_merge_decisions (disposition,survivor_team_id,
                   absorbed_team_id,evidence,evidence_sha256,approval_reference)
               VALUES ('MERGED',%s,%s,%s,%s,'re-entry')""",
            (
                LATE,
                EARLY,
                Jsonb(
                    {"contract": "ProductTeamMergeV1", "gate": {"passed": True}, "thresholds": {}}
                ),
                "f" * 64,
            ),
        )
        reason = "ProductTeamMergeV1 after-merge check failed: RESULTS_HIDDEN:1"
        second = UUID(
            reconciliation.team_merge.reverse_merge(c, EARLY, reason, confirm=True)["decision_id"]
        )
        assert first != second
        held = reconciliation.quarantined_merges(c, frozenset({first}))
        assert [item.reversal for item in held] == [second]
        # Ordinary reversals (an owner's undo) are not quarantined.
        assert all("after-merge check failed" in item.reason for item in held)


def test_an_owner_held_pair_is_never_merged_by_plan_route_or_stale_plan(database: str) -> None:
    """The owner's hold (team_merge_holds.json) works like a quarantine with no
    merge before it: the pair and any route joining it are held from every plan, and a
    plan made before the hold is refused at apply."""
    third, fourth, fifth = UUID(int=9790), UUID(int=9791), UUID(int=9792)
    holds = [reconciliation.OwnerHeldPair(LATE, EARLY, "owner instruction")]
    with _seeded(database) as c:
        for team, name in ((third, "Third"), (fourth, "Fourth"), (fifth, "Fifth")):
            _team(c, team, name)
        c.commit()
        direct = _eligible(LATE, EARLY)
        route = [_eligible(third, EARLY), _eligible(LATE, third)]
        unrelated = _eligible(fourth, fifth)
        assert reconciliation.hold_owner_pairs(c, [direct, *route, unrelated], holds) == holds
        hold = f"{reconciliation.OWNER_HOLD}:{EARLY}"
        assert all(item.status == "HELD" and hold in item.reasons for item in [direct, *route])
        assert unrelated.eligible
        # The repository's holds are read from the versioned file.
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(reconciliation, "owner_held_pairs", lambda path=None: holds)
        try:
            # A stale plan from before the hold: refused at apply, nothing written.
            result = reconciliation.run_batch(c, [_eligible(LATE, EARLY)], 5)
            c.commit()
        finally:
            monkeypatch.undo()
        [record] = result["applied"]
        assert record["apply"]["status"] == "REFUSED_OWNER_HOLD"
        assert record["apply"]["applied"] is False
        assert c.execute(
            """SELECT count(*) FROM football.product_team_merge_decisions
               WHERE absorbed_team_id=%s""",
            (EARLY,),
        ).fetchone() == (0,)
        # Merging EARLY into a third team is not refused on its own; joining that
        # club to LATE afterwards is.
        assert reconciliation.owner_hold_refusal(c, third, EARLY, holds) is None
        assert reconciliation.owner_hold_refusal(c, EARLY, LATE, holds) == holds[0]


def test_the_owner_hold_file_is_valid_and_fails_closed(tmp_path: Any) -> None:
    held = reconciliation.owner_held_pairs()
    assert {frozenset((pair.survivor, pair.absorbed)) for pair in held} == {
        frozenset(
            (
                UUID("e06e311d-646c-5445-a3bf-2c1c72bcc0a3"),
                UUID("1d1d4020-3069-57f9-8d1e-ca75a6285005"),
            )
        ),
        frozenset(
            (
                UUID("358f6332-0798-53dd-b142-c89877926064"),
                UUID("3db90750-7473-5fab-bb6b-6c1c06758676"),
            )
        ),
        frozenset(
            (
                UUID("9376878c-c8b8-512f-9d8a-49f5df66f1c1"),
                UUID("8f4ff490-9671-51ec-b77b-0af83223dcbe"),
            )
        ),
    }
    broken = tmp_path / "holds.json"
    broken.write_text(
        json.dumps({"version": 1, "holds": [{"teams": [str(EARLY), str(LATE)], "reference": " "}]})
    )
    with pytest.raises(ValueError):
        reconciliation.owner_held_pairs(broken)
