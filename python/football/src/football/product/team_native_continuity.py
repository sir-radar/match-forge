"""ProductTeamNativeContinuityMergeV1: a provider native re-pointed to another team.

AUTHORIZE_EVIDENCE_VERIFIED_TEAM_IDENTITY_RECONCILIATION_V1 (5 December 2026). When a
provider team mapping moved to another canonical team (a crosswalk, a verified
admission), history and fixtures written under the earlier team kept its ID and no
mapping led to it any more (provider-integrity-center.md,
IDENTITY_ORPHANED_TEAM_IDS_AFTER_CROSSWALK_CHANGE). If every provider native the
earlier team ever had now resolves to one team, the providers themselves say it is
that club: the earlier team merges into it through the shared exclusions, lineage
checks, backup-gated batches and after-merge verification of R08_ID. Anything less
certain is held with its reasons and never merged.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.domain import stable_id
from football.product.schedule_corroboration import category
from football.storage.locks import FIXTURE_CROSSWALK_LOCK, IDENTITY_ADMISSION_LOCK, acquire_locks

CONTRACT = "ProductTeamNativeContinuityMergeV1"
DECISION = "AUTHORIZE_EVIDENCE_VERIFIED_TEAM_IDENTITY_RECONCILIATION_V1"
# Providers whose team ID is stable_id("team", provider, native, country): a team never
# mapped can still be traced to the native that produced it.
NAME_BASED = ("openfootball", "football_data_uk")

# Teams that history or fixtures reference, that are not absorbed by a merge, and that
# no current provider mapping, effective mapping or alias leads to.
_ORPHANS = """
WITH referenced AS (
    SELECT home_team_id AS team FROM football.product_team_match_history
    UNION SELECT away_team_id FROM football.product_team_match_history
    UNION SELECT home_team_id FROM football.product_fixtures
    UNION SELECT away_team_id FROM football.product_fixtures),
live AS (
    SELECT DISTINCT football.product_team_merge_at(team, statement_timestamp()) AS root
      FROM (SELECT team_id AS team FROM football.team_provider_mappings WHERE valid_to IS NULL
            UNION SELECT effective_team_id FROM football.product_effective_team_mappings
             WHERE valid_to IS NULL
            UNION SELECT team_id FROM football.product_team_aliases) mapped)
SELECT r.team, t.name, coalesce(t.origin_country, t.country)
  FROM referenced r
  LEFT JOIN football.product_teams t ON t.team_id = r.team
 WHERE football.product_team_merge_at(r.team, statement_timestamp()) = r.team
   AND r.team NOT IN (SELECT root FROM live WHERE root IS NOT NULL)
 ORDER BY r.team
"""

# The same test for one team, rechecked at apply under the identity fence.
_STILL_ORPHANED = """
SELECT t.name, coalesce(t.origin_country, t.country) FROM football.product_teams t
 WHERE t.team_id = %(team)s
   AND football.product_team_merge_at(%(team)s, statement_timestamp()) = %(team)s
   AND NOT EXISTS (SELECT 1 FROM football.team_provider_mappings
                    WHERE valid_to IS NULL AND team_id = %(team)s)
   AND NOT EXISTS (SELECT 1 FROM football.product_effective_team_mappings
                    WHERE valid_to IS NULL AND effective_team_id = %(team)s)
   AND NOT EXISTS (SELECT 1 FROM football.product_team_aliases WHERE team_id = %(team)s)
   AND NOT EXISTS (SELECT 1 FROM football.product_team_merge_decisions d
                    WHERE d.survivor_team_id = %(team)s AND d.disposition = 'MERGED')
"""

_NATIVES = """
SELECT DISTINCT p.code, m.provider_team_id
  FROM football.team_provider_mappings m JOIN football.providers p ON p.id = m.provider_id
 WHERE m.team_id = %s
"""

_CURRENT = """
SELECT DISTINCT football.product_team_merge_at(m.team_id, statement_timestamp())
  FROM football.team_provider_mappings m JOIN football.providers p ON p.id = m.provider_id
 WHERE p.code = %s AND m.provider_team_id = %s AND m.valid_to IS NULL
"""

# History rows of the earlier team on a day the later team played in another
# competition. A row is a duplicate copy (one match stored twice, as the OpenFootball
# -full files did) when the later team has the same match that day: same side,
# same opponent after merges and same score. Any other same-day row is a conflict.
_SAME_DAY = """
WITH rows AS (
    SELECT h.fixture_id, h.kickoff_at::date AS day, h.competition_id AS competition,
           h.home_team_id = v.team AS home,
           football.product_team_merge_at(
               CASE WHEN h.home_team_id = v.team THEN h.away_team_id ELSE h.home_team_id END,
               statement_timestamp()) AS opponent,
           h.home_goals, h.away_goals, v.team
      FROM football.product_team_match_history h,
           LATERAL (VALUES (%(absorbed)s::uuid), (%(survivor)s::uuid)) v(team)
     WHERE v.team IN (h.home_team_id, h.away_team_id)),
crossed AS (
    SELECT a.fixture_id,
           bool_or(a.home = b.home AND a.opponent = b.opponent
                   AND (a.home_goals, a.away_goals)
                       IS NOT DISTINCT FROM (b.home_goals, b.away_goals))
               AS duplicate
      FROM rows a JOIN rows b
        ON a.team = %(absorbed)s AND b.team = %(survivor)s
       AND a.day = b.day AND a.competition <> b.competition
     GROUP BY a.fixture_id)
SELECT count(*) FILTER (WHERE NOT duplicate), count(*) FILTER (WHERE duplicate) FROM crossed
"""


def _sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def native_evidence(
    connection: Connection[Any], team: UUID, name: str | None, country: str | None
) -> tuple[UUID | None, dict[str, Any]]:
    """Where the natives of a disconnected team resolve now, and the one team if single."""
    natives = [tuple(row) for row in connection.execute(_NATIVES, (team,)).fetchall()]
    derived = False
    if not natives and name:
        natives = [
            (code, name)
            for code in NAME_BASED
            if stable_id("team", code, name, country or "") == team
        ]
        derived = bool(natives)
    targets: set[UUID] = set()
    for code, native in natives:
        targets.update(row[0] for row in connection.execute(_CURRENT, (code, native)))
    evidence = {
        "absorbed_name": name,
        "natives": sorted([list(item) for item in natives]),
        "native_from_deterministic_id": derived,
        "native_targets": sorted(str(target) for target in targets),
    }
    survivor = next(iter(targets)) if len(targets) == 1 else None
    return (survivor if survivor != team else None), evidence


def discover(connection: Connection[Any]) -> dict[UUID, tuple[UUID | None, dict[str, Any]]]:
    """Each disconnected team, the team its natives resolve to (None: held) and why."""
    return {
        team: native_evidence(connection, team, name, country)
        for team, name, country in connection.execute(_ORPHANS).fetchall()
    }


def discover_teams(
    connection: Connection[Any], teams: Iterable[UUID]
) -> dict[UUID, tuple[UUID | None, dict[str, Any]]]:
    """``discover`` limited to the named teams, for a targeted plan."""
    found: dict[UUID, tuple[UUID | None, dict[str, Any]]] = {}
    for team in sorted(set(teams), key=str):
        orphan = connection.execute(_STILL_ORPHANED, {"team": team}).fetchone()
        if orphan:
            found[team] = native_evidence(connection, team, orphan[0], orphan[1])
    return found


def _reasons(
    connection: Connection[Any], absorbed: UUID, survivor: UUID
) -> tuple[list[str], dict[str, Any]]:
    from football.product import team_identity_reconciliation as reconciliation

    reasons: list[str] = []
    names = reconciliation._names(connection, (absorbed, survivor))
    if category(names.get(absorbed, "")) != category(names.get(survivor, "")):
        reasons.append("CATEGORY_MARKERS_DIFFER")
    meets = connection.execute(
        """SELECT count(*) FROM football.product_team_match_history
            WHERE (home_team_id, away_team_id) IN ((%(a)s, %(b)s), (%(b)s, %(a)s))""",
        {"a": absorbed, "b": survivor},
    ).fetchone()
    if meets and meets[0]:
        reasons.append(f"TEAMS_MEET:{meets[0]}")
    same_day = connection.execute(
        _SAME_DAY, {"absorbed": absorbed, "survivor": survivor}
    ).fetchone()
    conflicts, duplicates = same_day if same_day else (0, 0)
    if conflicts:
        reasons.append(f"SAME_DAY_IN_DIFFERENT_COMPETITIONS:{conflicts}")
    reasons.extend(reconciliation._exclusions(connection, (absorbed, survivor)))
    holds, lineage = reconciliation.merge_lineage_holds(connection, (absorbed, survivor), survivor)
    reasons.extend(holds)
    facts = {
        "names": {"survivor": names.get(survivor), "absorbed": names.get(absorbed)},
        "same_day_duplicate_copies": duplicates,
        "merge_lineage": list(lineage),
    }
    return reasons, facts


def evaluate(
    connection: Connection[Any], absorbed: UUID, survivor: UUID | None, native: dict[str, Any]
) -> Any:
    """One disconnected team against the team its natives now resolve to."""
    from football.product.team_identity_reconciliation import PairEvaluation

    result = PairEvaluation((absorbed, survivor or absorbed), contract=CONTRACT)
    if survivor is None:
        result.contract = None
        result.reasons.append(
            "NATIVES_RESOLVE_TO_SEVERAL_TEAMS"
            if len(native["native_targets"]) > 1
            else "NO_CURRENT_NATIVE_MAPPING"
        )
        result.evidence = {"contract": CONTRACT, "native": native}
        return result
    reasons, facts = _reasons(connection, absorbed, survivor)
    result.reasons.extend(reasons)
    result.survivor, result.absorbed = survivor, absorbed
    result.lineage = tuple(facts["merge_lineage"])
    result.evidence = {
        "contract": CONTRACT,
        "decision": DECISION,
        "survivor_team_id": str(survivor),
        "absorbed_team_id": str(absorbed),
        "native": native,
        "thresholds": {"native_targets": 1, "same_day_conflicts": 0, "meetings": 0},
        **facts,
        "gate": {"passed": not reasons, "failures": sorted(set(reasons))},
    }
    result.evidence_sha256 = _sha256(result.evidence)
    result.status = "ELIGIBLE" if not reasons else "HELD"
    return result


def evaluations(
    connection: Connection[Any], skip: set[UUID] | frozenset[UUID] = frozenset()
) -> list[Any]:
    """Every disconnected team not already part of another candidate pair."""
    return [
        evaluate(connection, absorbed, survivor, native)
        for absorbed, (survivor, native) in sorted(discover(connection).items())
        if absorbed not in skip and survivor not in skip
    ]


def apply(connection: Connection[Any], evaluation: Any) -> dict[str, Any]:
    """Record one eligible merge after rebuilding its evidence under the identity fence."""
    if not evaluation.eligible or evaluation.survivor is None or evaluation.absorbed is None:
        raise ValueError("only an eligible evaluation can be applied")
    with connection.transaction() as transaction:
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK, FIXTURE_CROSSWALK_LOCK))
        result: dict[str, Any] = {
            "survivor_team_id": str(evaluation.survivor),
            "absorbed_team_id": str(evaluation.absorbed),
            "applied": False,
        }
        orphan = connection.execute(_STILL_ORPHANED, {"team": evaluation.absorbed}).fetchone()
        survivor, current = (
            native_evidence(connection, evaluation.absorbed, orphan[0], orphan[1])
            if orphan
            else (None, {})
        )
        if survivor != evaluation.survivor:
            transaction.force_rollback = True
            return result | {"status": "REFUSED_NATIVE_CHANGED"}
        rebuilt = evaluate(connection, evaluation.absorbed, evaluation.survivor, current)
        result["evidence_sha256"] = rebuilt.evidence_sha256
        if not rebuilt.eligible:
            transaction.force_rollback = True
            return result | {"status": "REFUSED_GATE", "failures": rebuilt.evidence["gate"]}
        if rebuilt.evidence_sha256 != evaluation.evidence_sha256:
            transaction.force_rollback = True
            return result | {"status": "REFUSED_EVIDENCE_CHANGED"}
        row = connection.execute(
            """INSERT INTO football.product_team_merge_decisions (contract, disposition,
                   survivor_team_id, absorbed_team_id, evidence, evidence_sha256,
                   approval_reference)
               VALUES (%s, 'MERGED', %s, %s, %s, %s, %s) RETURNING decision_id""",
            (
                CONTRACT,
                rebuilt.survivor,
                rebuilt.absorbed,
                Jsonb(rebuilt.evidence),
                rebuilt.evidence_sha256,
                f"{CONTRACT}:{DECISION}:{rebuilt.evidence_sha256}",
            ),
        ).fetchone()
        assert row is not None
        return result | {"status": "APPLIED", "applied": True, "decision_id": str(row[0])}
