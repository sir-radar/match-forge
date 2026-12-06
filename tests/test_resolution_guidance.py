"""Guidance names the problem, the owner and only actions whose preconditions hold."""

from football.product.resolution_guidance import case_guidance, humanize, item_summary
from football.product.resolution_overview import categories, priorities


def actions(guidance):
    return {item["action"]: item for item in guidance["actions"]}


def test_verified_mapping_recommends_nothing_and_cannot_be_reapproved():
    guidance = case_guidance(
        "team",
        {"status": "VERIFIED", "decision": {"disposition": "ORIGIN_ANCHOR", "reason": "X"}},
    )
    assert guidance["recommended"] is None
    assert not actions(guidance)["APPROVE"]["eligible"]
    assert actions(guidance)["QUARANTINE"]["eligible"]


def test_proposed_mapping_recommends_verification_with_owner_approval():
    guidance = case_guidance(
        "team",
        {
            "status": "NEEDS_REVIEW",
            "decision": {"disposition": "CROSSWALK", "reason": "EXISTING_EXPLICIT_CROSSWALK"},
            "affected_fixtures": ["a", "b"],
        },
    )
    assert guidance["recommended"]["action"] == "APPROVE"
    assert guidance["recommended"]["approval_required"] is True
    assert guidance["expected_impact"].startswith("2 fixtures")


def test_unproven_mapping_asks_for_evidence_never_name_based_approval():
    guidance = case_guidance(
        "team",
        {
            "status": "BLOCKED",
            "decision": {
                "disposition": "UNRESOLVED",
                "reason": "RETAINED_SOURCE_EVIDENCE_REQUIRED",
            },
            "candidates": [
                {
                    "mapping_id": "m",
                    "name": "Northside",
                    "provider": "fotmob",
                    "reason": "ALIAS_DISCOVERY_ONLY_CATEGORY_AND_FIXTURE_EVIDENCE_REQUIRED",
                }
            ],
        },
    )
    assert guidance["recommended"]["action"] == "REQUEST_EVIDENCE"
    assert not actions(guidance)["APPROVE"]["eligible"]
    assert actions(guidance)["REJECT"]["options"][0]["value"] == {"target_mapping_id": "m"}


def test_production_stage_switch_is_never_offered():
    guidance = case_guidance("stage", {"order": 8, "environment": "PRODUCTION_OR_UNREGISTERED"})
    switch = actions(guidance)["SWITCH_STAGE"]
    assert not switch["eligible"] and "prohibited" in switch["blocked_reason"]
    assert not actions(guidance)["REHEARSE_STAGE"]["eligible"]
    assert guidance["recommended"] is None


def test_file_exclusion_is_prepopulated_with_the_exact_case():
    guidance = case_guidance(
        "resource",
        {
            "case_key": "resource:1",
            "verification": {"status": "BLOCKED", "reason": "MISSING"},
            "registered_files": [{"kind": "SOURCE_RESOURCE", "path": "raw/a.json"}],
        },
    )
    assert guidance["recommended"]["action"] == "RECOVER"
    assert actions(guidance)["EXCLUDE"]["options"][0]["value"] == {"exclusion_scope": "resource:1"}


def test_plain_language_never_shows_raw_codes():
    assert humanize("RETAINED_SOURCE_EVIDENCE_REQUIRED").startswith("The provider")
    assert humanize("SOME_NEW_REASON; detail") == "Some new reason."
    assert (
        item_summary(
            "results",
            {
                "status": "NOT_YET_CHECKED",
                "identity_status": "VERIFIED",
                "routed": True,
                "due": True,
            },
        )["next_step"]
        == "Recover missing result"
    )


def test_overview_reports_unknown_sections_as_unknown_not_zero():
    rows = {row["key"]: row["count"] for row in categories({"identity": {"VERIFIED": 3}})}
    assert rows["needs_attention"] is None and rows["ready_for_review"] == 0
    ranked = priorities({"fixtures": {"BLOCKED": 2}, "identity": {"NEEDS_REVIEW": 1}})
    assert [item["priority"] for item in ranked] == [1, 2]
    assert ranked[0]["action"] == "Inspect history qualification"
    # Quarantine is reassessed automatically; a proposed match needs the owner.
    assert [item["decision"] for item in ranked] == ["AUTOMATIC", "OWNER"]
