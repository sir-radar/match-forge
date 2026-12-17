"""Legacy V1 policy-bound team reconciliation worker (ProductTeamMergeAutomationPolicyV1).

Superseded for new V3 work by ``football.product.team_identity_reconciliation``; retained
for existing V1 CLI and ``tests/integration/test_team_reconciliation.py`` compatibility.

``team-reconciliation`` classifies every census candidate under the approved policy
and records an auditable run. By default it is a dry run: nothing but the run and
its outcomes is written. ``--apply`` merges eligible two-ID pairs only when every
activation gate passes, through the existing ``apply_merge`` and ``reverse_merge``.
Uncertain, conflicting or multi-ID candidates are held, never guessed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.types.json import Jsonb

from football.identity.names import fold
from football.product.domain import stable_id
from football.product.team_merge import (
    apply_merge,
    census,
    preview,
    reverse_merge,
)

POLICY_VERSION = "ProductTeamMergeAutomationPolicyV1"
POLICY_DECISION = "APPROVE_PRODUCT_TEAM_MERGE_AUTOMATION_POLICY_V1"
POLICY_EVIDENCE = (
    "docs/evidence/owner-decision-approve-team-merge-automation-policy-2026-11-18.json"
)
MIN_SHARED = 5
MIN_PAIRS_PER_SEASON = 3
FIRST_BATCH = 3
LATER_BATCH = 10
CLEAN_SYNC = timedelta(days=7)
LIVE_SYNC_PROVIDERS = ("api_football", "fotmob", "pitchapi")
WORKER_LOCK = "product-team-reconciliation"
# Words that say nothing about which club a name means.
GENERIC_NAME_WORDS = frozenset(
    {"fc", "cf", "sc", "ac", "afc", "cd", "sd", "ud", "ca", "club", "de", "the", "and"}
)


@dataclass(slots=True)
class Classification:
    """What the policy decides for one census group."""

    team_ids: tuple[UUID, ...]
    survivor: UUID | None = None
    absorbed: UUID | None = None
    reasons: list[str] = field(default_factory=list)
    evidence_sha256: str | None = None
    survivor_checks: dict[str, str | None] = field(default_factory=dict)

    @property
    def group_key(self) -> str:
        return ",".join(sorted(map(str, self.team_ids)))

    @property
    def eligible(self) -> bool:
        return not self.reasons and self.survivor is not None


@dataclass(frozen=True, slots=True)
class Gate:
    name: str
    passed: bool
    detail: dict[str, Any]

    def record(self) -> dict[str, Any]:
        return {"gate": self.name, "passed": self.passed, "detail": self.detail}


@dataclass(frozen=True, slots=True)
class WorkerConfig:
    repository_root: Path
    release_agent_state: Path | None
    sync_prevention_deployed_at: datetime | None = None


# --- grouping -------------------------------------------------------------------


def census_groups(candidates: Iterable[dict[str, Any]]) -> list[tuple[UUID, ...]]:
    """Connected groups of team IDs that share census evidence."""
    parent: dict[UUID, UUID] = {}

    def find(team: UUID) -> UUID:
        parent.setdefault(team, team)
        while parent[team] != team:
            parent[team] = parent[parent[team]]
            team = parent[team]
        return team

    for candidate in candidates:
        left, right = map(UUID, candidate["teams"])
        parent[find(left)] = find(right)
    groups: dict[UUID, set[UUID]] = defaultdict(set)
    for team in list(parent):
        groups[find(team)].add(team)
    return sorted((tuple(sorted(group)) for group in groups.values()), key=lambda g: g[0])


def names_share_a_word(left: str | None, right: str | None) -> bool:
    def words(name: str | None) -> set[str]:
        return set(re.findall(r"[a-z0-9]+", fold(name or ""))) - GENERIC_NAME_WORDS

    return bool(words(left) & words(right))


# --- survivor selection ---------------------------------------------------------


def _provider_scoped(connection: Connection[Any], team: UUID) -> bool:
    """A team ID that only stands for one provider's native ID, not a verified club."""
    rows = connection.execute(
        """SELECT p.code,m.provider_team_id FROM football.team_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id WHERE m.team_id=%s""",
        (team,),
    ).fetchall()
    return any(stable_id("provider-scoped-team", code, native) == team for code, native in rows)


def _live_sync_mappings(connection: Connection[Any], team: UUID) -> int:
    row = connection.execute(
        """SELECT count(*) FROM football.product_effective_team_mappings m
           JOIN football.providers p ON p.id=m.provider_id
           WHERE m.effective_team_id=%s AND m.valid_to IS NULL AND p.code=ANY(%s)
             AND football.product_mapping_trusted('team',m.id,m.effective_team_id)""",
        (team, list(LIVE_SYNC_PROVIDERS)),
    ).fetchone()
    return int(row[0]) if row else 0


def _upcoming_verified(connection: Connection[Any], team: UUID) -> int:
    row = connection.execute(
        """SELECT count(*) FROM football.product_fixtures
           WHERE %s IN (home_team_id,away_team_id) AND status='SCHEDULED'
             AND identity_status='VERIFIED' AND kickoff_at>statement_timestamp()""",
        (team,),
    ).fetchone()
    return int(row[0]) if row else 0


def _one_side(left: UUID, right: UUID, left_holds: bool, right_holds: bool) -> UUID | None:
    if left_holds == right_holds:
        return None
    return left if left_holds else right


def choose_survivor(
    connection: Connection[Any], left: UUID, right: UUID
) -> tuple[UUID | None, list[str], dict[str, str | None]]:
    """Each check names an ID or abstains; disagreement or all abstaining holds the pair.

    History integrity is checked on the chosen orientation by the exclusions, because a
    merge always keeps one eligible copy of each paired match.
    """
    reasons: list[str] = []
    scoped = (_provider_scoped(connection, left), _provider_scoped(connection, right))
    if all(scoped):
        reasons.append("SURVIVOR_BOTH_PROVIDER_SCOPED")
    upcoming = (_upcoming_verified(connection, left), _upcoming_verified(connection, right))
    if all(upcoming):
        reasons.append("SURVIVOR_SPLIT_UPCOMING_SCHEDULE")
    checks: dict[str, UUID | None] = {
        "canonical_identity": _one_side(left, right, not scoped[0], not scoped[1]),
        "provider_mappings": _one_side(
            left,
            right,
            _live_sync_mappings(connection, left) > 0,
            _live_sync_mappings(connection, right) > 0,
        ),
        "operational_fixtures": _one_side(left, right, upcoming[0] > 0, upcoming[1] > 0),
    }
    named = {team for team in checks.values() if team is not None}
    recorded = {name: str(team) if team else None for name, team in checks.items()}
    if reasons:
        return None, reasons, recorded
    if len(named) > 1:
        return None, ["SURVIVOR_CHECKS_DISAGREE"], recorded
    if not named:
        return None, ["SURVIVOR_UNDETERMINED"], recorded
    return named.pop(), [], recorded


# --- exclusions -----------------------------------------------------------------


def _fixtures_of(connection: Connection[Any], teams: Sequence[UUID]) -> list[UUID]:
    return [
        row[0]
        for row in connection.execute(
            """SELECT fixture_id FROM football.product_fixtures
               WHERE home_team_id=ANY(%s) OR away_team_id=ANY(%s)""",
            (list(teams), list(teams)),
        ).fetchall()
    ]


def exclusions(
    connection: Connection[Any], teams: Sequence[UUID], pairs: list[dict[str, Any]]
) -> list[str]:
    """Policy holds for one oriented pair: identity, results, history and quarantine."""
    reasons: list[str] = []
    paired = sorted(
        {
            UUID(pair[key])
            for pair in pairs
            for key in ("absorbed_fixture_id", "survivor_fixture_id")
        }
    )
    owned = sorted(set(_fixtures_of(connection, teams)) | set(paired))
    if connection.execute(
        """SELECT EXISTS (SELECT 1 FROM football.product_fixtures
               WHERE identity_status<>'VERIFIED' AND (fixture_id=ANY(%s) OR (
                   (home_team_id=ANY(%s) OR away_team_id=ANY(%s))
                   AND status='SCHEDULED' AND kickoff_at>statement_timestamp())))""",
        (paired, list(teams), list(teams)),
    ).fetchone() == (True,):
        reasons.append("UNRESOLVED_FIXTURE_IDENTITY")
    if connection.execute(
        """SELECT EXISTS (
               SELECT 1 FROM football.match_provider_mappings m
               JOIN football.providers p ON p.id=m.provider_id
               CROSS JOIN LATERAL (
                   SELECT d.disposition FROM football.product_provider_mapping_decisions d
                   WHERE d.provider_code=p.code AND d.provider_match_id=m.provider_match_id
                   ORDER BY d.observed_at DESC LIMIT 1) latest
               WHERE m.match_id=ANY(%s) AND m.valid_to IS NULL
                 AND latest.disposition IN ('REVIEW_REQUIRED','CONTRADICTORY'))""",
        (owned,),
    ).fetchone() == (True,):
        reasons.append("OPEN_PROVIDER_MAPPING_REVIEW")
    if any(pair["in_history"] == [False, False] for pair in pairs):
        reasons.append("MISSING_ELIGIBLE_RESULT")
    one_sided = [pair for pair in pairs if sum(pair["in_history"]) == 1]
    if one_sided and connection.execute(
        """SELECT EXISTS (SELECT 1 FROM (
               SELECT DISTINCT ON (fixture_id) eligible
               FROM football.product_match_history_decisions
               WHERE fixture_id=ANY(%s) ORDER BY fixture_id,decided_at DESC,decision_id DESC) d
               WHERE NOT d.eligible)""",
        (
            [
                UUID(
                    pair["survivor_fixture_id" if pair["in_history"][0] else "absorbed_fixture_id"]
                )
                for pair in one_sided
            ],
        ),
    ).fetchone() == (True,):
        reasons.append("HISTORY_ELIGIBILITY_CONFLICT")
    if connection.execute(
        """SELECT EXISTS (SELECT 1 FROM football.fixture_identity_resolutions
               WHERE active AND resolution_status<>'UNIQUE'
                 AND (member_fixture_id=ANY(%s) OR representative_fixture_id=ANY(%s)))""",
        (owned, owned),
    ).fetchone() == (True,):
        reasons.append("ACTIVE_FIXTURE_RESOLUTION")
    if connection.execute(
        """SELECT EXISTS (SELECT 1 FROM football.product_result_quarantines
               WHERE released_at IS NULL AND fixture_id=ANY(%s))""",
        (owned,),
    ).fetchone() == (True,):
        reasons.append("ACTIVE_RESULT_QUARANTINE")
    return reasons


def _earlier_decision(connection: Connection[Any], teams: Sequence[UUID]) -> bool:
    row = connection.execute(
        """SELECT EXISTS (SELECT 1 FROM football.product_team_merge_decisions
               WHERE survivor_team_id=ANY(%s) OR absorbed_team_id=ANY(%s))""",
        (list(teams), list(teams)),
    ).fetchone()
    return row == (True,)


def classify_group(
    connection: Connection[Any], group: tuple[UUID, ...], names: dict[UUID, str | None]
) -> Classification:
    """Apply the policy's eligibility, survivor and exclusion rules to one group."""
    result = Classification(group)
    if len(group) != 2:
        result.reasons.append("MULTI_ID_GROUP")
        return result
    left, right = group
    if _earlier_decision(connection, group):
        result.reasons.append("EARLIER_MERGE_DECISION")
    if not names_share_a_word(names.get(left), names.get(right)):
        result.reasons.append("NAMES_SHARE_NO_WORD")
    survivor, held, result.survivor_checks = choose_survivor(connection, left, right)
    result.reasons.extend(held)
    if survivor is None:
        return result
    absorbed = right if survivor == left else left
    result.survivor, result.absorbed = survivor, absorbed
    planned = preview(connection, survivor, absorbed, MIN_PAIRS_PER_SEASON)
    evidence = planned["evidence"]
    result.evidence_sha256 = planned["evidence_sha256"]
    result.reasons.extend(
        "GATE_" + failure.split(":", 1)[0] for failure in evidence["gate"]["failures"]
    )
    result.reasons.extend(exclusions(connection, group, evidence["pairs"]))
    result.reasons = sorted(set(result.reasons))
    return result


def classify(connection: Connection[Any]) -> tuple[dict[str, Any], list[Classification]]:
    found = census(connection, MIN_SHARED)
    teams = {UUID(team) for candidate in found["candidates"] for team in candidate["teams"]}
    names = dict(
        connection.execute(
            "SELECT team_id,name FROM football.product_teams WHERE team_id=ANY(%s)",
            (list(teams),),
        ).fetchall()
    )
    return found, [classify_group(connection, g, names) for g in census_groups(found["candidates"])]


# --- activation gates -----------------------------------------------------------


def _policy_gate(root: Path) -> Gate:
    try:
        status = json.loads((root / "docs/project-status.json").read_text())
        record = json.loads((root / POLICY_EVIDENCE).read_text())
    except (OSError, ValueError) as error:
        return Gate("POLICY_APPROVED", False, {"error": type(error).__name__})
    passed = POLICY_DECISION in status.get("owner_decisions", []) and (
        record.get("decision_id"),
        record.get("status"),
    ) == (POLICY_DECISION, "APPROVED")
    return Gate("POLICY_APPROVED", passed, {"decision_id": POLICY_DECISION})


def latest_activation(connection: Connection[Any]) -> tuple[bool, datetime | None, str | None]:
    row = connection.execute(
        """SELECT active,sync_prevention_deployed_at,approval_reference
           FROM football.product_team_reconciliation_activations
           WHERE policy_version=%s ORDER BY recorded_at DESC,activation_id DESC LIMIT 1""",
        (POLICY_VERSION,),
    ).fetchone()
    return (bool(row[0]), row[1], row[2]) if row else (False, None, None)


# Serving fixtures created on an absorbed ID, after both the sync fix and the merge,
# for a match its survivor already holds. Copies from before the merge are the
# duplicates the merge resolved, not recurrences.
_RECURRENCES = """
SELECT count(*) FROM football.product_team_merge_decisions d
JOIN football.product_fixtures absorbed
  ON d.absorbed_team_id IN (absorbed.home_team_id,absorbed.away_team_id)
JOIN football.matches created ON created.id=absorbed.fixture_id
 AND created.created_at>=GREATEST(%s,d.decided_at)
WHERE d.disposition='MERGED'
  AND (football.product_team_merge_current(d.absorbed_team_id,'infinity')).decision_id=d.decision_id
  AND EXISTS (SELECT 1 FROM football.product_fixtures survivor
              WHERE d.survivor_team_id IN (survivor.home_team_id,survivor.away_team_id)
                AND survivor.competition_id=absorbed.competition_id
                AND survivor.kickoff_at=absorbed.kickoff_at)
"""


def _clean_sync_gate(connection: Connection[Any], deployed: datetime | None) -> Gate:
    if deployed is None:
        return Gate(
            "CLEAN_SYNC_7_DAYS", False, {"reason": "sync prevention deployment not recorded"}
        )
    now_row = connection.execute("SELECT statement_timestamp()").fetchone()
    assert now_row is not None
    elapsed = now_row[0] - deployed
    row = connection.execute(_RECURRENCES, (deployed,)).fetchone()
    recurrences = int(row[0]) if row else 0
    return Gate(
        "CLEAN_SYNC_7_DAYS",
        elapsed >= CLEAN_SYNC and recurrences == 0,
        {
            "deployed_at": deployed.isoformat(),
            "clean_days": round(elapsed / timedelta(days=1), 2),
            "recurrences": recurrences,
        },
    )


# Matches on a merged club held only as provisional copies, including copies on a
# provider-scoped ID whose native mapping now names a member of the merge.
_STRANDED_PROVISIONAL = """
WITH merged AS (
    SELECT unnest(ARRAY[d.survivor_team_id,d.absorbed_team_id]) AS team_id
    FROM football.product_team_merge_decisions d
    WHERE d.disposition='MERGED'
      AND (football.product_team_merge_current(d.absorbed_team_id,'infinity')).decision_id
          = d.decision_id
), members AS (
    SELECT team_id FROM merged
    UNION
    SELECT old.team_id FROM football.team_provider_mappings old
    JOIN football.team_provider_mappings current
      ON current.provider_id=old.provider_id AND current.provider_team_id=old.provider_team_id
     AND current.valid_to IS NULL AND current.team_id IN (SELECT team_id FROM merged)
    WHERE old.valid_to IS NOT NULL AND old.team_id<>current.team_id
)
SELECT count(*) FROM football.product_fixtures p
WHERE p.identity_status='PROVISIONAL'
  AND (p.home_team_id IN (SELECT team_id FROM members)
       OR p.away_team_id IN (SELECT team_id FROM members))
  AND NOT football.product_fixture_is_duplicate_member(p.fixture_id, statement_timestamp())
  AND NOT EXISTS (
      SELECT 1 FROM football.product_fixtures v
      WHERE v.identity_status='VERIFIED' AND v.competition_id=p.competition_id
        AND v.kickoff_at=p.kickoff_at
        AND (v.home_team_id IN (SELECT team_id FROM members)
             OR v.away_team_id IN (SELECT team_id FROM members)))
"""


def _provisional_gate(connection: Connection[Any]) -> Gate:
    row = connection.execute(_STRANDED_PROVISIONAL).fetchone()
    stranded = int(row[0]) if row else 0
    return Gate("NO_STRANDED_PROVISIONAL_FIXTURES", stranded == 0, {"stranded": stranded})


def _parity_gate(classifications: Sequence[Classification]) -> Gate:
    unpaired = sum("GATE_NO_PAIRED_FIXTURES" in item.reasons for item in classifications)
    return Gate("CENSUS_PREVIEW_PARITY", unpaired == 0, {"no_paired_fixtures": unpaired})


def backup_gate(connection: Connection[Any], state_path: Path | None) -> Gate:
    """A verified release backup with a passing restore rehearsal after the last merge."""
    if state_path is None:
        return Gate("VERIFIED_BACKUP", False, {"reason": "release-agent state not configured"})
    try:
        state = json.loads(state_path.read_text())
        point = next(
            d["latest_point"]
            for d in state["backups"]["destinations"]
            if d.get("role") == "PRIMARY" and d.get("available")
        )
        captured = datetime.fromisoformat(point["captured_at"].replace("Z", "+00:00"))
    except (OSError, ValueError, KeyError, StopIteration, TypeError) as error:
        return Gate("VERIFIED_BACKUP", False, {"error": type(error).__name__})
    row = connection.execute(
        "SELECT max(decided_at) FROM football.product_team_merge_decisions"
    ).fetchone()
    last_decision = row[0] if row else None
    passed = point.get("restore_rehearsal") == "PASS" and (
        last_decision is None or captured > last_decision
    )
    return Gate(
        "VERIFIED_BACKUP",
        passed,
        {
            "snapshot_id": point.get("snapshot_id"),
            "captured_at": captured.isoformat(),
            "restore_rehearsal": point.get("restore_rehearsal"),
            "last_merge_decision_at": last_decision.isoformat() if last_decision else None,
        },
    )


def activation_gates(
    connection: Connection[Any],
    config: WorkerConfig,
    classifications: Sequence[Classification],
    *,
    include_activation: bool = True,
) -> list[Gate]:
    active, deployed = False, config.sync_prevention_deployed_at
    if include_activation:
        active, recorded, _ = latest_activation(connection)
        deployed = deployed or recorded
    gates = [
        _policy_gate(config.repository_root),
        _clean_sync_gate(connection, deployed),
        _provisional_gate(connection),
        _parity_gate(classifications),
        backup_gate(connection, config.release_agent_state),
    ]
    if include_activation:
        gates.append(Gate("ACTIVATED", active, {"policy_version": POLICY_VERSION}))
    return gates


# --- integrity checks -----------------------------------------------------------


def published_rows(
    connection: Connection[Any], teams: Sequence[UUID]
) -> frozenset[tuple[Any, ...]]:
    """Published forecasts and settlements touching either team.

    A merge may queue new forecasts for upcoming fixtures, so the check is that every
    row published before the merge is still present and unchanged afterwards.
    """
    fixtures = _fixtures_of(connection, teams)
    forecasts = connection.execute(
        """SELECT 'forecast',forecast_id::text,payload_sha256
           FROM football.product_prematch_forecasts WHERE fixture_id=ANY(%s)""",
        (fixtures,),
    ).fetchall()
    settlements = connection.execute(
        """SELECT 'settlement',r.prediction_id::text,r.correct::text||'@'||r.settled_at::text
           FROM football.external_prediction_results r
           WHERE r.prediction_id IN (SELECT b.prediction_id
                                     FROM football.external_prediction_bindings b
                                     WHERE b.fixture_id=ANY(%s))""",
        (fixtures,),
    ).fetchall()
    return frozenset(tuple(row) for row in [*forecasts, *settlements])


def post_merge_checks(
    connection: Connection[Any],
    survivor: UUID,
    absorbed: UUID,
    published_before: frozenset[tuple[Any, ...]] | None,
) -> dict[str, Any]:
    """The policy's checks after one merge; every value must be true."""
    duplicate_matches, absorbed_rows = connection.execute(
        """SELECT (SELECT count(*) FROM (
                       SELECT 1 FROM football.product_eligible_team_history_at(
                           statement_timestamp(),ARRAY[%(s)s]::uuid[])
                       GROUP BY competition_id,kickoff_at HAVING count(*)>1) twice),
                  (SELECT count(*) FROM football.product_eligible_team_history_at(
                       statement_timestamp(),ARRAY[%(a)s]::uuid[]))""",
        {"s": survivor, "a": absorbed},
    ).fetchone() or (None, None)
    form = connection.execute(
        """SELECT fixture_id,kickoff_at FROM football.product_official_team_results_at(
               statement_timestamp(),ARRAY[%s]::uuid[],statement_timestamp(),10)""",
        (survivor,),
    ).fetchall()
    kickoffs = [row[1] for row in form]
    checks = {
        "survivor_history_has_no_match_twice": duplicate_matches == 0,
        "absorbed_has_no_eligible_history": absorbed_rows == 0,
        "census_no_longer_counts_pair": absorbed_rows == 0,
        "form_distinct_newest_first": len({row[0] for row in form}) == len(form)
        and kickoffs == sorted(kickoffs, reverse=True),
    }
    if published_before is not None:
        checks["published_forecasts_and_settlements_unchanged"] = published_before <= (
            published_rows(connection, (survivor, absorbed))
        )
    return checks


# --- runs -----------------------------------------------------------------------


def _record_outcome(
    connection: Connection[Any],
    run_id: UUID,
    item: Classification,
    outcome: str,
    *,
    reasons: Sequence[str] | None = None,
    decision_id: str | None = None,
    checks: dict[str, Any] | None = None,
) -> None:
    connection.execute(
        """INSERT INTO football.product_team_reconciliation_outcomes (run_id,group_key,team_ids,
               survivor_team_id,absorbed_team_id,outcome,reasons,evidence_sha256,
               merge_decision_id,checks)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            run_id,
            item.group_key,
            list(item.team_ids),
            item.survivor,
            item.absorbed,
            outcome,
            list(reasons if reasons is not None else item.reasons),
            item.evidence_sha256,
            decision_id,
            Jsonb({"survivor_checks": item.survivor_checks, **(checks or {})}),
        ),
    )


def _finish(
    connection: Connection[Any],
    run_id: UUID,
    status: str,
    gates: Sequence[Gate],
    summary: dict[str, Any],
    stop_reason: str | None = None,
) -> None:
    connection.execute(
        """UPDATE football.product_team_reconciliation_runs
           SET status=%s,finished_at=clock_timestamp(),gates=%s,summary=%s,stop_reason=%s
           WHERE run_id=%s""",
        (status, Jsonb([g.record() for g in gates]), Jsonb(summary), stop_reason, run_id),
    )


def _batch_size(connection: Connection[Any]) -> int:
    row = connection.execute(
        """SELECT EXISTS (SELECT 1 FROM football.product_team_reconciliation_outcomes
                          WHERE outcome='APPLIED')"""
    ).fetchone()
    return LATER_BATCH if row == (True,) else FIRST_BATCH


def _approval_reference(run_id: UUID, item: Classification) -> str:
    return f"{POLICY_VERSION}:{POLICY_DECISION}:run={run_id}:evidence={item.evidence_sha256}"


def _apply_one(connection: Connection[Any], run_id: UUID, item: Classification) -> str | None:
    """Merge one eligible pair; on a failed check reverse it and return the stop reason."""
    assert item.survivor is not None and item.absorbed is not None
    published_before = published_rows(connection, (item.survivor, item.absorbed))
    reference = _approval_reference(run_id, item)
    applied = apply_merge(
        connection,
        item.survivor,
        item.absorbed,
        MIN_PAIRS_PER_SEASON,
        reference,
        confirm=True,
        expected_evidence_sha256=item.evidence_sha256,
    )
    if applied["status"] not in {"APPLIED", "ALREADY_APPLIED"}:
        # The evidence changed between classification and the locked rebuild.
        _record_outcome(connection, run_id, item, "HELD", reasons=["APPLY_" + applied["status"]])
        return None
    checks = post_merge_checks(connection, item.survivor, item.absorbed, published_before)
    return _settle(connection, run_id, item, applied["status"], applied["decision_id"], checks)


def _settle(
    connection: Connection[Any],
    run_id: UUID,
    item: Classification,
    status: str,
    decision: str,
    checks: dict[str, Any],
) -> str | None:
    """Record a checked merge, or reverse it and return why the worker must stop."""
    assert item.absorbed is not None
    reference = _approval_reference(run_id, item)
    if all(checks.values()):
        _record_outcome(connection, run_id, item, status, decision_id=decision, checks=checks)
        return None
    failed = sorted(name for name, ok in checks.items() if not ok)
    _record_outcome(
        connection, run_id, item, "FAILED", reasons=failed, decision_id=decision, checks=checks
    )
    reversed_ = reverse_merge(connection, item.absorbed, reference, confirm=True)
    _record_outcome(
        connection,
        run_id,
        item,
        "REVERSED",
        reasons=failed,
        decision_id=reversed_.get("decision_id"),
    )
    return f"post-merge checks failed for {item.group_key}: {', '.join(failed)}"


def _unchecked_policy_merges(connection: Connection[Any]) -> list[tuple[str, UUID, UUID, str]]:
    """Merges this policy recorded whose outcome was never written (a crashed pass)."""
    return [
        (str(row[0]), row[1], row[2], row[3])
        for row in connection.execute(
            """SELECT d.decision_id,d.survivor_team_id,d.absorbed_team_id,d.evidence_sha256
               FROM football.product_team_merge_decisions d
               WHERE d.disposition='MERGED' AND d.approval_reference LIKE %s
                 AND (football.product_team_merge_current(d.absorbed_team_id,'infinity'))
                     .decision_id=d.decision_id
                 AND NOT EXISTS (SELECT 1 FROM football.product_team_reconciliation_outcomes o
                                 WHERE o.merge_decision_id=d.decision_id)
               ORDER BY d.decided_at""",
            (POLICY_VERSION + ":%",),
        ).fetchall()
    ]


def _recover(connection: Connection[Any], run_id: UUID) -> str | None:
    """Check every unrecorded policy merge before any new work; reverse failures."""
    for decision, survivor, absorbed, digest in _unchecked_policy_merges(connection):
        item = Classification(tuple(sorted((survivor, absorbed))), survivor, absorbed, [], digest)
        # The pre-merge rows are unknown after a crash; the other checks still run.
        checks = post_merge_checks(connection, survivor, absorbed, None)
        checks["recovered_after_interruption"] = True
        stop = _settle(connection, run_id, item, "ALREADY_APPLIED", decision, checks)
        if stop:
            return stop
    return None


def _try_lock(connection: Connection[Any]) -> bool:
    row = connection.execute(
        "SELECT pg_try_advisory_lock(hashtextextended(%s,0))", (WORKER_LOCK,)
    ).fetchone()
    return row == (True,)


def _start(connection: Connection[Any], mode: str) -> UUID:
    # Only this lock holder runs, so a RUNNING row left behind is a crashed pass.
    connection.execute(
        """UPDATE football.product_team_reconciliation_runs
           SET status='INTERRUPTED',finished_at=clock_timestamp(),
               stop_reason='worker stopped before finishing'
           WHERE status='RUNNING'"""
    )
    row = connection.execute(
        """INSERT INTO football.product_team_reconciliation_runs (policy_version,mode,status)
           VALUES (%s,%s,'RUNNING') RETURNING run_id""",
        (POLICY_VERSION, mode),
    ).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def _summary(classifications: Sequence[Classification], found: dict[str, Any]) -> dict[str, Any]:
    reasons: dict[str, int] = defaultdict(int)
    for item in classifications:
        for reason in item.reasons:
            reasons[reason] += 1
    return {
        "candidate_team_pairs": found["candidate_team_pairs"],
        "consistent_fixture_pairs": found["consistent_fixture_pairs"],
        "groups": len(classifications),
        "multi_id_groups": sum(len(item.team_ids) > 2 for item in classifications),
        "eligible": sum(item.eligible for item in classifications),
        "held": sum(not item.eligible for item in classifications),
        "held_reasons": dict(sorted(reasons.items())),
        "cohort": frozen_cohort(classifications),
    }


def frozen_cohort(classifications: Sequence[Classification]) -> dict[str, Any]:
    """The run's input set, fixed at classification (V3 R07).

    Every member gets exactly one outcome in the run. A member whose evidence changes
    before it is applied is held (APPLY_REFUSED_EVIDENCE_CHANGED), never applied on
    different evidence or silently dropped; the next run classifies it afresh.
    """
    members = sorted(
        (item.group_key, item.evidence_sha256 or "", ",".join(sorted(item.reasons)))
        for item in classifications
    )
    return {
        "size": len(members),
        "sha256": hashlib.sha256(json.dumps(members).encode()).hexdigest(),
    }


def run(
    connection: Connection[Any],
    config: WorkerConfig,
    *,
    apply: bool,
    classify_fn: Callable[
        [Connection[Any]], tuple[dict[str, Any], list[Classification]]
    ] = classify,
) -> dict[str, Any]:
    """One audited worker pass. ``connection`` must be in autocommit mode."""
    if not connection.autocommit:
        raise ValueError("the worker commits each step; use an autocommit connection")
    if not _try_lock(connection):
        return {"status": "BUSY"}
    try:
        run_id = _start(connection, "APPLY" if apply else "DRY_RUN")
        recovery_stop = _recover(connection, run_id)
        if recovery_stop:
            _finish(connection, run_id, "STOPPED", [], {}, recovery_stop)
            return _result(run_id, "STOPPED", [], {}, recovery_stop)
        found, classifications = classify_fn(connection)
        gates = activation_gates(connection, config, classifications)
        summary = _summary(classifications, found)
        eligible = [item for item in classifications if item.eligible]
        for item in classifications:
            if not item.eligible:
                _record_outcome(connection, run_id, item, "HELD")
        blocked = [gate.name for gate in gates if not gate.passed]
        if not apply or blocked:
            for item in eligible:
                _record_outcome(connection, run_id, item, "ELIGIBLE")
            status = "BLOCKED" if apply else "COMPLETED"
            reason = "activation gates failed: " + ", ".join(blocked) if apply else None
            _finish(connection, run_id, status, gates, summary, reason)
            return _result(run_id, status, gates, summary, reason)
        stop = _apply_batch(connection, run_id, eligible, config)
        status = "STOPPED" if stop else "COMPLETED"
        _finish(connection, run_id, status, gates, summary, stop)
        return _result(run_id, status, gates, summary, stop)
    finally:
        connection.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", (WORKER_LOCK,))


def _apply_batch(
    connection: Connection[Any], run_id: UUID, eligible: list[Classification], config: WorkerConfig
) -> str | None:
    size = _batch_size(connection)
    for index, item in enumerate(eligible):
        if index >= size:
            _record_outcome(connection, run_id, item, "DEFERRED", reasons=["BATCH_LIMIT"])
            continue
        backup = backup_gate(connection, config.release_agent_state)
        if index == 0 and not backup.passed:
            for rest in eligible:
                _record_outcome(connection, run_id, rest, "DEFERRED", reasons=["VERIFIED_BACKUP"])
            return "verified backup gate failed before the batch"
        stop = _apply_one(connection, run_id, item)
        if stop:
            for rest in eligible[index + 1 :]:
                _record_outcome(connection, run_id, rest, "DEFERRED", reasons=["WORKER_STOPPED"])
            return stop
    return None


def _result(
    run_id: UUID, status: str, gates: Sequence[Gate], summary: dict[str, Any], reason: str | None
) -> dict[str, Any]:
    return {
        "run_id": str(run_id),
        "policy_version": POLICY_VERSION,
        "status": status,
        "stop_reason": reason,
        "gates": [gate.record() for gate in gates],
        "summary": summary,
    }


def activate(
    connection: Connection[Any],
    config: WorkerConfig,
    approval_reference: str,
    *,
    confirm: bool,
    active: bool = True,
    classify_fn: Callable[
        [Connection[Any]], tuple[dict[str, Any], list[Classification]]
    ] = classify,
) -> dict[str, Any]:
    """Record the owner switch. Activation refuses unless every other gate passes."""
    if not approval_reference.strip():
        raise ValueError("an approval reference is required")
    if active and config.sync_prevention_deployed_at is None:
        raise ValueError("activation records when sync prevention was deployed")
    gates: list[Gate] = []
    if active:
        _, classifications = classify_fn(connection)
        gates = activation_gates(connection, config, classifications, include_activation=False)
        failed = [gate.name for gate in gates if not gate.passed]
        if failed:
            return {
                "status": "REFUSED",
                "failed_gates": failed,
                "gates": [g.record() for g in gates],
            }
    if not confirm:
        return {"status": "PLANNED", "active": active, "gates": [g.record() for g in gates]}
    connection.execute(
        """INSERT INTO football.product_team_reconciliation_activations (policy_version,active,
               approval_reference,sync_prevention_deployed_at,gates)
           VALUES (%s,%s,%s,%s,%s)""",
        (
            POLICY_VERSION,
            active,
            approval_reference,
            config.sync_prevention_deployed_at,
            Jsonb([g.record() for g in gates]),
        ),
    )
    return {
        "status": "ACTIVATED" if active else "DEACTIVATED",
        "gates": [g.record() for g in gates],
    }


# --- CLI ------------------------------------------------------------------------


def _timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("timestamp requires a timezone")
    return parsed.astimezone(UTC)


def _default_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "docs/project-status.json").exists():
            return parent
    return Path.cwd()


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repository-root", type=Path, default=None)
    parser.add_argument(
        "--release-agent-state",
        type=Path,
        default=None,
        help="release-agent state.json holding the latest verified backup",
    )
    parser.add_argument(
        "--sync-prevention-deployed-at",
        type=_timestamp,
        help="when provider-sync duplicate prevention (#356) was deployed",
    )
    parser.add_argument("--output", type=Path, help="write the full result JSON here")


def add_worker_arguments(parser: argparse.ArgumentParser) -> None:
    _add_common(parser)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="merge eligible pairs when every activation gate passes; default is a dry run",
    )


def add_activation_arguments(parser: argparse.ArgumentParser) -> None:
    _add_common(parser)
    parser.add_argument("--approval-reference", required=True)
    parser.add_argument("--deactivate", action="store_true")
    parser.add_argument("--confirm", action="store_true")


def _config(args: argparse.Namespace) -> WorkerConfig:
    root = args.repository_root or _default_root()
    state = args.release_agent_state or (
        Path(os.environ["MATCHFORGE_RELEASE_AGENT_STATE"])
        if os.environ.get("MATCHFORGE_RELEASE_AGENT_STATE")
        else root / ".local/release-agent/state.json"
    )
    return WorkerConfig(root, state, args.sync_prevention_deployed_at)


def _emit(args: argparse.Namespace, result: dict[str, Any]) -> None:
    if args.output:
        args.output.write_text(json.dumps(result, indent=1, default=str) + "\n")
    print(json.dumps(result, indent=1, default=str))


def run_worker(args: argparse.Namespace) -> int:
    with psycopg.connect(args.database_url, autocommit=True) as connection:
        result = run(connection, _config(args), apply=args.apply)
    _emit(args, result)
    return 0 if result["status"] == "COMPLETED" else 3


def run_activation(args: argparse.Namespace) -> int:
    with psycopg.connect(args.database_url, autocommit=True) as connection:
        result = activate(
            connection,
            _config(args),
            args.approval_reference,
            confirm=args.confirm,
            active=not args.deactivate,
        )
    _emit(args, result)
    return 0 if result["status"] in {"ACTIVATED", "DEACTIVATED", "PLANNED"} else 3
