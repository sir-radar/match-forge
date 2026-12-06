"""Owner Mark as Duplicate (V3 F10/F11) on a disposable database.

Selection across dates and split team identities, the evidence gate, consolidation
through governed resolution rows and prediction lineage, replay, blocked submissions
and governed reversal all run against real tables through the Resolution Center bridge.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from football.product import fixture_duplicate_reports as duplicates
from football.product.resolution_center import execute
from football.product.resolution_errors import ResolutionError
from psycopg import Connection

from tests.integration.test_fixture_same_event import (
    IPSWICH_A,
    IPSWICH_B,
    PROVIDER_A,
    PROVIDER_B,
    SATURDAY,
    SPURS_A,
    SPURS_B,
    _fixture,
    _seed,
    forecast,
)
from tests.integration.test_team_identity_correction import isolated_database

OWNER = "owner:0123456789abcdef"


@pytest.fixture
def connection() -> Iterator[Connection[Any]]:
    with isolated_database() as url, psycopg.connect(url) as c:
        _seed(c)
        c.commit()
        yield c


def _bridge(c: Connection[Any], operation: str, body: dict[str, Any], actor: str = "") -> Any:
    request: dict[str, Any] = {"operation": operation, "view": "", "body": body}
    if actor:
        request["actor"] = actor
    return execute(c, None, None, request)  # type: ignore[arg-type]


def _served(c: Connection[Any], *fixtures: UUID) -> set[UUID]:
    return {
        row[0]
        for row in c.execute(
            "SELECT fixture_id FROM football.product_serving_fixtures "
            "WHERE fixture_id=ANY(%s::uuid[])",
            (list(fixtures),),
        )
    }


def _submit(c: Connection[Any], fixtures: list[UUID], **extra: Any) -> dict[str, Any]:
    preview = _bridge(c, "duplicate_preview", {"fixture_ids": [str(f) for f in fixtures]})
    body = {
        "fixture_ids": [str(f) for f in fixtures],
        "reason": "Same match listed twice",
        "evidence_version": preview["evidence_version"],
        "request_id": str(uuid4()),
        "confirm_same_occurrence": True,
        **extra,
    }
    return {"preview": preview, "body": body, "result": _bridge(c, "duplicate_submit", body, OWNER)}


def test_cross_date_split_copy_consolidates_keeps_predictions_and_reverses(
    connection: Connection[Any],
) -> None:
    c = connection
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    # The provider's copy carries a wrong kickoff a day later and its own team IDs.
    copy = _fixture(c, 2, SPURS_B, IPSWICH_B, SATURDAY + timedelta(days=1), score=None,
                    verified=False, provider=PROVIDER_B)  # fmt: skip
    issued = forecast(c, copy, SATURDAY - timedelta(days=1))
    c.commit()
    assert _served(c, final, copy) == {final, copy}

    found = _bridge(c, "duplicate_search", {"q": f"Team {SPURS_B.int}"})["items"]
    assert [item["fixture_id"] for item in found] == [str(copy)]
    by_id = _bridge(c, "duplicate_search", {"q": str(final)})["items"]
    assert by_id[0]["served"] and by_id[0]["fixture_id"] == str(final)

    with pytest.raises(ResolutionError):
        _bridge(c, "duplicate_submit", {"fixture_ids": [str(final), str(copy)]})
    submitted = _submit(c, [final, copy])
    preview, result = submitted["preview"], submitted["result"]
    assert preview["status"] == "QUALIFIED" and preview["blockers"] == []
    assert {"DIFFERENT_KICKOFFS", "SPLIT_TEAM_IDENTITY"} <= set(preview["warnings"])
    assert preview["recommended_survivor_id"] == str(final)
    assert result["status"] == "CONSOLIDATED", result
    assert result["hidden_fixture_ids"] == [str(copy)]
    assert result["verification"] == {"status": "VERIFIED", "failures": []}
    assert result["preserved"]["forecasts"] == 1
    c.commit()

    assert _served(c, final, copy) == {final}
    lineage = c.execute(
        "SELECT forecast_id FROM football.product_prematch_forecasts WHERE fixture_id=%s",
        (final,),
    ).fetchall()
    assert issued in {row[0] for row in lineage}
    aliases = c.execute(
        "SELECT team_id FROM football.product_team_aliases WHERE provider_code='owner_review'"
    ).fetchall()
    assert {row[0] for row in aliases} == {SPURS_A, IPSWICH_A}

    # A replay returns the recorded outcome; reusing the request ID differently is refused.
    replay = _bridge(c, "duplicate_submit", submitted["body"], OWNER)
    assert replay["replayed"] and replay["survivor_id"] == str(final)
    with pytest.raises(ResolutionError):
        _bridge(c, "duplicate_submit", {**submitted["body"], "reason": "changed"}, OWNER)
    again = _bridge(c, "duplicate_preview", {"fixture_ids": [str(final), str(copy)]})
    assert again["status"] == "ALREADY_RESOLVED"

    status = _bridge(c, "duplicate_status", {"fixture_id": str(copy)})["items"]
    assert status[0]["status"] == "CONSOLIDATED"
    assert status[0]["fixtures"][str(copy)]["served"] is False

    reversal = {
        "submission_request_id": submitted["body"]["request_id"],
        "reason": "Owner corrected the decision",
        "request_id": str(uuid4()),
    }
    with pytest.raises(ResolutionError):
        _bridge(c, "duplicate_reverse", reversal)
    undone = _bridge(c, "duplicate_reverse", reversal, OWNER)
    assert undone["status"] == "REVERSED" and undone["removed_aliases"] == 2
    c.commit()
    assert _served(c, final, copy) == {final, copy}
    assert _bridge(c, "duplicate_status", {"fixture_id": str(copy)})["items"][1]["status"] == (
        "REVERSED"
    )
    with pytest.raises(ValueError, match="already reversed"):
        _bridge(c, "duplicate_reverse", {**reversal, "request_id": str(uuid4())}, OWNER)


def test_triplicate_consolidates_into_the_final_copy(connection: Connection[Any]) -> None:
    c = connection
    kickoff = SATURDAY
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, kickoff, score=(1, 1), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    copies = [
        _fixture(
            c,
            n,
            SPURS_A,
            IPSWICH_A,
            kickoff + timedelta(hours=n),
            score=None,
            verified=False,
            provider=PROVIDER_B,
        )  # fmt: skip
        for n in (2, 3)
    ]
    c.commit()
    result = _submit(c, [copies[1], final, copies[0]])["result"]
    assert result["status"] == "CONSOLIDATED", result
    assert result["survivor_id"] == str(final)
    assert sorted(result["hidden_fixture_ids"]) == sorted(str(f) for f in copies)
    c.commit()
    assert _served(c, final, *copies) == {final}


def test_unsafe_selections_are_blocked_recorded_and_change_nothing(
    connection: Connection[Any],
) -> None:
    c = connection
    first = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    conflicting = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY + timedelta(days=2), score=(0, 1),
                           verified=True, provider=PROVIDER_B)  # fmt: skip
    reverse_leg = _fixture(c, 3, IPSWICH_A, SPURS_A, SATURDAY + timedelta(days=3), score=None,
                           verified=True)  # fmt: skip
    next_season = _fixture(c, 4, SPURS_A, IPSWICH_A, SATURDAY + timedelta(days=200),
                           score=None, verified=True)  # fmt: skip
    scheduled = _fixture(c, 5, SPURS_A, IPSWICH_A, SATURDAY + timedelta(days=1), score=None,
                         verified=False, provider=PROVIDER_B)  # fmt: skip
    c.commit()

    def blockers(*fixtures: UUID, preferred: UUID | None = None) -> list[str]:
        body: dict[str, Any] = {"fixture_ids": [str(f) for f in fixtures]}
        if preferred:
            body["preferred_fixture_id"] = str(preferred)
        preview = _bridge(c, "duplicate_preview", body)
        assert preview["status"] == "BLOCKED"
        return list(preview["blockers"])

    assert "SCORE_CONFLICT" in blockers(first, conflicting)
    assert "REVERSED_PAIRING_IS_ANOTHER_MEETING" in blockers(first, reverse_leg)
    assert "KICKOFFS_MORE_THAN_60_DAYS_APART" in blockers(first, next_season)
    assert {"SURVIVOR_LACKS_FINAL_RESULT", "SURVIVOR_NOT_VERIFIED"} <= set(
        blockers(first, scheduled, preferred=scheduled)
    )

    outcome = _submit(c, [first, conflicting])["result"]
    assert outcome["status"] == "BLOCKED" and "SCORE_CONFLICT" in outcome["blockers"]
    c.commit()
    assert _served(c, first, conflicting) == {first, conflicting}
    recorded = c.execute(
        "SELECT action FROM football.resolution_review_events WHERE case_key=%s",
        (duplicates.case_key([first, conflicting]),),
    ).fetchall()
    assert recorded == [("REQUEST_EVIDENCE",)]

    with pytest.raises(ResolutionError):
        _bridge(c, "duplicate_preview", {"fixture_ids": [str(first)]})
    with pytest.raises(ResolutionError):
        _bridge(c, "duplicate_preview", {"fixture_ids": [str(first), str(uuid4())]})


def test_a_stale_preview_is_refused(connection: Connection[Any]) -> None:
    c = connection
    final = _fixture(c, 1, SPURS_A, IPSWICH_A, SATURDAY, score=(2, 0), verified=True,
                     provider=PROVIDER_A)  # fmt: skip
    copy = _fixture(c, 2, SPURS_A, IPSWICH_A, SATURDAY, score=None, verified=False,
                    provider=PROVIDER_B)  # fmt: skip
    c.commit()
    preview = _bridge(c, "duplicate_preview", {"fixture_ids": [str(final), str(copy)]})
    c.execute(
        "UPDATE football.product_fixtures SET status='LIVE',home_score=1,away_score=0 "
        "WHERE fixture_id=%s",
        (copy,),
    )
    c.commit()
    body = {
        "fixture_ids": [str(final), str(copy)],
        "reason": "Same match",
        "evidence_version": preview["evidence_version"],
        "request_id": str(uuid4()),
        "confirm_same_occurrence": True,
    }
    with pytest.raises(ValueError, match="preview again"):
        _bridge(c, "duplicate_submit", body, OWNER)
    c.rollback()
    assert _served(c, final, copy) == {final, copy}
