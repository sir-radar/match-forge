"""R13: the second-runtime writes run through private owner routines with a fixed search_path."""

from __future__ import annotations

import os

import psycopg
from psycopg.types.json import Jsonb

ROUTINES = (
    "official_source_admin_lock_scope",
    "official_source_admin_record_event",
    "official_source_admin_create_publisher",
    "official_source_admin_add_publisher_evidence",
    "official_source_admin_propose_scope",
    "official_source_admin_map_scope",
    "official_source_admin_schedule_scope",
    "official_source_admin_set_timezone",
    "official_source_admin_set_status",
    "official_source_admin_edit_publisher",
    "official_source_admin_edit_scope",
    "rivalry_admin_lock",
    "rivalry_admin_add_references",
    "rivalry_admin_update_fields",
    "rivalry_admin_review",
    "rivalry_admin_record_change",
    "rivalry_admin_decide_binding",
    "official_source_record_catalog",
    "external_source_lock",
    "external_source_require_custom_adapter",
    "external_source_save_detected",
    "external_source_adopt_detected",
)


def test_routines_are_private_security_definers_with_a_fixed_search_path() -> None:
    with psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c:
        rows = c.execute(
            """SELECT p.proname, p.prosecdef, p.proconfig,
                      has_function_privilege('public', p.oid, 'EXECUTE')
                 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = 'football' AND p.proname = ANY(%s)""",
            (list(ROUTINES),),
        ).fetchall()
    assert sorted(r[0] for r in rows) == sorted(ROUTINES)
    for name, definer, config, public in rows:
        assert definer and not public, name
        assert config == ["search_path=pg_catalog, football"], name


def test_external_source_routines_keep_the_detected_mapping_lifecycle() -> None:
    with (
        psycopg.connect(os.environ["TEST_DATABASE_URL"]) as c,
        c.transaction(force_rollback=True),
    ):
        c.execute(
            """INSERT INTO football.external_prediction_sources
               (source_code,name,base_url,public_predictions,prediction_date_available,
                login_required,paid_content,automated_access_status,adapter_status,checked_at)
               VALUES ('r13_probe','R13','https://r13.example',false,false,false,false,
                       'REVIEW_REQUIRED','NOT_IMPLEMENTED',clock_timestamp())"""
        )
        c.execute(
            "INSERT INTO football.external_source_settings(source_code,lifecycle,engine)"
            " VALUES ('r13_probe','DRAFT','DECLARATIVE')"
        )
        assert c.execute(
            "SELECT * FROM football.external_source_lock('r13_probe', false)"
        ).fetchone() == (
            "DRAFT",
            None,
        )
        save = "SELECT football.external_source_save_detected(%s, %s, %s)"
        assert c.execute(save, ("r13_probe", Jsonb({"a": 1}), "found")).fetchone() == (1,)
        c.execute("SELECT football.external_source_require_custom_adapter('r13_probe')")
        adopt = "SELECT football.external_source_adopt_detected(%s, %s, %s)"
        assert c.execute(adopt, ("r13_probe", Jsonb({"a": 2}), "changed")).fetchone() == (2,)
        assert c.execute(
            "SELECT lifecycle, candidate_version FROM football.external_source_settings"
            " WHERE source_code='r13_probe'"
        ).fetchone() == ("CONFIGURING", 2)
        assert c.execute(
            "SELECT array_agg(origin||':'||version ORDER BY version)"
            " FROM football.external_source_versions WHERE source_code='r13_probe'"
        ).fetchone() == (["DETECTED:1", "DETECTED:2"],)
