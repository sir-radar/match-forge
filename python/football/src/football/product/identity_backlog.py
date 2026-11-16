"""Evidence-scored worklists for the fixture-identity backlog (read-only).

``python -m football.product.cli identity-backlog --output-dir DIR`` writes:

* ``team-evidence.json``: one ADMIT/REVIEW/REJECT record per scored provider team mapping;
* ``competition-evidence.json``: the same for provider competitions behind tier-2 cases;
* ``duplicate-worklist.json``: tier 1/2/3 duplicate cases for verified recovery candidates;
* ``plan.json``: Resolution Center ``RESOLVE_DUPLICATE`` requests, in apply order, that an
  owner may preview and apply. Admission requests bind one anchor verified fixture per
  recommended mapping, which is how the existing reviewed path admits a provider ID.

Nothing is applied here. Each request must be previewed again before apply so the
decision binds the live evidence version.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Container, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.pq import TransactionStatus

from football.product import identity_evidence as evidence
from football.product.competition_identity import competition_scope
from football.product.identity_worklist import duplicate_worklist, summarize

PLAN_POLICY = evidence.POLICY_VERSION


def untrusted_scope(mappings: Mapping[str, list[evidence.ProviderMapping]]) -> list[UUID]:
    return [
        item.mapping_id
        for rows in mappings.values()
        for item in rows
        if item.current and not item.trusted
    ]


def anchor_for(
    record: Mapping[str, Any], held: Container[str] = frozenset()
) -> dict[str, Any] | None:
    """The strongest single supporting match: anchored, same competition, score confirmed."""
    choices = [
        item
        for item in record["evidence"]
        if item["anchored"]
        and item["fixture_id"] not in held
        and item["competition_consistent"]
        and item["target"] == record["target_canonical_id"]
        and item["score_agrees"] is not False
    ]
    choices.sort(key=lambda item: (item["score_agrees"] is not True, item["provider_match_id"]))
    return choices[0] if choices else None


def admission_requests(
    provider: str,
    records: Iterable[Mapping[str, Any]],
    snapshots: Mapping[str, UUID],
    held: Container[str] = frozenset(),
) -> list[dict[str, Any]]:
    """One RESOLVE_DUPLICATE per ADMIT team mapping, ordered by scoring round."""
    requests: dict[str, dict[str, Any]] = {}
    admitted = sorted(
        (item for item in records if item["decision"] == "ADMIT"),
        key=lambda item: (item["round"] or 0, item["provider_entity_id"]),
    )
    for record in admitted:
        anchor = anchor_for(record, held)
        if anchor is None or anchor["provider_match_id"] not in snapshots:
            continue
        key = f"fixture:{provider}:{anchor['provider_match_id']}"
        request = requests.setdefault(
            key,
            {
                "case_key": key,
                "action": "RESOLVE_DUPLICATE",
                "purpose": "TEAM_ADMISSION",
                "round": record["round"],
                "candidate": {
                    "fixture_id": anchor["fixture_id"],
                    "source_snapshot_id": str(snapshots[anchor["provider_match_id"]]),
                },
                "admits": [],
            },
        )
        request["admits"].append(record["case_key"])
        request["reason"] = admission_reason(provider, request, records)
    return list(requests.values())


def admission_reason(
    provider: str, request: Mapping[str, Any], records: Iterable[Mapping[str, Any]]
) -> str:
    by_key = {item["case_key"]: item for item in records}
    parts = [
        f"{provider} team {by_key[key]['provider_entity_id']} -> "
        f"{by_key[key]['target_canonical_id']} on {by_key[key]['supporting_matches']} "
        f"exact-kickoff verified fixtures ({by_key[key]['anchored_matches']} against "
        f"trusted opponents, {by_key[key]['distinct_opponents']} opponents, no conflicts)"
        for key in request["admits"]
    ]
    return (
        f"{PLAN_POLICY} team admission: "
        + "; ".join(parts)
        + f"; anchor verified fixture {request['candidate']['fixture_id']}"
    )


def tier1_requests(cases: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Tier-1 duplicates whose provider case exists and whose scores do not contradict."""
    requests: dict[str, dict[str, Any]] = {}
    for case in cases:
        provider = case["provider_case"]
        if case["tier"] != 1 or provider is None or case["score_agrees"] is False:
            continue
        basis = "canonical fixture rows" if case["tier_fixture_rows"] == 1 else "trusted mappings"
        requests.setdefault(
            provider["case_key"],
            {
                "case_key": provider["case_key"],
                "action": "RESOLVE_DUPLICATE",
                "purpose": "TIER1_DUPLICATE",
                "candidate": {
                    "fixture_id": case["candidate"],
                    "source_snapshot_id": provider["source_snapshot_id"],
                },
                "reason": (
                    f"{PLAN_POLICY} tier 1: same canonical teams, competition and exact kickoff "
                    f"({basis}) as verified fixture {case['candidate']}; "
                    f"scores {case['score']} / {case['twin_score']}"
                ),
            },
        )
    return list(requests.values())


def tier2_competitions(cases: Iterable[Mapping[str, Any]]) -> Counter[str]:
    return Counter(
        case["provider_case"]["provider_competition_id"]
        for case in cases
        if case["tier"] == 2 and case["provider_case"]
    )


def competition_requests(
    records: Iterable[Mapping[str, Any]],
    cases: Iterable[Mapping[str, Any]],
    held: Container[str] = frozenset(),
) -> list[dict[str, Any]]:
    """One tier-2 duplicate per ADMIT competition; binding it repoints the competition."""
    admitted = {item["provider_entity_id"]: item for item in records if item["decision"] == "ADMIT"}
    chosen: dict[str, Mapping[str, Any]] = {}
    for case in sorted(cases, key=lambda item: (item["score_agrees"] is not True, item["twin"])):
        provider = case["provider_case"]
        if (
            case["tier"] != 2
            or provider is None
            or case["score_agrees"] is False
            or case["candidate"] in held
        ):
            continue
        chosen.setdefault(provider["provider_competition_id"], case)
    requests = []
    for key, record in sorted(admitted.items()):
        anchor = chosen.get(key)
        if anchor is None:
            continue
        provider = anchor["provider_case"]
        requests.append(
            {
                "case_key": provider["case_key"],
                "action": "RESOLVE_DUPLICATE",
                "purpose": "COMPETITION_ADMISSION",
                "candidate": {
                    "fixture_id": anchor["candidate"],
                    "source_snapshot_id": provider["source_snapshot_id"],
                },
                "admits": [record["case_key"]],
                "reason": (
                    f"{PLAN_POLICY} competition admission: {provider['provider_code']} "
                    f"competition {key} -> {record['target_canonical_id']} on "
                    f"{record['supporting_matches']} exact-kickoff verified fixtures of "
                    f"{record['distinct_team_pairs']} trusted team pairs, no conflicts; "
                    f"anchor tier-2 duplicate of verified fixture {anchor['candidate']}"
                ),
            }
        )
    return requests


@dataclass(frozen=True, slots=True)
class BindingContext:
    """Current provider mappings and the evidence-backed targets that may replace them."""

    teams: Mapping[str, evidence.ProviderMapping]
    competitions: Mapping[str, evidence.ProviderMapping]
    admitted_teams: Mapping[str, str]
    admitted_competitions: Mapping[str, str]


def check_bindings(
    request: dict[str, Any],
    binds: Sequence[tuple[str, str, str]],
    context: BindingContext,
    *,
    scoped: tuple[str | None, Mapping[str, str | None]] | None = None,
) -> list[str]:
    """Problems with the mappings a RESOLVE_DUPLICATE would (re)bind; empty when safe.

    ``binds`` holds (entity, provider ID, canonical target). An unchanged target is safe.
    A changed target must have an ADMIT record naming exactly that target.
    """
    problems = []
    request["binds"] = []
    for entity, provider_id, target in binds:
        if entity == "competition" and scoped is not None:
            blocker = _check_scoped_binding(request, provider_id, target, *scoped)
            if blocker is not None:
                problems.append(blocker)
            continue
        current = (context.teams if entity == "team" else context.competitions).get(provider_id)
        admitted = (
            context.admitted_teams if entity == "team" else context.admitted_competitions
        ).get(provider_id)
        unchanged = current is not None and str(current.canonical_id) == target
        request["binds"].append(
            {
                "entity": entity,
                "provider_entity_id": provider_id,
                "current_canonical_id": str(current.canonical_id) if current else None,
                "current_trusted": bool(current and current.trusted),
                "target_canonical_id": target,
                "change": "UNCHANGED" if unchanged else "ADMITTED_REPOINT" if admitted else "NEW",
            }
        )
        if unchanged or admitted == target:
            continue
        problems.append(
            f"{entity} {provider_id} would move to {target} without an ADMIT record"
            if admitted is None
            else f"{entity} {provider_id} ADMIT target {admitted} differs from {target}"
        )
    return problems


def _check_scoped_binding(
    request: dict[str, Any],
    native: str,
    target: str,
    provider_name: str | None,
    scopes: Mapping[str, str | None],
) -> str | None:
    scope = competition_scope(provider_name)
    current = scopes.get(scope)
    request["binds"].append(
        {
            "entity": "competition",
            "provider_entity_id": native,
            "provider_competition_scope": scope,
            "current_canonical_id": current,
            "current_trusted": current is not None,
            "target_canonical_id": target,
            "change": "UNCHANGED" if current == target else "BLOCKED",
        }
    )
    if current is None:
        return "UNVERIFIED_COMPETITION_SCOPE"
    return None if current == target else "TRUSTED_COMPETITION_SCOPE_CONFLICT"


def multi_way_candidates(cases: Iterable[Mapping[str, Any]]) -> set[str]:
    """Verified fixtures claimed by two or more identity-equal (tier 1 or 2) twins."""
    claims = Counter(case["candidate"] for case in cases if case["tier"] <= 2)
    return {key for key, count in claims.items() if count > 1}


def hold_multi_way(
    requests: Iterable[dict[str, Any]], cases: Iterable[Mapping[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Multi-way duplicates need owner judgement; none of their requests is planned."""
    held_candidates = multi_way_candidates(cases)
    ready: list[dict[str, Any]] = []
    held: list[dict[str, Any]] = []
    for request in requests:
        if request["candidate"]["fixture_id"] in held_candidates:
            request["problems"] = ["MULTI_WAY_DUPLICATE_REQUIRES_OWNER_JUDGEMENT"]
            held.append(request)
        else:
            ready.append(request)
    return ready, held


def provider_context(connection: Connection[Any], provider: str) -> BindingContext:
    """Current mappings of a provider that was not scored: no repoint is evidence-backed."""
    teams = evidence.load_team_mappings(connection, provider)
    return BindingContext(
        {key: item for key, rows in teams.items() for item in rows if item.current},
        evidence.load_competition_mappings(connection, provider),
        {},
        {},
    )


_REQUEST_CONTEXT = """
SELECT DISTINCT ON (o.provider_match_id) o.provider_match_id, o.provider_competition_id,
       o.provider_home_team_id, o.provider_away_team_id, f.competition_id,
       football.product_fixture_team_at(f.fixture_id, f.home_team_id, statement_timestamp()),
       football.product_fixture_team_at(f.fixture_id, f.away_team_id, statement_timestamp()),
       o.provider_competition_name,
       (SELECT jsonb_object_agg(m.provider_competition_scope,
                    CASE WHEN football.product_mapping_trusted('competition',m.id,m.competition_id)
                         THEN m.competition_id::text END)
        FROM football.competition_provider_mappings m
        JOIN football.providers p ON p.id=m.provider_id AND p.code=o.provider_code
        WHERE m.provider_competition_id=o.provider_competition_id AND m.valid_to IS NULL
          AND m.provider_competition_scope<>'')
FROM football.product_provider_fixture_observations o
JOIN football.product_fixtures f ON f.fixture_id = %s
WHERE o.provider_code = %s AND o.provider_match_id = %s AND o.source_snapshot_id = %s
ORDER BY o.provider_match_id, o.observed_at DESC, o.observation_id DESC
"""


def screen_requests(
    connection: Connection[Any],
    requests: Iterable[dict[str, Any]],
    contexts: Mapping[str, BindingContext],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split requests into those whose every rebinding is evidence-backed and the rest."""
    ready: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    for request in requests:
        _, provider, native = request["case_key"].split(":", 2)
        context = contexts.get(provider) or provider_context(connection, provider)
        row = connection.execute(
            _REQUEST_CONTEXT,
            (
                request["candidate"]["fixture_id"],
                provider,
                native,
                request["candidate"]["source_snapshot_id"],
            ),
        ).fetchone()
        if row is None:
            request["problems"] = ["retained observation or candidate fixture is missing"]
            blocked.append(request)
            continue
        binds = (
            ("competition", row[1], str(row[4])),
            ("team", row[2], str(row[5])),
            ("team", row[3], str(row[6])),
        )
        problems = check_bindings(
            request, binds, context, scoped=(row[7], row[8]) if row[8] is not None else None
        )
        conflicts = connection.execute(
            _GUARD_CONFLICTS, (request["candidate"]["fixture_id"], provider, native)
        ).fetchall()
        if conflicts:
            problems.append(
                "HISTORY_IDENTITY_GUARD_CONFLICT with "
                + ",".join(sorted(str(item[0]) for item in conflicts))
            )
        if problems:
            request["problems"] = problems
        (blocked if problems else ready).append(request)
    return ready, blocked


# The history guard (guard_product_history_fixture_identity) would refuse the candidate's
# history row while another fixture at the same kickoff and team keeps unresolved history.
# Fixtures already bound to this provider match are resolved by the same apply.
_GUARD_CONFLICTS = """
SELECT DISTINCT e.fixture_id
FROM football.product_effective_fixtures f
JOIN football.product_team_match_history e
  ON e.fixture_id <> f.fixture_id AND e.kickoff_at = f.kickoff_at
 AND (e.home_team_id IN (f.home_team_id, f.away_team_id)
      OR e.away_team_id IN (f.home_team_id, f.away_team_id))
WHERE f.fixture_id = %s
  AND e.fixture_id NOT IN (
      SELECT o.canonical_fixture_id FROM football.product_provider_fixture_observations o
      WHERE o.provider_code = %s AND o.provider_match_id = %s
        AND o.canonical_fixture_id IS NOT NULL)
  AND NOT EXISTS (
      SELECT 1 FROM football.fixture_identity_resolutions r
      WHERE r.member_fixture_id = e.fixture_id AND r.active
        AND r.resolution_status = 'DUPLICATE_RESOLVED'
        AND r.representative_fixture_id = f.fixture_id)
"""


def _snapshots(
    connection: Connection[Any], provider: str, matches: Sequence[str]
) -> dict[str, UUID]:
    return {
        row[0]: row[1]
        for row in connection.execute(
            """SELECT DISTINCT ON (provider_match_id) provider_match_id, source_snapshot_id
               FROM football.product_provider_fixture_observations
               WHERE provider_code = %s AND provider_match_id = ANY(%s)
               ORDER BY provider_match_id, observed_at DESC, observation_id DESC""",
            (provider, list(matches)),
        )
    }


def _admitted(records: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    return {
        item["provider_entity_id"]: item["target_canonical_id"]
        for item in records
        if item["decision"] == "ADMIT"
    }


@dataclass(frozen=True, slots=True)
class ScoringInputs:
    observations: list[evidence.Observation]
    mappings: Mapping[str, list[evidence.ProviderMapping]]
    competitions: Mapping[str, evidence.ProviderMapping]
    index: evidence.FixtureIndex
    scope: list[UUID]


def score(
    inputs: ScoringInputs, tier2: Counter[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Teams, then competitions, then teams again with admitted competition targets."""
    by_team = evidence.by_team(inputs.observations)
    trusted = {
        key: item.canonical_id
        for key, rows in inputs.mappings.items()
        for item in rows
        if item.current and item.trusted
    }
    competition_targets = {key: value.canonical_id for key, value in inputs.competitions.items()}
    teams: list[dict[str, Any]] = []
    competitions: list[dict[str, Any]] = []
    for _ in range(2):
        teams = evidence.score_team_mappings(
            inputs.mappings, inputs.scope, by_team, inputs.index, competition_targets
        )
        anchors = {**trusted, **{k: UUID(v) for k, v in _admitted(teams).items()}}
        competitions = evidence.score_competition_mappings(
            tier2, inputs.competitions, inputs.observations, inputs.index, anchors
        )
        competition_targets.update({k: UUID(v) for k, v in _admitted(competitions).items()})
    for record in competitions:
        record["tier2_cases"] = tier2[record["provider_entity_id"]]
    return teams, competitions


def build(connection: Connection[Any], provider: str, include: Sequence[UUID]) -> dict[str, Any]:
    # One consistent read-only snapshot; inside a caller's transaction, use that instead.
    owned = connection.info.transaction_status == TransactionStatus.IDLE
    if owned:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    observations = evidence.load_observations(connection, provider)
    mappings = evidence.load_team_mappings(connection, provider, include)
    inputs = ScoringInputs(
        observations,
        mappings,
        evidence.load_competition_mappings(connection, provider),
        evidence.load_fixture_index(connection, observations),
        list(include) or untrusted_scope(mappings),
    )
    cases = duplicate_worklist(connection)
    teams, competition_records = score(inputs, tier2_competitions(cases))
    matches = [item["provider_match_id"] for record in teams for item in record["evidence"]]
    contexts = {
        provider: BindingContext(
            {key: item for key, rows in mappings.items() for item in rows if item.current},
            inputs.competitions,
            _admitted(teams),
            _admitted(competition_records),
        )
    }
    snapshots = _snapshots(connection, provider, matches)
    held = multi_way_candidates(cases)
    for _ in range(3):
        requests = competition_requests(competition_records, cases, held)
        requests += admission_requests(provider, teams, snapshots, held)
        requests += tier1_requests(cases)
        plan, blocked = screen_requests(connection, requests, contexts)
        guarded = {
            item["candidate"]["fixture_id"]
            for item in blocked
            if item["purpose"] != "TIER1_DUPLICATE"
            and any(problem.startswith("HISTORY_IDENTITY") for problem in item["problems"])
        }
        if guarded <= held:
            break
        held |= guarded  # choose another anchor for these mappings
    plan, multi_way = hold_multi_way(plan, cases)
    blocked += multi_way
    if owned:
        connection.rollback()
    return {
        "team_evidence": teams,
        "competition_evidence": competition_records,
        "duplicate_worklist": cases,
        "plan": plan,
        "blocked": blocked,
        "summary": {
            "provider": provider,
            "policy_version": PLAN_POLICY,
            "teams": dict(Counter(item["decision"] for item in teams)),
            "team_reasons": dict(Counter(item["reason"] for item in teams)),
            "competitions": dict(Counter(item["decision"] for item in competition_records)),
            "worklist": summarize(cases),
            "plan": dict(Counter(item["purpose"] for item in plan)),
            "blocked": dict(Counter(item["purpose"] for item in blocked)),
        },
    }


def write_outputs(result: Mapping[str, Any], directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    names = {
        "team_evidence": "team-evidence.json",
        "competition_evidence": "competition-evidence.json",
        "duplicate_worklist": "duplicate-worklist.json",
        "plan": "plan.json",
        "blocked": "blocked.json",
        "summary": "summary.json",
    }
    for key, name in names.items():
        (directory / name).write_text(json.dumps(result[key], indent=1, default=str) + "\n")


def add_backlog_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--provider", choices=("fotmob", "pitchapi"), default="fotmob")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument(
        "--mapping-ids",
        type=Path,
        help="file of team mapping UUIDs to score (default: every untrusted current mapping)",
    )


def run_backlog(args: argparse.Namespace) -> int:
    include = (
        [UUID(item) for item in args.mapping_ids.read_text().split()] if args.mapping_ids else []
    )
    with psycopg.connect(args.database_url) as connection:
        result = build(connection, args.provider, include)
    write_outputs(result, args.output_dir)
    print(json.dumps(result["summary"], indent=1))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", required=True)
    add_backlog_arguments(parser)
    return run_backlog(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
