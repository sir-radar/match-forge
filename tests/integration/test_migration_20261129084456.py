"""Group C stays sealed: no science routine returns a protected target as label or history."""

from __future__ import annotations

import json
import os
from pathlib import Path

import psycopg

MANIFEST = json.loads(
    Path("docs/evaluation/full-coverage-v2-replacement-holdout-v2.json").read_text()
)


def test_every_group_c_identity_is_protected_and_every_science_routine_excludes_it() -> None:
    target = MANIFEST["targets"][0]
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        assert c.execute(
            "SELECT count(DISTINCT group_id) FROM football.science_protected_fixtures"
        ).fetchone() == (1,)
        assert c.execute("SELECT count(*) FROM football.science_protected_matches").fetchone() == (
            750,
        )
        stored = {
            r[0]
            for r in c.execute("SELECT fixture_id::text FROM football.science_protected_fixtures")
        }
        for t in MANIFEST["targets"]:
            assert t["fixture_id"] in stored and set(t.get("member_fixture_ids") or []) <= stored
        protected = "SELECT football.science_is_protected(%s, %s, %s, %s::timestamptz)"
        other = "00000000-0000-0000-0000-00000000abcd"
        assert c.execute(
            protected, (target["fixture_id"], other, other, "2000-01-01Z")
        ).fetchone() == (True,)
        # By natural key even under an unknown fixture id, and not for an unrelated match.
        assert c.execute(
            protected, (other, target["home_team"], target["away_team"], target["kickoff"])
        ).fetchone() == (True,)
        assert c.execute(
            protected, (other, target["away_team"], target["home_team"], target["kickoff"])
        ).fetchone() == (False,)
        for routine in (
            "science_qualified_history",
            "science_match_window",
            "science_qualified_history_many",
        ):
            definition = c.execute(
                "SELECT pg_get_functiondef(p.oid) FROM pg_proc p "
                "JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='football' AND p.proname=%s",
                (routine,),
            ).fetchone()
            assert definition is not None and "science_is_protected" in definition[0], routine
        assert c.execute(
            "SELECT has_function_privilege('public', "
            "'football.science_is_protected(uuid,uuid,uuid,timestamptz)', 'EXECUTE')"
        ).fetchone() == (False,)
