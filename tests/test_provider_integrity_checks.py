"""One test per provider integrity check, on football.json mirror fixtures."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from football.product.provider_integrity import checks, engine, policies
from football.product.provider_integrity.checks import (
    DATABASE,
    FULL,
    OFFICIAL,
    OTHER_FIXTURE,
    RAW,
    SAME_FIXTURE,
    TRIAL,
    VERIFICATION,
    Context,
    IndependentValue,
    Record,
)
from football.product.provider_integrity.openfootball import raw_entries, trial_records

POLICY = policies.load_policy(Path(policies.POLICY_V1))
NOW = datetime(2026, 12, 3, tzinfo=UTC)
HOME, AWAY = uuid4(), uuid4()


def _context(mode: str = FULL) -> Context:
    return Context(POLICY, mode, NOW, "openfootball-product-v2")


def _mirror(tmp_path: Path, season: str, name: str, matches: list[dict[str, Any]]) -> Path:
    path = tmp_path / season / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"name": "Test League", "matches": matches}))
    return path


def _match(
    day: str,
    home: str = "Home FC",
    away: str = "Away FC",
    ft: list[int] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    return {"date": day, "team1": home, "team2": away, "score": {"ft": ft or [2, 1]}, **extra}


def _records(tmp_path: Path, season: str, name: str, matches: list[dict[str, Any]]) -> list[Record]:
    path = _mirror(tmp_path, season, name, matches)
    source = f"{season}/{name}"
    entries = raw_entries(path, source, "a" * 40)
    records = []
    for index, entry in entries.items():
        assert entry.parsed_kickoff is not None and entry.score() is not None
        records.append(
            Record(
                provider="openfootball",
                subject_kind="MATCH_MAPPING",
                subject_id=str(uuid4()),
                native_id=f"{source}#{index}",
                source_path=source,
                fixture_id=uuid4(),
                kickoff_at=entry.parsed_kickoff,
                precision=entry.parsed_precision,
                home_goals=entry.home_goals,
                away_goals=entry.away_goals,
                home_team=HOME,
                away_team=AWAY,
                eligible=True,
                raw=entry,
                raw_status="RETAINED",
                recorded_parser="openfootball-product-v2",
            )
        )
    return records


def _one(tmp_path: Path, day: str = "2025-11-08", **extra: Any) -> Record:
    return _records(tmp_path, "2025-26", "en.3.json", [_match(day, **extra)])[0]


def _value(
    record: Record,
    provider: str = "football_data_uk",
    score: tuple[int, int] = (1, 0),
    derivation: str = RAW,
    relation: str = SAME_FIXTURE,
    minutes: int = 0,
    days: int = 0,
    **extra: Any,
) -> IndependentValue:
    assert record.kickoff_at is not None
    return IndependentValue(
        provider=provider,
        reference=str(uuid4()),
        relation=relation,
        derivation=derivation,
        kickoff_at=record.kickoff_at + timedelta(minutes=minutes, days=days),
        precision="EXACT",
        home_goals=score[0],
        away_goals=score[1],
        **extra,
    )


def test_policy_v1_loads_and_rejects_an_unordered_health_list() -> None:
    assert POLICY.version == 1
    assert POLICY.independent("openfootball", "football_data_uk")
    assert not POLICY.independent("openfootball", "fotmob")  # UNKNOWN counts as dependent
    cause = POLICY.root_cause("SCORE_CONTRADICTION", "2025-26/en.3.json")
    assert cause is not None and cause.key == "UPSTREAM_2025_26_EN3_EN4_RESULT_BLOCK"
    body = json.loads(Path(policies.POLICY_V1).read_text())
    body["health_rules"].reverse()
    with pytest.raises(ValueError, match="order"):
        policies.Policy.of(body)


def test_score_contradiction_is_suspected_in_full_and_confirmed_only_from_raw(
    tmp_path: Path,
) -> None:
    record = _one(tmp_path, time="15:00")
    record.independent = [_value(record, derivation=DATABASE)]
    [full] = checks.score_contradiction(record, _context())
    assert (full.status, full.flags, full.layer) == ("SUSPECTED", ("SCORE",), "UPSTREAM")
    [database_only] = checks.score_contradiction(record, _context(VERIFICATION))
    assert database_only.status == "SUSPECTED"
    record.independent = [_value(record)]
    [confirmed] = checks.score_contradiction(record, _context(VERIFICATION))
    assert confirmed.status == "CONFIRMED"
    # A dependent (UNKNOWN) raw source never confirms.
    record.independent = [_value(record, provider="fotmob")]
    assert checks.score_contradiction(record, _context(VERIFICATION))[0].status == "SUSPECTED"
    # An accepted official result confirms on its own.
    record.independent = [_value(record, provider="official_efl", relation=OFFICIAL)]
    assert checks.score_contradiction(record, _context(VERIFICATION))[0].status == "CONFIRMED"


def test_score_contradiction_disputed_and_refuted(tmp_path: Path) -> None:
    record = _one(tmp_path, time="15:00")
    record.independent = [_value(record), _value(record, provider="soccerway", score=(2, 1))]
    assert checks.score_contradiction(record, _context(VERIFICATION))[0].status == "DISPUTED"
    extra_time = _one(tmp_path / "et", time="15:00")
    extra_time.raw = replace(extra_time.raw, score_keys=("et", "ft"))  # type: ignore[type-var]
    extra_time.independent = [_value(extra_time)]
    assert checks.score_contradiction(extra_time, _context())[0].status == "REFUTED"
    agreeing = _one(tmp_path / "ok", time="15:00")
    agreeing.independent = [_value(agreeing, score=(2, 1))]
    assert checks.score_contradiction(agreeing, _context()) == []


def test_raw_divergence_separates_parser_from_normalization(tmp_path: Path) -> None:
    record = _records(tmp_path, "2025-26", "en.2.json", [_match("2025-11-08", time="15:00")])[0]
    assert record.kickoff_at is not None
    record.kickoff_at += timedelta(hours=1)
    [kickoff] = checks.raw_divergence(record, _context())
    assert (kickoff.flags, kickoff.layer) == (("KICKOFF",), "NORMALIZATION")
    record.recorded_parser = "openfootball-product-v1"
    record.home_goals = 3
    found = {f.flags: f.layer for f in checks.raw_divergence(record, _context(VERIFICATION))}
    assert found == {("SCORE",): "PARSER", ("KICKOFF",): "PARSER"}


def test_a_date_only_reading_diverges_only_on_another_date(tmp_path: Path) -> None:
    record = _one(tmp_path, time="14:00")
    assert record.raw is not None and record.raw.parsed_precision == "DATE_ONLY"
    record.kickoff_at, record.precision = datetime(2025, 11, 8, 15, tzinfo=UTC), "EXACT"
    assert checks.raw_divergence(record, _context()) == []
    record.kickoff_at += timedelta(days=1)
    [finding] = checks.raw_divergence(record, _context())
    assert finding.flags == ("KICKOFF",)


def test_out_of_season_is_structural(tmp_path: Path) -> None:
    record = _one(tmp_path, day="2027-02-01")
    [finding] = checks.out_of_season(record, _context(VERIFICATION))
    assert (finding.status, finding.flags) == ("CONFIRMED", ("DATE", "OUT_OF_SEASON"))
    assert checks.out_of_season(_one(tmp_path / "in"), _context()) == []


def test_round_order_flags_the_restart_dated_a_year_early(tmp_path: Path) -> None:
    records = _records(
        tmp_path,
        "2019-20",
        "en.1.json",
        [
            _match("2019-08-09", round="Matchday 1"),
            _match("2019-08-17", "B", "C", round="Matchday 2"),
            _match("2019-07-01", "D", "E", round="Matchday 32"),
        ],
    )
    found = checks.round_order(records, _context(VERIFICATION))
    assert list(found) == [records[2].subject_id]
    assert found[records[2].subject_id][0].status == "CONFIRMED"
    cause = POLICY.root_cause("ROUND_ORDER", records[2].source_path)
    assert cause is not None and cause.key == "UPSTREAM_2019_20_RESTART_DATED_WRONG_YEAR"


def test_kickoff_offset_reports_the_offset_and_needs_raw_to_confirm(tmp_path: Path) -> None:
    record = _one(tmp_path, time="14:00")
    # The time an earlier parser stored as exact; the file is now read date-only.
    record.kickoff_at, record.precision = datetime(2025, 11, 8, 14, tzinfo=UTC), "EXACT"
    record.independent = [_value(record, score=(2, 1), minutes=-60, derivation=DATABASE)]
    [finding] = checks.kickoff_offset(record, _context())
    assert finding.status == "SUSPECTED"
    assert list(finding.evidence["offsets_minutes"].values()) == [60]
    record.independent = [_value(record, score=(2, 1), minutes=-60)]
    assert checks.kickoff_offset(record, _context(VERIFICATION))[0].status == "CONFIRMED"
    record.independent.append(_value(record, provider="soccerway", score=(2, 1), minutes=5))
    assert checks.kickoff_offset(record, _context(VERIFICATION))[0].status == "DISPUTED"
    record.independent = [_value(record, score=(2, 1), minutes=10)]
    assert checks.kickoff_offset(record, _context()) == []


def test_date_shift_needs_one_meeting_and_no_same_event(tmp_path: Path) -> None:
    record = _one(tmp_path, day="2025-11-08", time="15:00")
    record.shift_candidates = [
        _value(record, score=(2, 1), days=3, relation=OTHER_FIXTURE, derivation=DATABASE),
        _value(record, score=(2, 1), days=3, relation=OTHER_FIXTURE),
    ]
    [finding] = checks.date_shift(record, _context(VERIFICATION))
    assert (finding.status, finding.evidence["shift_days"]) == ("CONFIRMED", [3])
    record.independent = [_value(record, score=(2, 1))]
    assert checks.date_shift(record, _context()) == []


def test_finished_before_kickoff(tmp_path: Path) -> None:
    record = _one(tmp_path, day="2026-12-20")
    [finding] = checks.finished_before_kickoff(record, _context(TRIAL))
    assert (finding.status, finding.flags) == ("SUSPECTED", ("STATUS",))
    past = replace(
        record,
        raw=replace(record.raw, day=datetime(2025, 9, 1).date()),  # type: ignore[type-var]
        kickoff_at=datetime(2025, 9, 1, tzinfo=UTC),
    )
    assert checks.finished_before_kickoff(past, _context()) == []


def test_internal_duplicates_by_raw_names_and_shared_twin(tmp_path: Path) -> None:
    base = _records(tmp_path, "2019-20", "ru.1.json", [_match("2019-08-01")])
    copy = _records(tmp_path, "2019-20", "ru.2.json", [_match("2019-08-01")])
    found = checks.internal_duplicates(base + copy, _context(VERIFICATION))
    assert set(found) == {base[0].subject_id, copy[0].subject_id}
    assert found[base[0].subject_id][0].status == "CONFIRMED"
    full = _records(tmp_path, "2025-26", "en.1-full.json", [_match("2025-11-08", "Home", "Away")])
    plain = _records(tmp_path, "2025-26", "en.1.json", [_match("2025-11-08", "Home FC", "Away FC")])
    full[0].home_team, plain[0].home_team = uuid4(), uuid4()
    twin = _value(plain[0], relation=OTHER_FIXTURE, derivation=DATABASE)
    full[0].independent, plain[0].independent = [twin], [twin]
    found = checks.internal_duplicates(full + plain, _context())
    assert found[full[0].subject_id][0].status == "SUSPECTED"
    cause = POLICY.root_cause("INTERNAL_DUPLICATE", full[0].source_path)
    assert cause is not None and cause.key == "UPSTREAM_FULL_FILES_DUPLICATE_BASE_FILES"


def test_cross_provider_duplicate(tmp_path: Path) -> None:
    record = _one(tmp_path, time="15:00")
    record.independent = [_value(record, score=(2, 1), relation=OTHER_FIXTURE, derivation=DATABASE)]
    [finding] = checks.cross_provider_duplicate(record, _context())
    assert (finding.status, finding.duplicate) == ("SUSPECTED", True)
    record.resolution_status, record.representative_fixture_id = "DUPLICATE_RESOLVED", uuid4()
    assert checks.cross_provider_duplicate(record, _context())[0].status == "CONFIRMED"


def test_identity_quarantine(tmp_path: Path) -> None:
    record = _one(tmp_path)
    record.resolution_status = "AMBIGUOUS_QUARANTINED"
    assert checks.identity_quarantine(record, _context())[0].flags == ("IDENTITY_MISMATCH",)
    record.resolution_status = "UNIQUE"
    assert checks.identity_quarantine(record, _context()) == []


def test_orientation_reversed(tmp_path: Path) -> None:
    record = _one(tmp_path, time="15:00")
    record.independent = [_value(record, score=(1, 2), reversed=True)]
    assert checks.orientation_reversed(record, _context())[0].check == "ORIENTATION_REVERSED"
    record.independent.append(_value(record, score=(2, 1)))
    assert checks.orientation_reversed(record, _context()) == []


def test_team_identity(tmp_path: Path) -> None:
    record = _one(tmp_path)
    record.orphaned_team_sides = ("home",)
    [finding] = checks.team_identity(record, _context())
    assert finding.stored == ["home"]
    assert POLICY.root_cause("TEAM_IDENTITY", record.source_path).key == (  # type: ignore[union-attr]
        "IDENTITY_ORPHANED_TEAM_IDS_AFTER_CROSSWALK_CHANGE"
    )


def test_provider_id_unstable(tmp_path: Path) -> None:
    record = _one(tmp_path)
    record.native_id_targets = 2
    assert checks.provider_id_unstable(record, _context())[0].flags == (
        "PROVIDER_ID_UNSTABLE",
        "HISTORICAL_REVISION",
    )
    record.native_id_targets = 1
    assert checks.provider_id_unstable(record, _context()) == []


def test_outcomes_follow_precedence_and_duplicates_never_count_as_invalid(tmp_path: Path) -> None:
    record = _one(tmp_path, time="15:00")
    duplicate = checks.Finding(
        "CROSS_PROVIDER_DUPLICATE", ("DUPLICATE_CROSS_PROVIDER",), "CONFIRMED", "twin"
    )
    suspected = checks.Finding("SCORE_CONTRADICTION", ("SCORE",), "SUSPECTED", "x")
    refuted = replace(suspected, status="REFUTED")
    assert engine.outcome(record, [duplicate], POLICY) == "DUPLICATE"
    assert engine.outcome(record, [duplicate, suspected], POLICY) == "SUSPECTED_INVALID"
    assert engine.outcome(record, [refuted], POLICY) == "UNVERIFIABLE"
    record.independent = [_value(record, score=(2, 1))]
    assert engine.outcome(record, [], POLICY) == "VERIFIED"


def test_health_rules_report_rule_and_coverage(tmp_path: Path) -> None:
    records = _records(
        tmp_path,
        "2025-26",
        "en.3.json",
        [_match("2025-11-08", time="15:00"), _match("2025-11-15", "C", "D", time="15:00")],
    )
    for record in records:
        record.independent = [_value(record, score=(1, 0))]
    findings = checks.run_checks(records, _context(VERIFICATION))
    outcomes = {r.subject_id: engine.outcome(r, findings[r.subject_id], POLICY) for r in records}
    coverage = {"acquired": 2, "assessed": 2}
    systematic = {"UPSTREAM_2025_26_EN3_EN4_RESULT_BLOCK": 2}
    health = engine.classify(
        records, findings, outcomes, POLICY, coverage, NOW, engine.Operational(), {}, systematic
    )
    assert (health["health"], health["rule"]) == ("CRITICAL", "CONFIRMED_SYSTEMATIC_ADMITTED")
    for record in records:
        record.independent = [_value(record, score=(2, 1))]
    findings = checks.run_checks(records, _context())
    outcomes = {r.subject_id: engine.outcome(r, findings[r.subject_id], POLICY) for r in records}
    healthy = engine.classify(
        records, findings, outcomes, POLICY, coverage, NOW, engine.Operational(), {}, {}
    )
    assert healthy["health"] == "HEALTHY"
    partial = engine.classify(
        records,
        findings,
        outcomes,
        POLICY,
        {"acquired": 3, "assessed": 2},
        NOW,
        engine.Operational(),
        {},
        {},
    )
    assert partial["health"] == "INSUFFICIENT_EVIDENCE"
    stale = engine.classify(
        records,
        {},
        {r.subject_id: "UNVERIFIABLE" for r in records},
        POLICY,
        coverage,
        NOW,
        engine.Operational(1, None),
        {},
        {},
    )
    assert stale["health"] == "DEGRADED"


def test_trial_records_read_only_scored_entries(tmp_path: Path) -> None:
    _mirror(
        tmp_path,
        "2025-26",
        "en.3.json",
        [
            _match("2025-08-02", time="15:00"),
            {"date": "2025-08-09", "team1": "A", "team2": "B"},
        ],
    )
    records = trial_records(tmp_path, "b" * 40)
    assert [r.native_id for r in records] == ["2025-26/en.3.json#Home FC|Away FC|1"]
    assert records[0].subject_kind == "PROVIDER_RECORD"
