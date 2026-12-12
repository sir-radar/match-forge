from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from football.product.openfootball import (
    SHIFTED_TIME_FILES,
    discover_catalog,
    match_ids,
    parse_competition,
    update_mirror,
)


def test_update_mirror_uses_valid_local_revision_when_fetch_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mirror = tmp_path / "openfootball"
    (mirror / ".git").mkdir(parents=True)
    revision = "a" * 40
    commands: list[list[str]] = []

    def run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        if "fetch" in command:
            raise subprocess.CalledProcessError(128, command)
        return subprocess.CompletedProcess(command, 0, stdout=f"{revision}\n")

    monkeypatch.setattr(subprocess, "run", run)

    assert update_mirror(mirror) == revision
    assert not any("checkout" in command for command in commands)


def test_update_mirror_bounds_git_and_uses_the_cache_when_fetch_hangs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mirror = tmp_path / "openfootball"
    (mirror / ".git").mkdir(parents=True)
    revision = "b" * 40
    timeouts: dict[str, object] = {}

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        timeouts[command[3]] = kwargs.get("timeout")
        if "fetch" in command:
            raise subprocess.TimeoutExpired(command, 300.0)
        return subprocess.CompletedProcess(command, 0, stdout=f"{revision}\n")

    monkeypatch.setattr(subprocess, "run", run)

    assert update_mirror(mirror) == revision
    assert timeouts == {"fetch": 300.0, "rev-parse": 30.0}


def test_update_mirror_does_not_hide_first_acquisition_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.CalledProcessError(128, command)

    monkeypatch.setattr(subprocess, "run", run)

    with pytest.raises(subprocess.CalledProcessError):
        update_mirror(tmp_path / "missing")


def test_update_mirror_rejects_invalid_cached_revision_after_fetch_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mirror = tmp_path / "openfootball"
    (mirror / ".git").mkdir(parents=True)

    def run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if "fetch" in command:
            raise subprocess.CalledProcessError(128, command)
        return subprocess.CompletedProcess(command, 0, stdout="not-a-revision\n")

    monkeypatch.setattr(subprocess, "run", run)

    with pytest.raises(ValueError, match="invalid source revision"):
        update_mirror(mirror)


def test_discovers_seasons_competitions_and_completed_matches(tmp_path: Path) -> None:
    season = tmp_path / "2025-26"
    season.mkdir()
    (tmp_path / "README.md").write_text("ignored")
    (season / "en.1.json").write_text(
        json.dumps(
            {
                "name": "English Premier League 2025/26",
                "matches": [
                    {
                        "date": "2025-08-16",
                        "time": "15:00",
                        "team1": "Arsenal FC",
                        "team2": "Leeds United",
                        "score": {"ht": [1, 0], "ft": [2, 0]},
                    },
                    {
                        "date": "2025-08-17",
                        "team1": "Liverpool FC",
                        "team2": "Everton FC",
                        "score": {},
                    },
                ],
            }
        )
    )
    catalog = discover_catalog(tmp_path, "a" * 40)
    assert len(catalog) == 1
    assert catalog[0].season == "2025-26"
    assert catalog[0].match_count == 2
    assert catalog[0].completed_match_count == 1

    matches = parse_competition(catalog[0])
    assert len(matches) == 1
    assert matches[0].competition_name == "English Premier League 2025/26"
    assert matches[0].country == "England"
    assert matches[0].division == 1
    assert matches[0].kickoff_precision == "EXACT"
    assert matches[0].kickoff_at.hour == 14
    assert (matches[0].home_goals, matches[0].away_goals) == (2, 0)


def test_parses_calendar_season_date_only_and_team_objects(tmp_path: Path) -> None:
    season = tmp_path / "2026"
    season.mkdir()
    source = season / "br.1.json"
    source.write_text(
        json.dumps(
            {
                "name": "Brasileirao 2026",
                "matches": [
                    {
                        "date": "2026-03-02",
                        "team1": {"name": "Flamengo"},
                        "team2": {"name": "Palmeiras"},
                        "score": {"ft": [1, 1]},
                    }
                ],
            }
        )
    )
    match = parse_competition(discover_catalog(tmp_path, "b" * 40)[0])[0]
    assert match.season == "2026"
    assert match.country == "Brazil"
    assert match.kickoff_precision == "DATE_ONLY"
    assert match.kickoff_at.hour == 23


@pytest.mark.parametrize(
    ("day", "clock", "expected"),
    [
        ("2024-09-17", "18:45", datetime(2024, 9, 17, 16, 45, tzinfo=UTC)),
        ("2025-01-21", "21:00", datetime(2025, 1, 21, 20, 0, tzinfo=UTC)),
    ],
)
def test_champions_league_uses_competition_clock(
    tmp_path: Path, day: str, clock: str, expected: datetime
) -> None:
    season = tmp_path / "2024-25"
    season.mkdir()
    (season / "uefa.cl.json").write_text(
        json.dumps(
            {
                "name": "UEFA Champions League 2024/25",
                "matches": [
                    {
                        "date": day,
                        "time": clock,
                        "team1": "Juventus FC (ITA)",
                        "team2": "PSV (NED)",
                        "score": {"ft": [3, 1]},
                    }
                ],
            }
        )
    )

    match = parse_competition(discover_catalog(tmp_path, "c" * 40)[0])[0]

    assert match.kickoff_at == expected
    assert match.kickoff_precision == "EXACT"
    assert match.country == "World"
    assert match.provider_match_id == "2024-25/uefa.cl.json#Juventus FC (ITA)|PSV (NED)|1"
    assert match.previous_provider_match_ids == ("2024-25/uefa.cl.json#1",)


def _single_match(tmp_path: Path, stem: str, day: str, clock: str) -> Any:
    season = tmp_path / "2025-26"
    season.mkdir()
    (season / f"{stem}.json").write_text(
        json.dumps(
            {
                "name": stem,
                "matches": [
                    {
                        "date": day,
                        "time": clock,
                        "team1": "Home",
                        "team2": "Away",
                        "score": {"ft": [1, 0]},
                    }
                ],
            }
        )
    )
    return parse_competition(discover_catalog(tmp_path, "d" * 40)[0])[0]


@pytest.mark.parametrize(
    ("stem", "expected"),
    [
        # PARSER_MISSING_COUNTRY_TIMEZONE: these local times were read as UTC.
        ("hu.1", datetime(2025, 10, 4, 15, 0, tzinfo=UTC)),
        ("ar.1", datetime(2025, 10, 4, 20, 0, tzinfo=UTC)),
        ("cn.1", datetime(2025, 10, 4, 9, 0, tzinfo=UTC)),
        ("co.1", datetime(2025, 10, 4, 22, 0, tzinfo=UTC)),
        ("dz.1", datetime(2025, 10, 4, 16, 0, tzinfo=UTC)),
        ("eg.1", datetime(2025, 10, 4, 14, 0, tzinfo=UTC)),
        ("ma.1", datetime(2025, 10, 4, 16, 0, tzinfo=UTC)),
        ("uefa.el", datetime(2025, 10, 4, 15, 0, tzinfo=UTC)),
    ],
)
def test_local_kickoffs_use_the_source_country_clock(
    tmp_path: Path, stem: str, expected: datetime
) -> None:
    match = _single_match(tmp_path, stem, "2025-10-04", "17:00")
    assert match.kickoff_precision == "EXACT"
    assert match.kickoff_at == expected
    # The country label (and so every derived identity) is unchanged.
    assert match.country == "World"


@pytest.mark.parametrize("stem", ["au.1", "mls", "copa.l", "xx.1"])
def test_unknown_or_multi_zone_clocks_keep_the_date_only(tmp_path: Path, stem: str) -> None:
    match = _single_match(tmp_path, stem, "2025-10-04", "17:00")
    assert match.kickoff_precision == "DATE_ONLY"
    assert match.kickoff_at.date().isoformat() == "2025-10-04"


@pytest.mark.parametrize(
    ("stem", "day", "clock", "expected"),
    [
        ("tr.1", "2025-11-02", "16:00", None),
        ("en.4", "2025-08-02", "14:00", None),
        ("at.1", "2025-08-02", "16:00", None),
        ("de.1", "2025-11-01", "15:30", datetime(2025, 11, 1, 14, 30, tzinfo=UTC)),
        ("en.1", "2025-08-16", "15:00", datetime(2025, 8, 16, 14, 0, tzinfo=UTC)),
    ],
)
def test_files_with_shifted_times_keep_the_date_only(
    tmp_path: Path, stem: str, day: str, clock: str, expected: datetime | None
) -> None:
    match = _single_match(tmp_path, stem, day, clock)
    assert match.kickoff_precision == ("EXACT" if expected else "DATE_ONLY")
    assert match.kickoff_at.date().isoformat() == day
    assert expected is None or match.kickoff_at == expected


def test_shifted_files_are_the_registered_root_cause() -> None:
    policy = json.loads(
        (Path(__file__).parents[3] / "config/provider-integrity/policy-v1.json").read_text()
    )
    [cause] = [
        item
        for item in policy["root_causes"]
        if item["key"] == "UPSTREAM_2025_26_LOCAL_MINUS_ONE_HOUR_TIMES"
    ]
    assert set(cause["files"]) == SHIFTED_TIME_FILES


def test_full_files_are_skipped_beside_their_base_file(tmp_path: Path) -> None:
    # UPSTREAM_FULL_FILES_DUPLICATE_BASE_FILES: both files became competitions.
    season = tmp_path / "2025-26"
    season.mkdir()
    for stem, home in (("en.1", "Arsenal"), ("en.1-full", "Arsenal FC"), ("de.1-full", "Bayern")):
        (season / f"{stem}.json").write_text(
            json.dumps(
                {
                    "name": stem,
                    "matches": [
                        {
                            "date": "2025-10-04",
                            "time": "17:30 UTC+2",
                            "team1": home,
                            "team2": "Away",
                            "score": {"ft": [2, 1]},
                        }
                    ],
                }
            )
        )
    catalog = discover_catalog(tmp_path, "e" * 40)
    assert [entry.source_file.name for entry in catalog] == ["de.1-full.json", "en.1.json"]
    # A -full file without a base keeps its stated offset as an exact kickoff.
    match = parse_competition(catalog[0])[0]
    assert match.kickoff_precision == "EXACT"
    assert match.kickoff_at == datetime(2025, 10, 4, 15, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("clock", "expected"),
    [
        ("17:30 UTC+2", datetime(2025, 10, 4, 15, 30, tzinfo=UTC)),
        ("20:00 UTC-3", datetime(2025, 10, 4, 23, 0, tzinfo=UTC)),
        ("19:30 UTC+5:30", datetime(2025, 10, 4, 14, 0, tzinfo=UTC)),
    ],
)
def test_stated_utc_offsets_are_exact_whatever_the_prefix(
    tmp_path: Path, clock: str, expected: datetime
) -> None:
    match = _single_match(tmp_path, "au.1", "2025-10-04", clock)
    assert (match.kickoff_precision, match.kickoff_at) == ("EXACT", expected)


def test_match_ids_survive_inserted_and_redated_entries() -> None:
    """Root cause: position-based provider match IDs moved when upstream edited a file."""
    first = [
        {"date": "2025-08-02", "team1": "A", "team2": "B"},
        {"date": "2025-09-02", "team1": "C", "team2": "D"},
        {"date": "2026-01-02", "team1": "A", "team2": "B"},
    ]
    edited = [
        {"date": "2025-08-01", "team1": "E", "team2": "F"},
        {"date": "2025-08-03", "team1": "A", "team2": "B"},
        "not an entry",
        {"date": "2025-09-02", "team1": "C", "team2": "D"},
        {"date": "2026-01-02", "team1": "A", "team2": "B"},
        {"date": "2026-02-02", "team1": "B", "team2": "A"},
    ]
    before = match_ids("2025-26/x.1.json", first)
    after = match_ids("2025-26/x.1.json", edited)
    assert list(before.values()) == [
        "2025-26/x.1.json#A|B|1",
        "2025-26/x.1.json#C|D|1",
        "2025-26/x.1.json#A|B|2",
    ]
    assert set(before.values()) < set(after.values())
    assert after[6] == "2025-26/x.1.json#B|A|1"
