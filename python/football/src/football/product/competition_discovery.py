"""Competition-first discovery of FotMob and PitchAPI identities (ProviderMappingEvidenceV2).

``identity_evidence`` (V1) admits a provider ID only through opponents that are already
trusted, so a competition whose teams are all new can never start. V2 adds one evidence
class for that case. Inside one provider competition scope (native ID plus normalized
competition name), each retained observation is compared with the VERIFIED fixtures at its
exact kickoff. It lands on a fixture only when both team names agree under the external
matcher's name rules (women's, youth and reserve markers must agree, the competition's own
markers included), in the same orientation, and exactly one fixture qualifies. A score that
both sides finished must agree.

A scope is recommended for admission only when its landings repeat (``MIN_SUPPORT`` matches,
``MIN_OPPONENTS`` team pairs), all land in one canonical competition, none is ambiguous and
no score disagrees. Name similarity alone never admits: the competition name key only lists
candidates for review. A native ID whose scopes land in different competitions is admitted
per scope; one whose scopes land in one competition stays a single unscoped mapping.

``discover`` only reads. ``apply_plan`` writes the recommended mappings and their
``CROSSWALK`` admissions, and is run only on an owner decision.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg import Connection

from football.product.competition_identity import (
    CompetitionNameKey,
    competition_markers,
    competition_name_key,
    competition_scope,
)
from football.product.competition_structure import split_season_stage
from football.product.domain import sha256_json
from football.product.external_match_context import NameForm, match_name, name_form
from football.product.identity_admission import (
    RetainedIdentityVerifier,
    verify_source_identifier,
)
from football.product.identity_evidence import MIN_OPPONENTS, MIN_SUPPORT, load_verified_fixtures
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks

POLICY_VERSION = "ProviderMappingEvidenceV2"


@dataclass(frozen=True, slots=True)
class Observation:
    provider_match_id: str
    competition: str
    competition_name: str
    home: str
    home_name: str
    away: str
    away_name: str
    kickoff_at: datetime
    status: str
    home_score: int | None
    away_score: int | None
    snapshot_id: UUID

    @property
    def scope(self) -> str:
        return competition_scope(self.competition_name)


@dataclass(frozen=True, slots=True)
class Fixture:
    fixture_id: UUID
    competition_id: UUID
    competition_name: str
    home: UUID
    home_name: str
    away: UUID
    away_name: str
    kickoff_at: datetime
    status: str | None
    home_score: int | None
    away_score: int | None


@dataclass(frozen=True, slots=True)
class Landing:
    observation: Observation
    fixture: Fixture
    score_agrees: bool | None


@dataclass(slots=True)
class ScopeEvidence:
    landings: list[Landing] = field(default_factory=list)
    ambiguous: int = 0
    observations: int = 0


@dataclass(frozen=True, slots=True)
class CurrentMapping:
    mapping_id: UUID
    canonical_id: UUID
    scope: str
    trusted: bool


def _with_markers(form: NameForm, markers: frozenset[str]) -> NameForm:
    return replace(form, markers=form.markers | markers) if markers else form


def names_agree(observation: Observation, fixture: Fixture) -> bool:
    """Both teams, same orientation; competition markers count for every team name."""
    source_markers = competition_markers(observation.competition_name)
    target_markers = competition_markers(fixture.competition_name)
    pairs = (
        (observation.home_name, fixture.home_name),
        (observation.away_name, fixture.away_name),
    )
    return all(
        match_name(
            _with_markers(name_form(source), source_markers),
            _with_markers(name_form(target), target_markers),
        )
        is not None
        for source, target in pairs
    )


def _score_agrees(observation: Observation, fixture: Fixture) -> bool | None:
    if observation.status != "FINISHED" or fixture.status != "FINISHED":
        return None
    if None in (observation.home_score, fixture.home_score):
        return None
    return (observation.home_score, observation.away_score) == (
        fixture.home_score,
        fixture.away_score,
    )


def collect(
    observations: Iterable[Observation], fixtures: Mapping[datetime, Sequence[Fixture]]
) -> dict[tuple[str, str], ScopeEvidence]:
    """Landings per (native competition ID, scope)."""
    evidence: dict[tuple[str, str], ScopeEvidence] = defaultdict(ScopeEvidence)
    for observation in observations:
        item = evidence[(observation.competition, observation.scope)]
        item.observations += 1
        matches = [
            fixture
            for fixture in fixtures.get(observation.kickoff_at, ())
            if names_agree(observation, fixture)
        ]
        if len(matches) > 1:
            item.ambiguous += 1
        elif matches:
            item.landings.append(
                Landing(observation, matches[0], _score_agrees(observation, matches[0]))
            )
    return evidence


def _scope_decision(item: ScopeEvidence) -> tuple[str, str, UUID | None, int]:
    targets = Counter(landing.fixture.competition_id for landing in item.landings)
    if not targets:
        return "REVIEW", "NO_LANDED_VERIFIED_FIXTURES", None, 0
    target, support = targets.most_common(1)[0]
    agreeing = [item for item in item.landings if item.fixture.competition_id == target]
    pairs = {(landing.observation.home, landing.observation.away) for landing in agreeing}
    if len(targets) > 1:
        return "REJECT", "LANDS_IN_DIFFERENT_COMPETITIONS", target, support
    if any(landing.score_agrees is False for landing in agreeing):
        return "REJECT", "SCORE_CONFLICT", target, support
    if item.ambiguous:
        return "REVIEW", "AMBIGUOUS_LANDINGS", target, support
    if support < MIN_SUPPORT or len(pairs) < MIN_OPPONENTS:
        return "REVIEW", "INSUFFICIENT_REPEATED_EVIDENCE", target, support
    return "ADMIT", "UNIQUE_COMPETITION_REPEATED_LANDINGS", target, support


def _competition_records(
    evidence: Mapping[tuple[str, str], ScopeEvidence],
    current: Mapping[tuple[str, str], CurrentMapping],
    keys: Mapping[UUID, Any],
) -> list[dict[str, Any]]:
    by_native: dict[str, list[tuple[str, ScopeEvidence]]] = defaultdict(list)
    for (native, scope), item in evidence.items():
        by_native[native].append((scope, item))
    records = []
    for native, scopes in sorted(by_native.items()):
        decided = {scope: _scope_decision(item) for scope, item in scopes}
        admitted = {d[2] for d in decided.values() if d[0] == "ADMIT"}
        scoped = len(admitted) > 1 or bool(
            current.keys() & {(native, scope) for scope, _ in scopes if scope}
        )
        for scope, item in sorted(scopes):
            decision, reason, target, support = decided[scope]
            write_scope = scope if scoped else ""
            existing = current.get((native, write_scope))
            if decision == "ADMIT" and _aggregate_into_split_stage(item, target):
                # The provider names no stage, so later rounds of the other split stage
                # would land in this one. Needs a governed stage-scoped binding.
                decision, reason = "REVIEW", "AGGREGATE_INTO_SPLIT_STAGE"
            if decision == "ADMIT" and existing is not None and existing.trusted:
                decision, reason = (
                    ("CONFIRMED", "TRUSTED_MAPPING_AGREES")
                    if existing.canonical_id == target
                    else ("REJECT", "CONTRADICTS_TRUSTED_MAPPING")
                )
            # Stages of one competition: every scope must agree before one mapping covers all.
            if (
                decision == "ADMIT"
                and not scoped
                and len(scopes) > 1
                and any(d[0] != "ADMIT" for d in decided.values())
            ):
                decision, reason = "REVIEW", "OTHER_SCOPES_UNDECIDED"
            records.append(
                _record(native, scope, write_scope, decision, reason, target, support, item)
                | {
                    "name_key_matches_target": bool(
                        target is not None and keys.get(target) == competition_name_key(_name(item))
                    ),
                    "current_canonical_id": str(existing.canonical_id) if existing else None,
                }
            )
    return records


def _aggregate_into_split_stage(item: ScopeEvidence, target: UUID | None) -> bool:
    """A provider competition without a split stage landing in one that has one."""
    names = {
        landing.fixture.competition_name
        for landing in item.landings
        if landing.fixture.competition_id == target
    }
    stages = {split_season_stage(name) for name in names}
    return bool(stages - {None}) and not stages & {split_season_stage(_name(item))} - {None}


def _deduplicate_unscoped(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """An unscoped admission is one mapping however many scopes supported it."""
    seen: set[str] = set()
    result = []
    for record in records:
        if record["decision"] == "ADMIT" and record["write_scope"] == "":
            if record["provider_competition_id"] in seen:
                continue
            seen.add(record["provider_competition_id"])
        result.append(record)
    return result


def _name(item: ScopeEvidence) -> str:
    landing = item.landings[0] if item.landings else None
    return landing.observation.competition_name if landing else ""


def _record(
    native: str,
    scope: str,
    write_scope: str,
    decision: str,
    reason: str,
    target: UUID | None,
    support: int,
    item: ScopeEvidence,
) -> dict[str, Any]:
    agreeing = [landing for landing in item.landings if landing.fixture.competition_id == target]
    return {
        "entity": "competition",
        "policy_version": POLICY_VERSION,
        "provider_competition_id": native,
        "scope": scope,
        "write_scope": write_scope,
        "provider_competition_name": _name(item),
        "decision": decision,
        "reason": reason,
        "target_canonical_id": str(target) if target else None,
        "supporting_matches": support,
        "distinct_team_pairs": len(
            {(landing.observation.home, landing.observation.away) for landing in agreeing}
        ),
        "observations": item.observations,
        "ambiguous": item.ambiguous,
        "landings": [
            {
                "provider_match_id": landing.observation.provider_match_id,
                "fixture_id": str(landing.fixture.fixture_id),
                "source_snapshot_id": str(landing.observation.snapshot_id),
                "score_agrees": landing.score_agrees,
            }
            for landing in agreeing
        ],
    }


def _team_records(
    evidence: Mapping[tuple[str, str], ScopeEvidence],
    admitted: set[tuple[str, str]],
    current: Mapping[str, CurrentMapping],
) -> list[dict[str, Any]]:
    """Teams seen only through admitted scopes, each always landing on one canonical team."""
    sides: dict[str, list[tuple[UUID, str, Landing]]] = defaultdict(list)
    for key in admitted:
        for landing in evidence[key].landings:
            sides[landing.observation.home].append(
                (landing.fixture.home, landing.observation.away, landing)
            )
            sides[landing.observation.away].append(
                (landing.fixture.away, landing.observation.home, landing)
            )
    records = []
    for native, seen in sorted(sides.items()):
        targets = Counter(item[0] for item in seen)
        target, support = targets.most_common(1)[0]
        opponents = {item[1] for item in seen if item[0] == target}
        existing = current.get(native)
        if existing is not None and existing.trusted:
            # Other targets are duplicate canonical copies of a club; reported, not acted on.
            decision, reason = (
                ("CONFIRMED", "TRUSTED_MAPPING_AGREES")
                if existing.canonical_id == target
                else ("REJECT", "CONTRADICTS_TRUSTED_MAPPING")
            )
        elif len(targets) > 1:
            decision, reason = "REJECT", "LANDS_ON_DIFFERENT_TEAMS"
        elif support < MIN_SUPPORT or len(opponents) < MIN_OPPONENTS:
            decision, reason = "REVIEW", "INSUFFICIENT_REPEATED_EVIDENCE"
        else:
            decision, reason = "ADMIT", "ONE_TEAM_IN_ADMITTED_COMPETITIONS"
        records.append(
            {
                "entity": "team",
                "policy_version": POLICY_VERSION,
                "provider_team_id": native,
                "decision": decision,
                "reason": reason,
                "target_canonical_id": str(target),
                "supporting_matches": support,
                "distinct_opponents": len(opponents),
                "other_canonical_targets": sorted(str(item) for item in targets if item != target),
                "source_snapshot_id": str(seen[0][2].observation.snapshot_id),
                "current_canonical_id": str(existing.canonical_id) if existing else None,
            }
        )
    return records


# -- Database reading ---------------------------------------------------------------------

_OBSERVATIONS = """
SELECT DISTINCT ON (o.provider_match_id) o.provider_match_id, o.provider_competition_id,
       o.provider_competition_name, o.provider_home_team_id, o.provider_home_team_name,
       o.provider_away_team_id, o.provider_away_team_name, o.kickoff_at, o.canonical_status,
       o.home_score, o.away_score, o.source_snapshot_id
FROM football.product_provider_fixture_observations o
JOIN football.source_snapshots s ON s.id = o.source_snapshot_id AND s.status = 'validated'
WHERE o.provider_code = %s AND o.provider_competition_name IS NOT NULL
  AND o.provider_home_team_id IS NOT NULL AND o.provider_away_team_id IS NOT NULL
  AND o.provider_home_team_name IS NOT NULL AND o.provider_away_team_name IS NOT NULL
  AND o.canonical_status NOT IN ('POSTPONED','CANCELLED','ABANDONED')
ORDER BY o.provider_match_id, o.observed_at DESC, o.observation_id DESC
"""

_COMPETITION_MAPPINGS = """
SELECT m.provider_competition_id, m.provider_competition_scope, m.id, m.competition_id,
       football.product_mapping_trusted('competition', m.id, m.competition_id)
FROM football.competition_provider_mappings m
JOIN football.providers p ON p.id = m.provider_id
WHERE p.code = %s AND m.valid_to IS NULL
"""

_TEAM_MAPPINGS = """
SELECT m.provider_team_id, m.id, m.effective_team_id,
       football.product_mapping_trusted('team', m.id, m.effective_team_id)
FROM football.product_effective_team_mappings m
JOIN football.providers p ON p.id = m.provider_id
WHERE p.code = %s AND m.valid_to IS NULL
"""


def discover(connection: Connection[Any], provider: str) -> dict[str, Any]:
    """Read-only V2 plan for one provider; run in one REPEATABLE READ snapshot."""
    competitions = {
        (row[0], row[1]): CurrentMapping(row[2], row[3], row[1], row[4])
        for row in connection.execute(_COMPETITION_MAPPINGS, (provider,))
    }
    teams = {
        row[0]: CurrentMapping(row[1], row[2], "", row[3])
        for row in connection.execute(_TEAM_MAPPINGS, (provider,))
    }
    trusted = {key for key, mapping in competitions.items() if mapping.trusted}
    observations = [Observation(*row) for row in connection.execute(_OBSERVATIONS, (provider,))]
    fixtures, keys = _discovery_fixtures(connection, observations)
    evidence = collect(observations, fixtures)

    def already_trusted(key: tuple[str, str]) -> bool:
        return (key[0], "") in trusted or key in trusted

    # Competitions already trusted are not re-scored, but their landings still count
    # as team evidence, so teams keep accruing support as matches are played.
    records = _competition_records(
        {key: item for key, item in evidence.items() if not already_trusted(key)},
        competitions,
        keys,
    )
    admitted = {
        (record["provider_competition_id"], record["scope"])
        for record in records
        if record["decision"] in {"ADMIT", "CONFIRMED"}
    } | {key for key in evidence if already_trusted(key)}
    team_records = _team_records(evidence, admitted, teams)
    competition_records = _deduplicate_unscoped(records)
    return {
        "policy_version": POLICY_VERSION,
        "provider": provider,
        "competitions": competition_records,
        "teams": team_records,
        "summary": {
            "competitions": dict(Counter(r["decision"] for r in competition_records)),
            "teams": dict(Counter(r["decision"] for r in team_records)),
            "observations_considered": len(observations),
            "trusted_scopes_reused": sum(1 for key in evidence if already_trusted(key)),
        },
    }


def _discovery_fixtures(
    connection: Connection[Any], observations: Sequence[Observation]
) -> tuple[dict[datetime, list[Fixture]], dict[UUID, CompetitionNameKey]]:
    competitions = connection.execute(
        "SELECT competition_id, name, metadata_status FROM football.product_competitions"
    ).fetchall()
    competition_names = {identifier: name for identifier, name, _ in competitions}
    keys = {
        identifier: competition_name_key(name)
        for identifier, name, status in competitions
        if status == "VERIFIED"
    }
    team_names = dict(connection.execute("SELECT team_id, name FROM football.product_teams"))
    fixtures: dict[datetime, list[Fixture]] = defaultdict(list)
    for row in load_verified_fixtures(connection, (item.kickoff_at for item in observations)):
        competition_name = competition_names.get(row.competition_id)
        home_name = team_names.get(row.home)
        away_name = team_names.get(row.away)
        # Match the former inner joins: a missing effective team is not evidence.
        if competition_name is None or home_name is None or away_name is None:
            continue
        fixtures[row.kickoff_at].append(
            Fixture(
                row.fixture_id,
                row.competition_id,
                competition_name,
                row.home,
                home_name,
                row.away,
                away_name,
                row.kickoff_at,
                row.status,
                row.home_score,
                row.away_score,
            )
        )
    return fixtures, keys


# -- Applying an owner-approved plan ------------------------------------------------------


def apply_plan(
    connection: Connection[Any],
    data_root: Path,
    plan: Mapping[str, Any],
    owner_decision: str,
) -> dict[str, int]:
    """Write ADMIT recommendations as explicit crosswalk mappings with CROSSWALK admissions.

    Every write is checked against retained source bytes again, inside the identity
    admission lock, so a plan built from an older snapshot cannot admit stale evidence.
    Re-running a plan is a no-op for mappings that are already trusted.
    """
    if not owner_decision:
        raise ValueError("applying discovered identities requires an owner decision")
    provider = plan["provider"]
    verifier = RetainedIdentityVerifier(data_root)
    counts: Counter[str] = Counter()
    with connection.transaction():
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
        registered = connection.execute(
            "SELECT id FROM football.providers WHERE code=%s", (provider,)
        ).fetchone()
        if registered is None:
            raise ValueError("provider registration missing")
        provider_id = cast(UUID, registered[0])
        for record in plan["competitions"]:
            if record["decision"] == "ADMIT":
                counts.update(
                    _admit(connection, verifier, provider, provider_id, record, owner_decision)
                )
        for record in plan["teams"]:
            if record["decision"] == "ADMIT":
                counts.update(
                    _admit(connection, verifier, provider, provider_id, record, owner_decision)
                )
    return dict(counts)


_AFFECTED = """
SELECT * FROM (
    SELECT DISTINCT ON (o.provider_match_id)
           o.provider_match_id,o.provider_competition_id,o.provider_home_team_id,
           o.provider_away_team_id,o.provider_home_team_name,o.provider_away_team_name,
           o.kickoff_at,o.canonical_status,o.provider_status,o.home_score,o.away_score,
           o.match_minute,o.added_time,o.period,o.source_updated_at,o.observed_at,
           o.provider_competition_name,o.source_snapshot_id,o.result_score_basis,
           o.canonical_fixture_id
    FROM football.product_provider_fixture_observations o
    JOIN football.source_snapshots s ON s.id=o.source_snapshot_id AND s.status='validated'
    WHERE o.provider_code=%(provider)s
      AND (o.provider_competition_id=ANY(%(competitions)s)
           OR o.provider_home_team_id=ANY(%(teams)s) OR o.provider_away_team_id=ANY(%(teams)s))
      AND o.provider_home_team_name IS NOT NULL AND o.provider_away_team_name IS NOT NULL
    ORDER BY o.provider_match_id,o.observed_at DESC,o.observation_id DESC
) latest
WHERE NOT EXISTS (SELECT 1 FROM football.product_fixtures f
                  WHERE f.fixture_id=latest.canonical_fixture_id AND f.identity_status='VERIFIED')
"""


def reevaluate_affected(
    connection: Connection[Any], data_root: Path, plan: Mapping[str, Any]
) -> dict[str, int]:
    """Replay the latest retained observation of every native an applied plan can affect.

    Only natives in admitted competitions or involving admitted teams, and only those
    not already linked to a VERIFIED fixture, are offered to the unchanged resolver. No
    provider is called. Each native runs in its own transaction (a savepoint when the caller
    holds one), so identity locks are never held across natives.
    """
    from football.product.operational_provider_sync import OperationalProviderSync

    competitions = sorted(
        {r["provider_competition_id"] for r in plan["competitions"] if r["decision"] == "ADMIT"}
    )
    teams = sorted({r["provider_team_id"] for r in plan["teams"] if r["decision"] == "ADMIT"})
    if not competitions and not teams:
        return {}
    with connection.transaction():
        sources = connection.execute(
            _AFFECTED,
            {"provider": plan["provider"], "competitions": competitions, "teams": teams},
        ).fetchall()
    sync = OperationalProviderSync(connection, data_root, provider_code=plan["provider"])
    counts: Counter[str] = Counter()
    for source in sources:
        try:
            with connection.transaction():
                linked = sync.reconcile_retained_observation(source[:19])
            counts["linked" if linked else "unresolved"] += 1
        except (psycopg.Error, ValueError) as error:
            counts["refused: " + (str(error).splitlines() or [""])[0][:80]] += 1
    return dict(counts)


def _admit(
    connection: Connection[Any],
    verifier: RetainedIdentityVerifier,
    provider: str,
    provider_id: UUID,
    record: Mapping[str, Any],
    owner_decision: str,
) -> Counter[str]:
    competition = record["entity"] == "competition"
    native = record["provider_competition_id"] if competition else record["provider_team_id"]
    target = UUID(record["target_canonical_id"])
    snapshot = UUID(
        record["landings"][0]["source_snapshot_id"] if competition else record["source_snapshot_id"]
    )
    proof = verify_source_identifier(
        connection, verifier.root, snapshot, provider, record["entity"], native, None, verifier
    )
    if proof is None:
        raise ValueError(f"{record['entity']} {native} is not in its retained source evidence")
    counts: Counter[str] = Counter()
    mapping = _current_or_new_mapping(
        connection, provider_id, record, native, target, snapshot, counts
    )
    evidence = {
        **proof,
        "policy_version": POLICY_VERSION,
        "owner_decision": owner_decision,
        "scope": record.get("write_scope", ""),
        "supporting_matches": record["supporting_matches"],
        "landings": record.get("landings", []),
    }
    connection.execute(
        """INSERT INTO football.product_identity_admissions
             (entity_type,mapping_id,canonical_id,provider_code,provider_entity_id,
              disposition,reason,source_snapshot_id,source_observed_at,evidence,evidence_sha256)
           SELECT %s,%s,%s,%s,%s,'CROSSWALK',%s,%s,s.acquired_at,%s::jsonb,%s
           FROM football.source_snapshots s WHERE s.id=%s""",
        (
            record["entity"],
            mapping,
            target,
            provider,
            native,
            f"{POLICY_VERSION}: {record['reason']}",
            snapshot,
            json.dumps(evidence, sort_keys=True, default=str),
            sha256_json(evidence),
            snapshot,
        ),
    )
    counts["competitions" if competition else "teams"] += 1
    return counts


def _current_or_new_mapping(
    connection: Connection[Any],
    provider_id: UUID,
    record: Mapping[str, Any],
    native: str,
    target: UUID,
    snapshot: UUID,
    counts: Counter[str],
) -> UUID:
    """Keep a current mapping that already names the target; otherwise close and replace it.

    Only untrusted mappings are replaced; a trusted one that disagrees was rejected
    when the plan was built and is checked again here.
    """
    competition = record["entity"] == "competition"
    table, column, canonical = (
        ("competition_provider_mappings", "provider_competition_id", "competition_id")
        if competition
        else ("team_provider_mappings", "provider_team_id", "team_id")
    )
    scope = record.get("write_scope", "")
    rows = connection.execute(
        f"""SELECT id,{canonical},football.product_mapping_trusted(%s,id,{canonical}),
                   {"provider_competition_scope" if competition else "''"}
            FROM football.{table}
            WHERE provider_id=%s AND {column}=%s AND valid_to IS NULL""",
        (record["entity"], provider_id, native),
    ).fetchall()
    for mapping_id, current, trusted, current_scope in rows:
        if current_scope not in {"", scope} and scope != "":
            continue
        if current == target and current_scope == scope:
            return cast(UUID, mapping_id)
        if trusted:
            raise ValueError(f"{record['entity']} {native} has a different trusted mapping")
    switch = datetime.now(UTC)
    for mapping_id, _, _, current_scope in rows:
        if current_scope in {"", scope}:
            connection.execute(
                f"UPDATE football.{table} SET valid_to=%s WHERE id=%s", (switch, mapping_id)
            )
            counts["closed"] += 1
    inserted = connection.execute(
        f"""INSERT INTO football.{table}
              ({canonical},provider_id,{column},valid_from,first_seen_at,last_seen_at,
               mapping_method,mapping_confidence,source_snapshot_id
               {",provider_competition_scope" if competition else ""})
            VALUES (%s,%s,%s,%s,%s,%s,'explicit_crosswalk',1,%s{",%s" if competition else ""})
            RETURNING id""",
        (target, provider_id, native, switch, switch, switch, snapshot)
        + ((scope,) if competition else ()),
    ).fetchone()
    assert inserted is not None
    return cast(UUID, inserted[0])


# -- Command line ------------------------------------------------------------------------


def add_discovery_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--provider", choices=("fotmob", "pitchapi"), required=True)
    parser.add_argument("--output", type=Path, required=True, help="plan JSON to write or read")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="apply the ADMIT records of an existing plan (owner decision required)",
    )
    parser.add_argument("--owner-decision", default="")
    parser.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )


def run_discovery(args: argparse.Namespace) -> int:
    with psycopg.connect(args.database_url) as connection:
        if args.apply:
            plan = json.loads(args.output.read_text(encoding="utf-8"))
            if plan.get("provider") != args.provider:
                raise ValueError("plan provider does not match --provider")
            applied = apply_plan(connection, args.data_root, plan, args.owner_decision)
            replayed = reevaluate_affected(connection, args.data_root, plan)
            print(json.dumps({"applied": applied, "reevaluated": replayed}, sort_keys=True))
            return 0
        connection.read_only = True
        connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        with connection.transaction():
            plan = discover(connection, args.provider)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(plan["summary"], sort_keys=True))
    return 0
