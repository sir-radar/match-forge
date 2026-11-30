"""The team admission ledger records every existing team and follows merges in force.

Existing teams are CONFIRMED, a team absorbed by a merge in force is CROSSWALKED to
its survivor, a reversed merge leaves the absorbed team CONFIRMED, and a team
inserted after the migration is PROVISIONAL. With only migration-written rows the
migration rolls back cleanly.
"""

from __future__ import annotations

import subprocess
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from tests.integration.test_team_identity_correction import isolated_database

BEFORE = "20261130064337"
VERSION = "20261130080741"
TEAMS = [UUID(int=7300 + n) for n in range(5)]
EVIDENCE = {"contract": "ProductTeamMergeV1", "gate": {"passed": True}, "thresholds": {}}


def _goose(url: str, *arguments: str) -> None:
    subprocess.run(
        ["goose", "-dir", "infrastructure/migrations", "postgres", url, *arguments],
        check=True,
        capture_output=True,
        timeout=120,
    )


def _merge(c: psycopg.Connection[Any], survivor: UUID, absorbed: UUID, reverses: Any = None) -> Any:
    row = c.execute(
        """INSERT INTO football.product_team_merge_decisions (contract,disposition,
               survivor_team_id,absorbed_team_id,evidence,evidence_sha256,approval_reference,
               reverses_decision_id)
           VALUES ('ProductTeamMergeV1',%s,%s,%s,%s,%s,'test',%s) RETURNING decision_id""",
        (
            "REVERSED" if reverses else "MERGED",
            survivor,
            absorbed,
            Jsonb(EVIDENCE),
            "1" * 64,
            reverses,
        ),
    ).fetchone()
    assert row is not None
    return row[0]


def _states(c: psycopg.Connection[Any]) -> dict[UUID, tuple[Any, ...]]:
    return {
        row[0]: tuple(row[1:])
        for row in c.execute(
            "SELECT team_id,state,target_team_id,prior_state FROM football.team_identity_admissions"
        )
    }


def test_ledger_backfills_existing_teams_and_follows_merges_in_force() -> None:
    with isolated_database(BEFORE) as url:
        with psycopg.connect(url) as c:
            for team in TEAMS:
                c.execute("INSERT INTO football.teams (id) VALUES (%s)", (team,))
                c.execute(
                    "INSERT INTO football.product_teams (team_id,name,updated_at) "
                    "VALUES (%s,%s,now())",
                    (team, f"Team {team.int}"),
                )
            _merge(c, TEAMS[0], TEAMS[1])  # in force
            reversed_merge = _merge(c, TEAMS[2], TEAMS[3])
            _merge(c, TEAMS[2], TEAMS[3], reversed_merge)  # reversed
            c.commit()
        _goose(url, "up-to", VERSION)
        with psycopg.connect(url) as c:
            states = _states(c)
            assert states == {
                TEAMS[0]: ("CONFIRMED", None, None),
                TEAMS[1]: ("CROSSWALKED", TEAMS[0], "CONFIRMED"),
                TEAMS[2]: ("CONFIRMED", None, None),
                TEAMS[3]: ("CONFIRMED", None, None),
                TEAMS[4]: ("CONFIRMED", None, None),
            }
            fresh = UUID(int=7399)
            c.execute("INSERT INTO football.teams (id) VALUES (%s)", (fresh,))
            c.execute(
                "INSERT INTO football.product_teams (team_id,name,updated_at) "
                "VALUES (%s,'New',now())",
                (fresh,),
            )
            assert _states(c)[fresh] == ("PROVISIONAL", None, None)
            c.rollback()
        # Only migration-written rows: the migration rolls back.
        _goose(url, "down-to", BEFORE)
        with psycopg.connect(url) as c:
            assert c.execute(
                "SELECT to_regclass('football.team_identity_admissions')"
            ).fetchone() == (None,)
