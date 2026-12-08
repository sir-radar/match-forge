"""The P02 integrity audit summary: per-record findings into the owner's four questions.

The audit compares served team form with a governed recomputation. These tests pin
how findings aggregate (totals, divergent seasons, a digest of the exact findings)
and that every served form symbol must trace to a qualified history row.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from football.product import integrity_audit as audit

TEAM, OTHER = "team-a", "team-b"


def side(state: str, *, traceable: bool | None = True, old: bool = False) -> dict[str, Any]:
    return {"state": state, "coverage": "FULL", "served_traceable": traceable,
            "served_older_than_stale_limit": old, "flags": ["AWARDED_INCLUDED"]}  # fmt: skip


def corpus() -> dict[str, Any]:
    rows = [
        {"provider": "espn", "status": "FINISHED", "score_basis": "UNKNOWN", "total": 4,
         "finished_without_history": 1, "history_score_mismatch": 2, "history_on_unfinished": 0},
        {"provider": "espn", "status": "FINISHED", "score_basis": "REGULATION_90", "total": 9,
         "finished_without_history": 3, "history_score_mismatch": 0, "history_on_unfinished": 1},
    ]  # fmt: skip
    return {
        "fixtures_by_provider_status_basis": rows,
        "remaining_gaps": {
            "result_overdue_by_provider": [
                {"fixtures": 5, "scheduled_recovery_path": True},
                {"fixtures": 2, "scheduled_recovery_path": False},
            ]
        },
        "league_coverage": {"CANDIDATE_MISSING_MATCHES": 1, "candidate_missing_matches": 7},
        "fixture_identity_ingestion_conflicts": 0,
        "provider_result_conflicts": 3,
        "context_refresh_pending": 4,
        "forecasts": {"published": 10},
    }


def test_summary_aggregates_findings_and_answers_the_four_questions(tmp_path: Path) -> None:
    state = {
        "watermark": "2030-01-01T00:00:00+00:00",
        "population": {"context_fixtures": 4},
        "audited": 2,
        "complete": False,
        "corpus": corpus(),
    }
    (tmp_path / "checkpoint.json").write_text(json.dumps(state))
    divergent = side("DIVERGENT_OTHER", traceable=False, old=True)
    records = [
        {"scope": ["espn", "France", "Ligue 1", "2030"], "report_current": True,
         "report_source": "v2", "home": side("MATCHING"), "away": divergent},
        {"report_current": False, "home": side("MATCHING")},
    ]  # fmt: skip
    lines = "".join(json.dumps(record) + "\n" for record in records)
    (tmp_path / "findings.jsonl").write_text(lines)
    summary = audit._with_domains(audit.summarize(tmp_path))
    sides = summary["form_sides"]
    assert (sides["fixtures"], sides["sides"], sides["fixture_missing"]) == (2, 3, 1)
    assert (sides["MATCHING"], sides["served_untraceable"], sides["report_current"]) == (2, 1, 1)
    assert sides["served_older_than_stale_limit"] == 1 and sides["report_source_v2"] == 1
    assert summary["coverage_fraction"] == 0.5
    assert summary["findings_sha256"] == hashlib.sha256(lines.encode()).hexdigest()
    assert summary["default_window_flags"] == {"AWARDED_INCLUDED": 3}
    # Only seasons with a divergent side are listed; a record without scope is "(unknown)".
    assert list(summary["divergent_competition_seasons"]) == ["France / Ligue 1 / 2030"]
    assert summary["by_provider"]["(unknown)"] == {"MATCHING": 1, "sides": 1}
    domains = summary["domains"]
    assert domains["source_data_completeness"]["result_overdue_without_scheduled_recovery"] == 2
    assert domains["source_data_completeness"]["result_overdue_with_scheduled_recovery"] == 5
    assert domains["source_data_completeness"]["finished_with_unknown_score_basis"] == 4
    assert domains["reconciliation_correctness"]["finished_without_history"] == 4
    assert domains["reconciliation_correctness"]["history_score_mismatch"] == 2
    assert domains["report_freshness"]["served_form_untraceable"] == 1
    assert domains["forecast_correctness"]["published"] == 10


def test_an_audit_without_findings_summarizes_to_empty_counts(tmp_path: Path) -> None:
    state = {"watermark": None, "population": {"context_fixtures": 0}, "audited": 0,
             "complete": True, "corpus": corpus()}  # fmt: skip
    (tmp_path / "checkpoint.json").write_text(json.dumps(state))
    summary = audit.summarize(tmp_path)
    assert (summary["findings_records"], summary["form_sides"]) == (0, {})
    assert summary["coverage_fraction"] == 0


def history(kickoff: str, home: str, away: str, home_goals: int, away_goals: int) -> dict[str, Any]:
    return {"kickoff_at": kickoff, "home_team_id": home, "away_team_id": away,
            "home_goals": home_goals, "away_goals": away_goals}  # fmt: skip


def test_served_form_must_trace_to_the_teams_own_side_of_a_history_row() -> None:
    rows = [
        history("2030-03-01T15:00:00+00:00", TEAM, OTHER, 2, 1),
        history("2030-03-08T15:00:00+00:00", OTHER, TEAM, 0, 3),
        history("2030-03-15T15:00:00+00:00", OTHER, "team-c", 1, 1),
    ]
    served = [
        {"kickoff_at": "2030-03-01T15:00:00Z", "venue": "HOME", "goals_for": 2, "goals_against": 1},
        {"kickoff_at": "2030-03-08T15:00:00Z", "venue": "AWAY", "goals_for": 3, "goals_against": 0},
    ]
    assert audit._traceable(served, rows, TEAM)
    flipped = [served[0] | {"goals_for": 1, "goals_against": 2}]
    assert not audit._traceable(flipped, rows, TEAM)
    # Another pairing's row never traces the team's form.
    other = [{"kickoff_at": "2030-03-15T15:00:00Z", "venue": "HOME", "goals_for": 1,
              "goals_against": 1}]  # fmt: skip
    assert not audit._traceable(other, rows, TEAM)
