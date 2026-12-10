import io
import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID

import pytest
from football.product import fixture_duplicate_audit
from football.product.competition_structure import RoundStructure, normalize_round
from football.product.fixture_duplicate_audit import (
    _clusters,
    _possible_pair,
    _structured_round_pair,
)
from psycopg import Connection


def test_audit_keeps_candidate_links_in_one_cluster_without_pairwise_assumptions() -> None:
    first, second, third, fourth, fifth = (UUID(int=value) for value in range(1, 6))
    assert list(_clusters({(first, second), (third, second), (fourth, fifth)})) == [
        [first, second, third],
        [fourth, fifth],
    ]


def test_candidate_discovery_includes_season_mismatch_and_distant_same_round() -> None:
    start = datetime(2026, 11, 15, tzinfo=UTC)
    left = {
        "competition_id": UUID(int=1),
        "season_id": UUID(int=2),
        "kickoff_at": start,
        "round_name": "11",
    }
    right = {
        **left,
        "season_id": UUID(int=3),
        "kickoff_at": start + timedelta(hours=25),
    }
    window = timedelta(days=7)
    assert _possible_pair(left, right, window)
    right.update(kickoff_at=start + timedelta(days=50), season_id=left["season_id"])
    right["round_name"] = "Regular Season - 11"
    assert _possible_pair(left, right, window)
    right["round_name"] = "Regular Season - 12"
    assert not _possible_pair(left, right, window)


def _semantic_pair(left: dict[str, object], right: dict[str, object]) -> bool:
    labels = [left["round_name"], right["round_name"]]
    rounds: dict[str | None, RoundStructure] = {
        label: normalize_round(label) for label in labels if isinstance(label, str)
    }
    return _structured_round_pair(left, right, rounds)


def test_semantic_round_pairs_preserve_edition_stage_leg_and_group() -> None:
    left: dict[str, object] = {
        "competition_id": UUID(int=1),
        "season_id": UUID(int=2),
        "round_name": "Clausura - Round 21",
    }
    right = {**left, "round_name": "Clausura Jornada 21"}
    assert _semantic_pair(left, right)
    assert not _semantic_pair(left, dict(right, season_id=UUID(int=3)))
    assert not _semantic_pair(left, dict(right, competition_id=UUID(int=3)))
    for different_round in ("Apertura - 21", "Jornada 21", "Clausura Round 22"):
        assert not _semantic_pair(left, dict(right, round_name=different_round))
    assert _semantic_pair(
        dict(left, round_name="Quarterfinals - First Leg"),
        dict(right, round_name="1/4 Finals Leg 1"),
    )
    assert not _semantic_pair(
        dict(left, round_name="Quarterfinals - First Leg"),
        dict(right, round_name="1/4 Finals Leg 2"),
    )
    assert not _semantic_pair(
        dict(left, round_name="Group A - Round 21"), dict(right, round_name="Group B - Jornada 21")
    )


def test_structured_only_links_keep_existing_proof_clusters_separate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = datetime(2026, 9, 1, tzinfo=UTC)
    context = {
        "competition_id": UUID(int=1),
        "season_id": UUID(int=2),
        "home_team_id": UUID(int=3),
        "away_team_id": UUID(int=4),
    }
    first, second, third = (UUID(int=value) for value in range(5, 8))
    rows = [
        dict(context, fixture_id=first, kickoff_at=start, round_name="Round 20"),
        dict(
            context,
            fixture_id=second,
            kickoff_at=start + timedelta(days=1),
            round_name="Clausura - Round 21",
        ),
        dict(
            context,
            fixture_id=third,
            kickoff_at=start + timedelta(days=50),
            round_name="Clausura Jornada 21",
        ),
    ]
    monkeypatch.setattr(fixture_duplicate_audit, "_fixture_rows", lambda *_: iter(rows))
    output = io.StringIO()
    counts: Counter[str] = Counter()
    edges = set(
        fixture_duplicate_audit._occurrence_pairs(
            Mock(spec=Connection), 500, timedelta(days=7), counts, output
        )
    )
    assert list(_clusters(edges)) == [[first, second]]
    assert counts["structured_round_candidates"] == 1
    record = json.loads(output.getvalue())
    assert record["kind"] == "round_candidate"
    assert [member["fixture_id"] for member in record["members"]] == [str(second), str(third)]
    assert record["members"][0]["round_structure"]["raw"] == "Clausura - Round 21"


def test_similar_names_transliteration_plurals_abbreviations_and_negatives() -> None:
    from football.product.domain import normalize_team_name, similar_names

    assert similar_names(
        {normalize_team_name("Ghazl El Mahallah")},
        {normalize_team_name("Ghazl Al Mahalla")},
    )
    assert similar_names(
        {normalize_team_name("Grasshoppers")},
        {normalize_team_name("Grasshopper")},
    )
    assert similar_names(
        {normalize_team_name("Jong PSV")},
        {normalize_team_name("PSV II")},
    )
    assert similar_names(
        {normalize_team_name("Eintracht Braunschw. II")},
        {normalize_team_name("Braunschweig U23")},
    )
    assert similar_names(
        {normalize_team_name("C.S. Cartaginés")},
        {normalize_team_name("CS Cartagines")},
    )
    assert not similar_names(
        {normalize_team_name("Point Fortin")},
        {normalize_team_name("La Horquetta")},
    )
    assert not similar_names(
        {normalize_team_name("Al Ahly")},
        {normalize_team_name("Al Masry")},
    )


def test_shared_team_same_day_resolves_triggering_egypt_transliteration_case() -> None:
    from football.product import fixture_duplicate_reports as reports
    from football.product.fixture_same_event import Facts, Member

    comp_id = UUID("c414d3cc-cf5d-5907-b5e7-64e5db073072")
    season_id = UUID("909ce104-eaa1-5858-8113-3e80e8767bec")
    kickoff = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)
    al_ahly = UUID("2fc90442-02d6-5c54-b5cc-ddf089074f54")
    ghazl_al = UUID("80c1c210-8b0c-5f30-99b9-40e91639e6bd")
    ghazl_el = UUID("82be8d76-1760-5629-9220-8b8fb575fef6")

    def make_member(
        fid: str, home_id: UUID, home: str, id_status: str, prov: str, rnd: str | None
    ) -> Member:
        return Member(
            fixture_id=UUID(fid),
            competition_id=comp_id,
            competition="Premier League",
            kickoff_at=kickoff,
            home_team_id=home_id,
            home=home,
            away_team_id=al_ahly,
            away="Al Ahly",
            status="SCHEDULED",
            home_score=None,
            away_score=None,
            result_score_basis="UNKNOWN",
            identity_status=id_status,
            resolution_status=None,
            resolution_version=None,
            representative_fixture_id=None,
            has_history=False,
            reversed=False,
            kickoff_precision="EXACT",
            providers=(prov,),
            round_name=rnd,
            season_id=season_id,
        )

    sw = make_member(
        "cac0a43a-ead1-57b2-8e33-ecc88ea5482b",
        ghazl_el,
        "Ghazl El Mahallah",
        "PROVISIONAL",
        "soccerway",
        None,
    )
    pitch = make_member(
        "d3c37e21-5c35-5e4e-826e-9f7c5f561c24",
        ghazl_al,
        "Ghazl Al Mahalla",
        "VERIFIED",
        "pitchapi",
        None,
    )
    fotmob = make_member(
        "e63513fb-2939-51ab-99de-8641686565c4",
        ghazl_al,
        "Ghazl Al Mahalla",
        "PROVISIONAL",
        "fotmob",
        "10",
    )

    support = {
        m.fixture_id: {
            "competition_root": comp_id,
            "competition_type": "LEAGUE",
            "season_id": season_id,
            "canonical_home": m.home_team_id,
            "canonical_away": m.away_team_id,
            "home_aliases": [],
            "away_aliases": [],
            "servable": True,
        }
        for m in (sw, pitch, fotmob)
    }
    evidence = reports.Evidence(
        members=[sw, pitch, fotmob],
        support=support,
        facts=Facts({}, {}, set(), {}),
        moved=set(),
        meetings=set(),
        reschedules={},
    )
    blockers, proofs = reports._kickoff_proof(evidence)
    assert blockers == []
    assert "SHARED_TEAM_SAME_DAY" in proofs
    assert reports._blockers(evidence) == []
    assert reports._recommend([sw, pitch, fotmob]).fixture_id == pitch.fixture_id


class _FakeCursor:
    def __init__(self, captured: list[dict[str, object]]) -> None:
        self._captured = captured

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, _sql: object, params: dict[str, object] | None = None) -> "_FakeCursor":
        if params is not None:
            self._captured.append(params)
        return self

    def fetchall(self) -> list[object]:
        return []


class _FakeConn:
    def __init__(self, captured: list[dict[str, object]]) -> None:
        from psycopg.pq import TransactionStatus

        self._captured = captured
        self.info = type("Info", (), {"transaction_status": TransactionStatus.IDLE})()

    def transaction(self) -> object:
        from contextlib import nullcontext

        return nullcontext()

    def cursor(self, **_kw: object) -> _FakeCursor:
        return _FakeCursor(self._captured)

    def execute(self, _sql: str, _params: object = None) -> object:
        class _Res:
            def fetchone(self_inner) -> tuple[datetime, datetime]:
                t = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)
                return (t, t)

            def fetchall(self_inner) -> list[tuple[UUID, UUID]]:
                return [(UUID(int=1), UUID(int=2))]

        return _Res()

    def commit(self) -> None:
        pass


def test_matchday_integrity_passes_required_fixtures_params_and_date_correction_rechecks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from football.product import fixture_date_correction, matchday_integrity

    captured_params: list[dict[str, object]] = []
    conn = _FakeConn(captured_params)
    comp_root = UUID(int=99)
    res = matchday_integrity.consolidate_awaiting_same_day_twins(
        conn,  # type: ignore[arg-type]
        [UUID(int=10)],
        competition_root=comp_root,
        apply=False,
    )
    assert res == []
    assert captured_params and captured_params[0]["competition_root"] == comp_root
    assert captured_params[0]["anchor_teams"] == [UUID(int=1), UUID(int=2)]

    summary = fixture_date_correction._Summary()
    monkeypatch.setattr(
        matchday_integrity,
        "consolidate_awaiting_same_day_twins",
        lambda *_a, **_kw: [
            {"survivor_id": str(UUID(int=10)), "fixture_ids": [UUID(int=10), UUID(int=11)]}
        ],
    )
    fixture_date_correction._consolidate_relocated_duplicates(conn, UUID(int=10), summary)  # type: ignore[arg-type]
    assert summary.duplicates_consolidated == 1
    assert UUID(int=11) in summary.remediated_ids


def test_promesas_reserve_marker_and_impossible_schedule_remediation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from zoneinfo import ZoneInfo

    from football.product import fixture_date_correction
    from football.product.external_match_context import name_form

    assert "RESERVE" in name_form("Burgos Promesas").markers
    assert "RESERVE" in name_form("Burgos CF B").markers

    t = datetime(2026, 12, 10, 17, 0, tzinfo=UTC)
    rows = [
        {
            "fixture_id": UUID(int=201),
            "kickoff_at": t,
            "status": "SCHEDULED",
            "home_score": None,
            "competition_id": UUID(int=1),
            "competition_name": "Pro League",
            "home_name": "Al-Nassr",
            "away_name": "Al-Hilal",
            "identity_status": "VERIFIED",
            "quarantined": False,
            "official_in_force": False,
        },
        {
            "fixture_id": UUID(int=202),
            "kickoff_at": t,
            "status": "SCHEDULED",
            "home_score": None,
            "competition_id": UUID(int=1),
            "competition_name": "Pro League",
            "home_name": "Al-Faisaly FC",
            "away_name": "Al Riyadh",
            "identity_status": "VERIFIED",
            "quarantined": False,
            "official_in_force": False,
        },
    ]
    fake_found = [
        {
            "fixture_id": UUID(int=201),
            "soccerway_covered": True,
            "twin_id": None,
            "twin_kickoff_at": None,
            "conflict_id": UUID(int=301),
            "conflict_kickoff_at": t + timedelta(hours=3),
            "has_dependents": False,
        },
        {
            "fixture_id": UUID(int=202),
            "soccerway_covered": True,
            "twin_id": None,
            "twin_kickoff_at": None,
            "conflict_id": UUID(int=302),
            "conflict_kickoff_at": t - timedelta(hours=4),
            "has_dependents": True,
        },
    ]

    class _Cur:
        def __enter__(self) -> "_Cur":
            return self

        def __exit__(self, *_a: object) -> None:
            return None

        def execute(self, *_a: object, **_kw: object) -> "_Cur":
            return self

        def fetchall(self) -> list[dict[str, object]]:
            return fake_found

    conn = _FakeConn([])
    monkeypatch.setattr(conn, "cursor", lambda **_kw: _Cur())
    summary = fixture_date_correction._Summary()
    handled = fixture_date_correction._remediate_uncorroborated_schedule_conflicts(
        conn,  # type: ignore[arg-type]
        rows,
        ZoneInfo("UTC"),
        apply=False,
        summary=summary,
    )
    assert handled == {UUID(int=201), UUID(int=202)}
    assert summary.incorrectly_dated_identified == 2
    assert summary.statuses_corrected == 2
    assert summary.awaiting_evidence == 1
    assert [r["action"] for r in summary.relocations] == ["QUARANTINED", "POSTPONED"]


def test_verified_aliases_spanish_reserve_phrases_and_elsewhere_not_played() -> None:
    from football.product import fixture_duplicate_reports as reports
    from football.product.domain import normalize_team_name, similar_names
    from football.product.external_match_context import name_form

    assert similar_names(
        {normalize_team_name("Hapoel Katamon")},
        {normalize_team_name("Hapoel Jerusalem FC")},
    )
    assert similar_names(
        {normalize_team_name("Dep. Fabril")},
        {normalize_team_name("Deportivo La Coruña II")},
    )
    assert similar_names(
        {normalize_team_name("Sevilla Atletico")},
        {normalize_team_name("Sevilla FC B")},
    )
    assert similar_names(
        {normalize_team_name("TRA United")},
        {normalize_team_name("Tabora United")},
    )
    assert "RESERVE" in name_form("Dep. Fabril").markers
    assert "RESERVE" in name_form("Sevilla Atletico").markers
    assert "RESERVE" not in name_form("Atletico Madrid").markers
    assert "POSTPONED" in reports._ELSEWHERE


def test_global_reconciliation_checkpoint_resumable_and_manifest_valid(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import sys
    from datetime import date

    from football.product import (
        fixture_date_correction,
        global_reconciliation,
        matchday_integrity,
    )

    # 1. Competition-scoped _consolidate_relocated_duplicates forwards competition_root
    seen_roots: list[object] = []

    def fake_twins(_c: object, _ids: object, **kw: object) -> list[dict[str, object]]:
        seen_roots.append(kw.get("competition_root"))
        return []

    monkeypatch.setattr(matchday_integrity, "consolidate_awaiting_same_day_twins", fake_twins)
    comp_root = UUID(int=77)
    fixture_date_correction._consolidate_relocated_duplicates(
        _FakeConn([]),
        UUID(int=10),
        fixture_date_correction._Summary(),
        competition_root=comp_root,  # type: ignore[arg-type]
    )
    assert seen_roots == [comp_root]

    # 2. Checkpointed, resumable, idempotent global reconciliation
    days = [date(2026, 12, 10), date(2026, 12, 9), date(2026, 12, 8)]
    monkeypatch.setattr(global_reconciliation, "discover_candidate_days", lambda *_a, **_kw: days)
    monkeypatch.setattr(
        global_reconciliation,
        "reconcile_matchday",
        lambda _c, d, **_kw: {
            "date": d.isoformat(),
            "fixtures_examined": 5,
            "incorrectly_dated_identified": 1,
            "relocated": 0,
            "date_duplicates_consolidated": 0,
            "statuses_corrected": 1,
            "duplicates_resolved": 1,
            "dispositions": {"RESOLVED": 1},
            "remaining_count": 0,
            "errors": [],
        },
    )
    ckpt = tmp_path / "checkpoint.json"
    conn = _FakeConn([])
    first = global_reconciliation.run_global_reconciliation(
        conn,
        checkpoint_path=ckpt,
        batch_days=2,
        apply=True,  # type: ignore[arg-type]
    )
    assert first["status"] == "IN_PROGRESS"
    assert first["completed_days"] == 2
    assert first["remaining_days"] == 1
    second = global_reconciliation.run_global_reconciliation(
        conn,
        checkpoint_path=ckpt,
        batch_days=2,
        apply=True,  # type: ignore[arg-type]
    )
    assert second["status"] == "COMPLETED"
    assert second["completed_days"] == 3
    assert second["remaining_days"] == 0
    third = global_reconciliation.run_global_reconciliation(
        conn,
        checkpoint_path=ckpt,
        batch_days=2,
        apply=True,  # type: ignore[arg-type]
    )
    assert third["status"] == "COMPLETED"
    assert third["batch_processed"] == 0

    # 3. Validate the PR's post-deployment operation manifest
    worktree_root = Path(__file__).resolve().parents[3]
    if str(worktree_root) not in sys.path:
        sys.path.insert(0, str(worktree_root))
    from scripts import release_operations

    manifest_path = (
        worktree_root
        / "infrastructure"
        / "release"
        / "operations"
        / "unified-fixture-dedup-reconciliation.json"
    )
    ops = release_operations.parse_manifest(manifest_path.read_text(encoding="utf-8"), set())
    assert len(ops) == 1
    release_operations.validate_new_declaration(ops[0])
    assert ops[0]["handler"] == release_operations.GLOBAL_RECONCILIATION_HANDLER
