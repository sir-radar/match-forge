from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.release_environment import (
    CONTRACT_PATH,
    ContractError,
    build_environment,
    env_example_problems,
    fingerprint,
    load_contract,
    validate,
)

ROOT = Path(__file__).resolve().parents[1]


def contract() -> dict:  # type: ignore[type-arg]
    return load_contract((ROOT / CONTRACT_PATH).read_text())


def test_contract_matches_env_example() -> None:
    assert env_example_problems(contract(), (ROOT / ".env.example").read_text()) == []
    drifted = (ROOT / ".env.example").read_text() + "MATCHFORGE_NEW_SETTING=\n"
    assert env_example_problems(contract(), drifted) == [
        "MATCHFORGE_NEW_SETTING is in .env.example but not the contract."
    ]


def test_example_defaults_satisfy_every_format() -> None:
    """The documented example values must themselves be valid.

    The example's relative FOOTBALL_DATA_ROOT serves local development; the
    release runtime.env sets an absolute one, which start_release.sh requires.
    """
    example = {}
    for line in (ROOT / ".env.example").read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            name, value = line.split("=", 1)
            if value:
                example[name] = value
    problems = validate(contract(), example, {"runtime", "build"})
    assert [p.name for p in problems if p.problem == "MALFORMED"] == ["FOOTBALL_DATA_ROOT"]


@pytest.mark.parametrize(
    ("name", "value", "valid"),
    [
        ("DATABASE_URL", "postgresql://u:p@127.0.0.1:5432/football", True),
        ("DATABASE_URL", "postgresql://u:p@127.0.0.1/football?pool_max_conns=10", False),
        ("DATABASE_URL", "mysql://u@h/db", False),
        ("POSTGRES_ADDR", "127.0.0.1:5432", True),
        ("POSTGRES_ADDR", "127.0.0.1", False),
        ("POSTGRES_ADDR", "[::1]:5432", True),
        ("NEXT_PUBLIC_API_BASE_URL", "https://api.example", True),
        ("NEXT_PUBLIC_API_BASE_URL", "api.example", False),
        ("NEXT_PUBLIC_TIME_ZONE", "Africa/Lagos", True),
        ("NEXT_PUBLIC_TIME_ZONE", "Mars/Olympus", False),
        ("FOOTBALL_DATA_ROOT", "/data", True),
        ("FOOTBALL_DATA_ROOT", ".local/data", False),
        ("READ_TIMEOUT", "1m30s", True),
        ("READ_TIMEOUT", "15", False),
        ("MATCHFORGE_OPERATIONAL_SYNC_INTERVAL", "0", True),
        ("MATCHFORGE_OPERATIONAL_SYNC_INTERVAL", "10s", False),
        ("MATCHFORGE_RIVALRY_MAINTENANCE_INTERVAL", "24h", True),
        ("MATCHFORGE_API_DB_MAX_CONNS", "20", True),
        ("MATCHFORGE_API_DB_MAX_CONNS", "3", False),
        ("NEXT_PUBLIC_MATCHFORGE_LIVE_EVENTS", "off", True),
        ("NEXT_PUBLIC_MATCHFORGE_LIVE_EVENTS", "disabled", False),
    ],
)
def test_formats(name: str, value: str, valid: bool) -> None:
    problems = [
        p for p in validate(contract(), {name: value}, {"runtime", "build"}) if p.name == name
    ]
    assert (problems == []) is valid
    for problem in problems:
        assert value not in problem.instruction  # never echo a value


def test_required_conditional_and_development_scopes() -> None:
    problems = {p.name: p.problem for p in validate(contract(), {}, {"runtime", "build"})}
    assert {"DATABASE_URL", "POSTGRES_ADDR", "REDIS_ADDR", "FOOTBALL_DATA_ROOT"} <= set(problems)
    assert "PITCH_API_TOKEN" not in problems  # PitchAPI is disabled
    assert "POSTGRES_PASSWORD" not in problems  # local compose only
    enabled = validate(contract(), {"MATCHFORGE_PITCHAPI_ENABLED": "true"}, {"runtime"})
    assert "PITCH_API_TOKEN" in {p.name for p in enabled}
    assert {p.name for p in validate(contract(), {}, {"build"})} == set()


def test_incompatible_timeouts() -> None:
    problems = validate(contract(), {"WRITE_TIMEOUT": "20s"}, {"runtime"})
    assert [p.problem for p in problems if p.name == "WRITE_TIMEOUT"] == ["INCOMPATIBLE"]


def test_build_fingerprint_covers_only_set_build_variables() -> None:
    environment = {"NEXT_PUBLIC_API_BASE_URL": "http://a", "NEXT_PUBLIC_TIME_ZONE": "", "X": "1"}
    build = build_environment(contract(), environment)
    assert build == {"NEXT_PUBLIC_API_BASE_URL": "http://a"}
    assert fingerprint(build) != fingerprint({"NEXT_PUBLIC_API_BASE_URL": "http://b"})


def test_contract_shape_is_enforced() -> None:
    with pytest.raises(ContractError, match="cannot be secret"):
        load_contract(
            json.dumps(
                {
                    "version": 1,
                    "variables": {
                        "NEXT_PUBLIC_X": {
                            "scope": "build",
                            "requirement": "optional",
                            "secret": True,
                        }
                    },
                }
            )
        )
    with pytest.raises(ContractError, match="required_when"):
        load_contract(
            json.dumps(
                {
                    "version": 1,
                    "variables": {"X": {"scope": "runtime", "requirement": "conditional"}},
                }
            )
        )


def test_enabled_backup_needs_a_retained_recovery_key() -> None:
    enabled = {
        "MATCHFORGE_BACKUP_ENABLED": "true",
        "MATCHFORGE_BACKUP_RECOVERY_KEY_RETAINED": "false",
    }
    problems = {p.name: p for p in validate(contract(), enabled, {"runtime"})}
    assert problems["MATCHFORGE_BACKUP_RECOVERY_KEY_RETAINED"].problem == "MALFORMED"
    assert {"MATCHFORGE_BACKUP_MOUNT", "MATCHFORGE_BACKUP_VOLUME_UUID"} <= set(problems)
    disabled = {
        "MATCHFORGE_BACKUP_ENABLED": "false",
        "MATCHFORGE_BACKUP_RECOVERY_KEY_RETAINED": "false",
    }
    assert not {p.name for p in validate(contract(), disabled, {"runtime"})} & {
        "MATCHFORGE_BACKUP_RECOVERY_KEY_RETAINED",
        "MATCHFORGE_BACKUP_MOUNT",
    }
