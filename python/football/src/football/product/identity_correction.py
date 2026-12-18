"""Independent, evidence-backed team corrections in the R2 admission log."""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID

import psycopg
from jsonschema import ValidationError
from psycopg import Connection
from psycopg.types.json import Jsonb

from football.identity.names import normalize_team_name
from football.product.competition_geography import country_name
from football.product.domain import sha256_json
from football.product.identity_admission import (
    RetainedIdentityVerifier,
    _objects,
    classify_mapping,
    mapping_rows,
    origin_country,
    verify_source_identifier,
)
from football.product.identity_trust import (
    MappingEvidence,
    explicit_target,
    origin_id,
    qualify_mapping,
)
from football.product.provider_history_scopes import normalize_seasons
from football.storage.locks import IDENTITY_ADMISSION_LOCK, acquire_locks


@dataclass(frozen=True, slots=True)
class TeamIdentityCorrection:
    source_mapping_id: UUID
    target_mapping_id: UUID
    original_decision_id: UUID
    fixture_registration_id: UUID
    orientation: Literal["HOME", "AWAY"]


def _mapping(connection: Connection[Any], key: UUID) -> dict[str, Any]:
    row = connection.execute(
        """SELECT to_jsonb(m) || jsonb_build_object(
                  'provider',p.code,'country',t.country,'name',t.name)
           FROM football.team_provider_mappings m JOIN football.providers p ON p.id=m.provider_id
           JOIN football.product_teams t ON t.team_id=m.team_id WHERE m.id=%s""",
        (key,),
    ).fetchone()
    if row is None:
        raise ValueError("retained team mapping is missing")
    return cast(dict[str, Any], row[0])


def _target_not_revoked(connection: Connection[Any], key: UUID) -> bool:
    exists = connection.execute(
        "SELECT to_regclass('football.product_identity_admissions') IS NOT NULL"
    ).fetchone()
    if not exists or not exists[0]:
        return True  # Read-only qualification before deployment; no live admission is implied.
    row = connection.execute(
        """SELECT disposition FROM football.product_identity_admissions
           WHERE entity_type='team' AND mapping_id=%s
           ORDER BY decided_at DESC,decision_id DESC LIMIT 1""",
        (key,),
    ).fetchone()
    return row is None or row[0] in {"ORIGIN_ANCHOR", "CROSSWALK"}


def _registered_payloads(
    connection: Connection[Any],
    snapshot: str,
    provider: str,
    verifier: RetainedIdentityVerifier,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    rows = connection.execute(
        """SELECT s.manifest_path,s.manifest_sha256,s.source_identity,s.source_revision,s.git_sha,
                  r.id,r.provider_path,r.sha256,r.size_bytes,r.acquired_at
           FROM football.source_snapshots s JOIN football.providers p ON p.id=s.provider_id
           JOIN football.source_resources r ON r.source_snapshot_id=s.id
           WHERE s.id=%s AND p.code=%s AND s.status='validated' AND r.parse_status='parsed'
             AND r.validation_status IN ('valid','warnings') ORDER BY r.id""",
        (snapshot, provider),
    ).fetchall()
    results = []
    for row in rows:
        payload = verifier.payload(provider, row)
        if payload is None or row[9] > datetime.now(UTC):
            raise ValueError("retained context bytes or acquisition time are unverified")
        value = json.loads(payload)
        if not isinstance(value, dict):
            raise ValueError("retained context must be a provider object")
        results.append(
            (
                value,
                {
                    "source_resource_id": str(row[5]),
                    "sha256": row[7],
                    "source_snapshot_id": snapshot,
                    "provider": provider,
                    "acquired_at": row[9].isoformat(),
                },
            )
        )
    if not results:
        raise ValueError("retained context resources are missing")
    return results


def _fotmob_context(
    row: dict[str, Any], metadata: dict[str, Any], payload: dict[str, Any]
) -> dict[str, Any]:
    return {
        "home": str(row["home"]["id"]),
        "away": str(row["away"]["id"]),
        "kickoff": datetime.fromisoformat(row["status"]["utcTime"]),
        "country": metadata.get("country", metadata.get("ccode")),
        "league": str(metadata.get("id")),
        "season": metadata.get("selectedSeason", payload.get("selectedSeason")),
    }


def _fotmob_sections(
    payload: dict[str, Any],
) -> Iterator[tuple[dict[str, Any], Iterator[dict[str, Any]]]]:
    details = payload.get("details")
    if isinstance(details, dict):
        yield details, _records(payload)
        return
    leagues = payload.get("leagues", [])
    if not isinstance(leagues, list):
        raise ValueError("native daily league metadata is malformed")
    for league in leagues:
        if not isinstance(league, dict) or not isinstance(league.get("matches"), list):
            raise ValueError("native daily fixture metadata is malformed")
        yield {**league, "id": league.get("primaryId", league.get("id"))}, iter(league["matches"])


def _fotmob_fixtures(
    resources: list[tuple[dict[str, Any], dict[str, Any]]],
) -> Iterator[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
    for payload, proof in resources:
        for metadata, rows in _fotmob_sections(payload):
            for row in rows:
                if not isinstance(row, dict) or not {"home", "away", "status"} <= row.keys():
                    continue
                yield _fotmob_context(row, metadata, payload), proof, row


def _fixture(
    resources: list[tuple[dict[str, Any], dict[str, Any]]],
    provider: str,
    identifier: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    choices = []
    for payload, proof in resources:
        for row in _records(payload):
            if str(row.get("id")) != identifier:
                continue
            if provider == "football_data_org" and "homeTeam" in row:
                context = {
                    "home": str(row["homeTeam"]["id"]),
                    "away": str(row["awayTeam"]["id"]),
                    "kickoff": datetime.fromisoformat(row["utcDate"]),
                    "country": row["area"]["name"],
                    "league": str(row["competition"]["code"]),
                    "season_start": row["season"]["startDate"],
                    "season_end": row["season"]["endDate"],
                }
            elif provider == "fotmob" and "home" in row and "status" in row:
                details = payload.get("details", {})
                if not isinstance(details, dict):
                    raise ValueError("supporting league metadata is malformed")
                context = _fotmob_context(row, details, payload)
            else:
                continue
            choices.append((context, proof, row))
    contexts = {
        sha256_json({**item[0], "kickoff": item[0]["kickoff"].isoformat()}) for item in choices
    }
    if not choices or len(contexts) != 1:
        raise ValueError("retained fixture context is missing or contradictory")
    return choices[0]


def _records(payload: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield payload
    for _, value in _objects(payload):
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, dict):
                yield item


def _source_registration(
    connection: Connection[Any], request: TeamIdentityCorrection, source: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    row = connection.execute(
        """SELECT to_jsonb(d),to_jsonb(m),to_jsonb(f),to_jsonb(s)
           FROM football.product_provider_mapping_decisions d
           JOIN football.match_provider_mappings m ON m.id=%s AND m.match_id=d.candidate_fixture_id
           JOIN football.product_fixtures f ON f.fixture_id=m.match_id
           JOIN football.matches match ON match.id=f.fixture_id
           JOIN football.seasons s ON s.id=match.season_id WHERE d.decision_id=%s""",
        (request.fixture_registration_id, request.original_decision_id),
    ).fetchone()
    if (
        row is None
        or row[0]["disposition"] != "CONTRADICTORY"
        or row[0]["provider_code"] != "fotmob"
        or row[0]["reason"] != "verified team_provider_mappings contradicts exact-name candidate"
    ):
        raise ValueError("exact retained contradiction and fixture registration are required")
    original, registration, fixture, season = row
    if registration["provider_id"] != source["provider_id"] or registration["valid_to"] is not None:
        raise ValueError("fixture registration does not belong to the source provider")
    if connection.execute(
        """SELECT 1 FROM football.product_provider_mapping_decisions
           WHERE candidate_fixture_id=%s AND disposition='CONTRADICTORY'
             AND decision_id<>%s LIMIT 1""",
        (fixture["fixture_id"], request.original_decision_id),
    ).fetchone():
        raise ValueError("additional retained contradiction requires separate review")
    return original, registration, fixture, season


def _source_context(
    connection: Connection[Any],
    root: Path,
    request: TeamIdentityCorrection,
    source: dict[str, Any],
    verifier: RetainedIdentityVerifier,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    original, registration, fixture, season = _source_registration(connection, request, source)
    context, proof, _ = _fixture(
        _registered_payloads(
            connection, registration["source_snapshot_id"], source["provider"], verifier
        ),
        source["provider"],
        registration["provider_match_id"],
    )
    field = {"HOME": "home", "AWAY": "away"}.get(request.orientation)
    if (
        field is None
        or context[field] != source["provider_team_id"]
        or fixture[field + "_team_id"] != source["team_id"]
    ):
        raise ValueError("source team orientation contradicts the retained fixture")
    if (
        context["kickoff"] != datetime.fromisoformat(fixture["kickoff_at"])
        or context["season_start"] != season["start_date"]
        or context["season_end"] != season["end_date"]
    ):
        raise ValueError("source season or kickoff contradicts its registration")
    return original, context, proof, fixture


def _support_context(
    connection: Connection[Any],
    root: Path,
    original: dict[str, Any],
    context: dict[str, Any],
    request: TeamIdentityCorrection,
    target: dict[str, Any],
    verifier: RetainedIdentityVerifier,
) -> tuple[dict[str, Any], dict[str, Any]]:
    support, proof, _ = _fixture(
        _registered_payloads(connection, original["source_snapshot_id"], "fotmob", verifier),
        "fotmob",
        original["provider_match_id"],
    )
    season = context["season_start"][:4] + "/" + context["season_end"][:4]
    competition = explicit_target("competition", "fotmob", support["league"])
    if (
        support["country"] != "ENG"
        or context["country"] != "England"
        or support["season"] != season
        or support["kickoff"] != context["kickoff"]
        or competition != explicit_target("competition", "football_data_org", context["league"])
    ):
        raise ValueError("supporting competition, season, country or kickoff conflicts")
    native = support["home" if request.orientation == "HOME" else "away"]
    if explicit_target("team", "fotmob", native) != (
        target["provider"],
        target["provider_team_id"],
    ):
        raise ValueError("supporting home/away provider ID conflicts with the target")
    origin = origin_country(connection, "team", "t")
    mapping = connection.execute(
        f"""SELECT m.id,m.team_id,p.code,m.provider_team_id,m.mapping_method,
                  m.mapping_confidence,{origin},m.source_snapshot_id,s.acquired_at
           FROM football.team_provider_mappings m
           JOIN football.providers p ON p.id=m.provider_id
           JOIN football.product_teams t ON t.team_id=m.team_id
           JOIN football.source_snapshots s ON s.id=m.source_snapshot_id
           WHERE p.code='fotmob' AND m.provider_team_id=%s AND m.valid_to IS NULL""",
        (native,),
    ).fetchall()
    if len(mapping) != 1:
        raise ValueError("supporting active crosswalk conflicts with the target UUID")
    qualified = classify_mapping(connection, "team", mapping[0], root, verifier)
    if qualified["disposition"] != "CROSSWALK" or qualified["canonical_id"] != target["team_id"]:
        raise ValueError("supporting mapping fails the shared R2 trust predicate")
    mapping_proof = {
        **qualified["evidence"],
        "source_snapshot_id": qualified["source_snapshot_id"],
        "mapping_id": qualified["mapping_id"],
    }
    return proof, mapping_proof


def _target_context(
    connection: Connection[Any],
    root: Path,
    target: dict[str, Any],
    context: dict[str, Any],
    verifier: RetainedIdentityVerifier,
) -> dict[str, Any]:
    league = explicit_target("competition", "football_data_org", context["league"])
    for payload, proof in _registered_payloads(
        connection, target["source_snapshot_id"], target["provider"], verifier
    ):
        for row in _records(payload):
            if "teams" not in row or "league" not in row:
                continue
            teams, competition = row["teams"], row["league"]
            if not isinstance(teams, dict) or not isinstance(competition, dict):
                continue
            identifiers = {str(team.get("id")) for team in teams.values() if isinstance(team, dict)}
            if (
                target["provider_team_id"] in identifiers
                and league == (target["provider"], str(competition.get("id")))
                and competition.get("country") == context["country"]
                and str(competition.get("season")) == context["season_start"][:4]
            ):
                return proof
    raise ValueError("target team has no retained compatible league/season evidence")


def _replacement_versions(source: dict[str, Any], target: dict[str, Any]) -> None:
    if (source["provider"], target["provider"]) != ("fotmob", "fotmob"):
        raise ValueError("replaced native mappings require the same FotMob provider")
    if (
        source["provider_team_id"] != target["provider_team_id"]
        or source["team_id"] == target["team_id"]
    ):
        raise ValueError("replacement requires the same native ID and a different projection")
    if source["mapping_method"] != "deterministic" or source["mapping_confidence"] != 1:
        raise ValueError("replacement requires the retained full-confidence legacy projection")
    if (
        source["valid_to"] is None
        or source["valid_to"] != target["valid_from"]
        or target["valid_to"] is not None
    ):
        raise ValueError("replacement mapping versions must be adjacent and the target current")
    if datetime.fromisoformat(source["valid_to"]) > datetime.now(UTC):
        raise ValueError("replacement mapping closure is not yet known to be effective")


def _replacement_revocation(
    connection: Connection[Any], request: TeamIdentityCorrection
) -> dict[str, Any]:
    row = connection.execute(
        "SELECT to_jsonb(a) FROM football.product_identity_admissions a "
        "WHERE entity_type='team' AND mapping_id=%s "
        "ORDER BY decided_at DESC,decision_id DESC LIMIT 1",
        (request.source_mapping_id,),
    ).fetchone()
    if row is None:
        raise ValueError("replacement requires the original mapping-change revocation")
    previous = row[0]
    if previous["disposition"] == "CROSSWALK" and previous["corrects_decision_id"] == str(
        request.original_decision_id
    ):
        revoked = connection.execute(
            "SELECT to_jsonb(a) FROM football.product_identity_admissions a WHERE decision_id=%s",
            (previous["evidence"]["replacement"]["prior_revocation_id"],),
        ).fetchone()
        if revoked is None:
            raise ValueError("original replacement revocation is missing")
        previous = revoked[0]
    if (
        previous["disposition"] != "REVOKED"
        or previous["reason"] != "MAPPING_CHANGED_REVALIDATION_REQUIRED"
        or previous["corrects_decision_id"] is not None
    ):
        raise ValueError("only the original mapping-change revocation permits reconstruction")
    return cast(dict[str, Any], previous)


def _replacement_target(
    connection: Connection[Any],
    root: Path,
    target: dict[str, Any],
    verifier: RetainedIdentityVerifier,
) -> dict[str, Any]:
    rows = mapping_rows(connection, "team", mapping_id=UUID(target["id"]))
    if len(rows) != 1:
        raise ValueError("replacement target is not current")
    decision = classify_mapping(connection, "team", rows[0], root, verifier)
    admitted = connection.execute(
        "SELECT corrects_decision_id,"
        "football.product_mapping_trusted('team',mapping_id,canonical_id) "
        "FROM football.product_identity_admissions WHERE entity_type='team' AND mapping_id=%s "
        "ORDER BY decided_at DESC,decision_id DESC LIMIT 1",
        (target["id"],),
    ).fetchone()
    if admitted is None or admitted[0] is not None or not admitted[1]:
        raise ValueError("replacement target requires an independently admitted identity")
    if decision["disposition"] != "CROSSWALK" or decision["canonical_id"] != target["team_id"]:
        raise ValueError("replacement target lost its retained source qualification")
    if not isinstance(target["name"], str) or not target["name"].strip():
        raise ValueError("replacement target has no qualified participant label")
    return decision


def _replacement_scope(
    context: dict[str, Any],
    fixture: dict[str, Any],
    season: dict[str, Any],
    source: dict[str, Any],
    target: dict[str, Any],
) -> str:
    country = country_name(context["country"])
    if country is None or source["country"] != country or target["country"] != country:
        raise ValueError("replacement country conflicts with retained native context")
    league = explicit_target("competition", "fotmob", context["league"])
    if league is None:
        raise ValueError("replacement requires an existing native competition crosswalk")
    if fixture["competition_id"] != str(origin_id("competition", *league, country)):
        raise ValueError("replacement competition differs from its registered fixture")
    if season["start_date"] is None or season["end_date"] is None:
        raise ValueError("replacement requires the registered season period")
    start, end = season["start_date"][:4], season["end_date"][:4]
    label = start if start == end else start + "/" + end
    if normalize_seasons([context["season"]]) != [label]:
        raise ValueError("replacement native season conflicts with the registered period")
    return country


def _native_fixture_signature(context: dict[str, Any], row: dict[str, Any]) -> tuple[Any, ...]:
    names = (row["home"].get("name"), row["away"].get("name"))
    if not all(isinstance(name, str) and name.strip() for name in names):
        raise ValueError("same-native fixture bridge requires both retained participant labels")
    return (
        context["home"],
        context["away"],
        context["kickoff"],
        context["league"],
        country_name(context["country"]),
        normalize_team_name(row["home"]["name"]),
        normalize_team_name(row["away"]["name"]),
    )


def _replacement_bridge(
    old_resources: list[tuple[dict[str, Any], dict[str, Any]]],
    fixture_resources: list[tuple[dict[str, Any], dict[str, Any]]],
    native: str,
    country: str,
    league: str,
    target_label: str,
) -> dict[str, Any]:
    current_ids = {
        str(row["id"])
        for context, _, row in _fotmob_fixtures(fixture_resources)
        if native in (context["home"], context["away"])
    }
    choices: list[dict[str, Any]] = []
    for context, proof, row in _fotmob_fixtures(old_resources):
        if str(row["id"]) not in current_ids or native not in (context["home"], context["away"]):
            continue
        current, current_proof, current_row = _fixture(fixture_resources, "fotmob", str(row["id"]))
        if _native_fixture_signature(context, row) != _native_fixture_signature(
            current, current_row
        ):
            raise ValueError("same-native fixture context changed across retained sources")
        if country_name(context["country"]) != country or context["league"] != league:
            raise ValueError("same-native fixture bridge conflicts with the replacement scope")
        native_label = row["home" if context["home"] == native else "away"]["name"]
        # Labels can expose a contradiction; IDs and retained fixture context prove the link.
        if normalize_team_name(native_label) != normalize_team_name(target_label):
            raise ValueError(
                "native participant label contradicts the qualified replacement target"
            )
        choices.append(
            {"fixture_id": str(row["id"]), "old_resource": proof, "current_resource": current_proof}
        )
    if not choices:
        raise ValueError("replacement requires an exact retained same-native fixture bridge")
    return sorted(choices, key=lambda choice: choice["fixture_id"])[0]


def _qualify_replaced_mapping(
    connection: Connection[Any],
    root: Path,
    request: TeamIdentityCorrection,
    source: dict[str, Any],
    target: dict[str, Any],
    verifier: RetainedIdentityVerifier,
) -> dict[str, Any]:
    migration = connection.execute(
        "SELECT EXISTS(SELECT 1 FROM public.goose_db_version "
        "WHERE version_id=202611030200 AND is_applied)"
    ).fetchone()
    assert migration is not None
    if not migration[0]:
        raise ValueError("replaced native corrections require migration 202611030200")
    _replacement_versions(source, target)
    revocation = _replacement_revocation(connection, request)
    target_decision = _replacement_target(connection, root, target, verifier)
    original, registration, fixture, season = _source_registration(connection, request, source)
    resources = _registered_payloads(
        connection, registration["source_snapshot_id"], "fotmob", verifier
    )
    context, fixture_proof, _ = _fixture(resources, "fotmob", registration["provider_match_id"])
    field = {"HOME": "home", "AWAY": "away"}.get(request.orientation)
    if (
        field is None
        or context[field] != source["provider_team_id"]
        or fixture[field + "_team_id"] != source["team_id"]
    ):
        raise ValueError("replacement source orientation contradicts the retained fixture")
    if context["kickoff"] != datetime.fromisoformat(fixture["kickoff_at"]):
        raise ValueError("replacement kickoff differs from the retained fixture")
    country = _replacement_scope(context, fixture, season, source, target)
    bridge = _replacement_bridge(
        _registered_payloads(connection, source["source_snapshot_id"], "fotmob", verifier),
        resources,
        source["provider_team_id"],
        country,
        context["league"],
        target["name"],
    )
    proof = verify_source_identifier(
        connection,
        root,
        UUID(source["source_snapshot_id"]),
        "fotmob",
        "team",
        source["provider_team_id"],
        country,
        verifier,
    )
    if proof is None or proof["source_resource_id"] != bridge["old_resource"]["source_resource_id"]:
        raise ValueError("replacement source identifier is not bound to the retained bridge")
    context = {
        **context,
        "country": country,
        "kickoff": context["kickoff"].isoformat(),
        "season_start": season["start_date"],
        "season_end": season["end_date"],
    }
    target_proof = {
        **target_decision["evidence"],
        "source_snapshot_id": target["source_snapshot_id"],
        "mapping_id": target["id"],
    }
    proof.update(
        contract="ProductTeamIdentityCorrectionV1",
        reason="REPLACED_NATIVE_MAPPING",
        original_decision=original,
        fixture_registration_id=str(request.fixture_registration_id),
        orientation=request.orientation,
        target_evidence=target_proof,
        context_resources=[bridge["old_resource"], fixture_proof, target_proof],
        context=context,
        replacement={
            "prior_revocation_id": revocation["decision_id"],
            "source_valid_to": source["valid_to"],
            "target_valid_from": target["valid_from"],
            "target_label": target["name"],
            "native_fixture_bridge": bridge,
        },
        policy_version="ProductIdentityTrustV1",
    )
    return {
        "status": "QUALIFIED",
        "entity_type": "team",
        "mapping_id": str(request.source_mapping_id),
        "canonical_id": target["team_id"],
        "provider": "fotmob",
        "provider_id": source["provider_team_id"],
        "source_snapshot_id": source["source_snapshot_id"],
        "source_observed_at": proof["acquired_at"],
        "disposition": "CROSSWALK",
        "reason": "REPLACED_NATIVE_MAPPING_CORRECTED",
        "evidence": proof,
        "corrects_decision_id": str(request.original_decision_id),
        "target_mapping_id": str(request.target_mapping_id),
    }


def _qualify(
    connection: Connection[Any],
    root: Path,
    request: TeamIdentityCorrection,
    *,
    verifier: RetainedIdentityVerifier | None = None,
) -> dict[str, Any]:
    verifier = verifier or RetainedIdentityVerifier(root)
    source, target = (
        _mapping(connection, request.source_mapping_id),
        _mapping(connection, request.target_mapping_id),
    )
    if source["provider"] == target["provider"] == "fotmob":
        return _qualify_replaced_mapping(connection, root, request, source, target, verifier)
    return _qualify_fdo_mapping(connection, root, request, source, target, verifier)


def _qualify_fdo_mapping(
    connection: Connection[Any],
    root: Path,
    request: TeamIdentityCorrection,
    source: dict[str, Any],
    target: dict[str, Any],
    verifier: RetainedIdentityVerifier,
) -> dict[str, Any]:
    if source["provider"] != "football_data_org" or target["provider"] != "api_football":
        raise ValueError("this correction requires retained FDO and API-Football mappings")
    if not _target_not_revoked(connection, request.target_mapping_id):
        raise ValueError("target identity admission is revoked or unresolved")
    if source["valid_to"] is not None or target["valid_to"] is not None:
        raise ValueError("a mapping is no longer current")
    if source["mapping_method"] != "explicit_crosswalk":
        raise ValueError("source row is not an incorrect explicit crosswalk projection")
    if explicit_target("team", source["provider"], source["provider_team_id"]) != (
        target["provider"],
        target["provider_team_id"],
    ):
        raise ValueError("target provider ID is not the approved explicit crosswalk")
    if source["team_id"] != str(
        origin_id("team", source["provider"], source["provider_team_id"], None)
    ):
        raise ValueError("source mapping is not the retained incorrect origin projection")
    original, context, fixture_proof, fixture = _source_context(
        connection, root, request, source, verifier
    )
    target_proof = _target_context(connection, root, target, context, verifier)
    support_proof, support_mapping_proof = _support_context(
        connection, root, original, context, request, target, verifier
    )
    source_proof = verify_source_identifier(
        connection,
        root,
        UUID(source["source_snapshot_id"]),
        source["provider"],
        "team",
        source["provider_team_id"],
        context["country"],
        verifier,
    )
    origin_proof = verify_source_identifier(
        connection,
        root,
        UUID(target["source_snapshot_id"]),
        target["provider"],
        "team",
        target["provider_team_id"],
        target["country"],
        verifier,
    )
    target_disposition, _ = qualify_mapping(
        MappingEvidence(
            "team",
            UUID(target["team_id"]),
            target["provider"],
            target["provider_team_id"],
            target["mapping_method"],
            target["mapping_confidence"],
            target["country"],
            bool(origin_proof),
            bool(origin_proof),
        )
    )
    competition_target = explicit_target("competition", source["provider"], context["league"])
    assert competition_target is not None
    competition_id = origin_id("competition", *competition_target, context["country"])
    disposition, reason = qualify_mapping(
        MappingEvidence(
            "team",
            UUID(target["team_id"]),
            source["provider"],
            source["provider_team_id"],
            "explicit_crosswalk",
            source["mapping_confidence"],
            context["country"],
            bool(source_proof),
            bool(source_proof),
            origin_id("team", target["provider"], target["provider_team_id"], target["country"]),
            target_disposition == "ORIGIN_ANCHOR"
            and fixture["competition_id"] == str(competition_id),
        )
    )
    if disposition != "CROSSWALK" or source_proof is None:
        raise ValueError(reason)
    assert origin_proof is not None
    source_proof.update(
        contract="ProductTeamIdentityCorrectionV1",
        reason="INCORRECT_PRIOR_MAPPING",
        original_decision=original,
        fixture_registration_id=str(request.fixture_registration_id),
        orientation=request.orientation,
        target_evidence={**origin_proof, "source_snapshot_id": target["source_snapshot_id"]},
        context_resources=[fixture_proof, target_proof, support_proof, support_mapping_proof],
        context={**context, "kickoff": context["kickoff"].isoformat()},
        policy_version="ProductIdentityTrustV1",
    )
    return {
        "status": "QUALIFIED",
        "entity_type": "team",
        "mapping_id": str(request.source_mapping_id),
        "canonical_id": target["team_id"],
        "provider": source["provider"],
        "provider_id": source["provider_team_id"],
        "source_snapshot_id": source["source_snapshot_id"],
        "source_observed_at": source_proof["acquired_at"],
        "disposition": disposition,
        "reason": "INCORRECT_PRIOR_MAPPING_CORRECTED",
        "evidence": source_proof,
        "corrects_decision_id": str(request.original_decision_id),
        "target_mapping_id": str(request.target_mapping_id),
    }


def qualify_team_correction(
    connection: Connection[Any],
    root: Path,
    request: TeamIdentityCorrection,
    *,
    verifier: RetainedIdentityVerifier | None = None,
) -> dict[str, Any]:
    """Read-only qualification; never fabricate an operational observation or decision time."""
    try:
        return _qualify(connection, root, request, verifier=verifier)
    except (ValueError, OSError, KeyError, TypeError, ValidationError, RecursionError) as error:
        return {
            "status": "UNRESOLVED",
            "reason": str(error),
            "source_mapping_id": str(request.source_mapping_id),
        }


def _retry_linked_correction(
    connection: Connection[Any],
    root: Path,
    request: TeamIdentityCorrection,
    previous: dict[str, Any] | None,
    prepared: dict[str, Any],
    reviewed_revalidation: bool,
    verifier: RetainedIdentityVerifier,
) -> dict[str, Any] | None:
    """Replay a linked decision or permit its existing explicit continuation rule."""
    if previous is None:
        return None
    if previous["corrects_decision_id"] is None:
        if previous["disposition"] == "REVOKED" and (
            prepared.get("status"),
            prepared.get("reason"),
        ) != ("QUALIFIED", "REPLACED_NATIVE_MAPPING_CORRECTED"):
            raise ValueError("a revoked source mapping requires a new reviewed promotion")
        return None
    if (
        previous["corrects_decision_id"],
        previous["target_mapping_id"],
        previous["evidence"]["fixture_registration_id"],
        previous["evidence"]["orientation"],
    ) != (
        str(request.original_decision_id),
        str(request.target_mapping_id),
        str(request.fixture_registration_id),
        request.orientation,
    ):
        raise ValueError("existing correction conflicts with the requested operation")
    if previous["disposition"] == "CROSSWALK":
        result = qualify_team_correction(connection, root, request, verifier=verifier)
        if result["status"] != "QUALIFIED":
            raise ValueError(result["reason"])
    if reviewed_revalidation and previous["disposition"] == "REVOKED":
        if previous["reason"] != "MAPPING_CHANGED_REVALIDATION_REQUIRED":
            raise ValueError("only a mapping-change revocation permits reviewed revalidation")
        return None
    return {**previous, "decided_at": datetime.fromisoformat(previous["decided_at"])}


def correct_team_identity(
    connection: Connection[Any],
    root: Path,
    request: TeamIdentityCorrection,
    *,
    reviewed_revalidation: bool = False,
    verifier: RetainedIdentityVerifier | None = None,
) -> dict[str, Any]:
    """Append one qualified correction atomically; callers control outer transaction commit."""
    ready = connection.execute(
        "SELECT to_regprocedure('football.product_team_identity_at(uuid,timestamptz)') IS NOT NULL"
    ).fetchone()
    if not ready or not ready[0]:
        raise ValueError("team identity correction requires migration 202610140100")
    verifier = verifier or RetainedIdentityVerifier(root)
    prepared = qualify_team_correction(connection, root, request, verifier=verifier)
    verifier.seal()
    with connection.transaction():
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
        previous = connection.execute(
            """SELECT to_jsonb(a) FROM football.product_identity_admissions a
               WHERE mapping_id=%s AND entity_type='team'
               ORDER BY decided_at DESC,decision_id DESC LIMIT 1""",
            (request.source_mapping_id,),
        ).fetchone()
        replayed = _retry_linked_correction(
            connection,
            root,
            request,
            previous[0] if previous else None,
            prepared,
            reviewed_revalidation,
            verifier,
        )
        if replayed is not None:
            return replayed
        result = qualify_team_correction(connection, root, request, verifier=verifier)
        if result["status"] != "QUALIFIED":
            raise ValueError(result["reason"])
        semantic = {
            key: value
            for key, value in result.items()
            if key not in {"status", "source_observed_at"}
        }
        decision = connection.execute(
            """INSERT INTO football.product_identity_admissions
               (entity_type,mapping_id,canonical_id,provider_code,provider_entity_id,disposition,reason,
                source_snapshot_id,source_observed_at,evidence,evidence_sha256,
                corrects_decision_id,target_mapping_id)
               VALUES ('team',%s,%s,%s,%s,'CROSSWALK',%s,%s,%s,%s,%s,%s,%s)
               RETURNING to_jsonb(product_identity_admissions)""",
            (
                result["mapping_id"],
                result["canonical_id"],
                result["provider"],
                result["provider_id"],
                result["reason"],
                result["source_snapshot_id"],
                result["source_observed_at"],
                Jsonb(result["evidence"]),
                sha256_json(semantic),
                request.original_decision_id,
                request.target_mapping_id,
            ),
        ).fetchone()
        assert decision is not None
        payload = {**decision[0], "decided_at": datetime.fromisoformat(decision[0]["decided_at"])}
    from football.product.standings_snapshots import invalidate_standings_after_identity_change

    invalidate_standings_after_identity_change(
        connection,
        team_ids=(UUID(str(payload["canonical_id"])),),
    )
    return payload


def revalidate_team_correction(
    connection: Connection[Any],
    root: Path,
    decision: dict[str, Any],
    *,
    verifier: RetainedIdentityVerifier | None = None,
) -> dict[str, Any]:
    """Audit and automated ingestion share qualification without replacing linked decisions."""
    result = {
        "entity_type": "team",
        "mapping_id": decision["mapping_id"],
        "canonical_id": decision["canonical_id"],
        "provider": decision["provider_code"],
        "provider_id": decision["provider_entity_id"],
        "disposition": decision["disposition"],
        "reason": decision["reason"],
        "source_snapshot_id": decision["source_snapshot_id"],
        "source_observed_at": decision["source_observed_at"],
        "evidence": decision["evidence"],
        "corrects_decision_id": decision["corrects_decision_id"],
        "decision_id": decision["decision_id"],
    }
    if decision["disposition"] == "REVOKED":
        return result
    request = TeamIdentityCorrection(
        UUID(decision["mapping_id"]),
        UUID(decision["target_mapping_id"]),
        UUID(decision["corrects_decision_id"]),
        UUID(decision["evidence"]["fixture_registration_id"]),
        decision["evidence"]["orientation"],
    )
    qualified = qualify_team_correction(connection, root, request, verifier=verifier)
    if qualified["status"] != "QUALIFIED":
        result.update(disposition="UNRESOLVED", reason=qualified["reason"])
    return result


def revoke_team_correction(
    connection: Connection[Any], decision_id: UUID, reason: str
) -> dict[str, Any]:
    """Revoke the effective corrected identity without removing any earlier event."""
    if not reason.strip():
        raise ValueError("revocation reason is required")
    with connection.transaction():
        acquire_locks(connection, (IDENTITY_ADMISSION_LOCK,))
        row = connection.execute(
            """SELECT to_jsonb(latest) FROM football.product_identity_admissions original
               CROSS JOIN LATERAL (SELECT * FROM football.product_identity_admissions
                   WHERE mapping_id=original.mapping_id AND entity_type='team'
                   ORDER BY decided_at DESC,decision_id DESC LIMIT 1) latest
               WHERE original.decision_id=%s AND original.corrects_decision_id IS NOT NULL""",
            (decision_id,),
        ).fetchone()
        if row is None:
            raise ValueError("linked team correction is missing")
        if row[0]["disposition"] == "REVOKED":
            return cast(dict[str, Any], row[0])
        result = connection.execute(
            """INSERT INTO football.product_identity_admissions
               (entity_type,mapping_id,canonical_id,provider_code,provider_entity_id,disposition,reason,
                source_snapshot_id,source_observed_at,evidence,evidence_sha256,
                corrects_decision_id,target_mapping_id)
               SELECT entity_type,mapping_id,canonical_id,provider_code,provider_entity_id,
                      'REVOKED',%s,
                      source_snapshot_id,source_observed_at,evidence,evidence_sha256,
                      corrects_decision_id,target_mapping_id
               FROM football.product_identity_admissions WHERE decision_id=%s
               RETURNING to_jsonb(product_identity_admissions)""",
            (reason, row[0]["decision_id"]),
        ).fetchone()
        assert result is not None
        return cast(dict[str, Any], result[0])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--data-root", type=Path, default=Path(".local/football-data"))
    for name in (
        "source-mapping-id",
        "target-mapping-id",
        "original-decision-id",
        "fixture-registration-id",
    ):
        parser.add_argument("--" + name, type=UUID, required=True)
    parser.add_argument("--orientation", choices=("HOME", "AWAY"), required=True)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Append a prospective correction; requires database mutation authorisation.",
    )
    args = parser.parse_args(argv)
    request = TeamIdentityCorrection(
        args.source_mapping_id,
        args.target_mapping_id,
        args.original_decision_id,
        args.fixture_registration_id,
        args.orientation,
    )
    with psycopg.connect(args.database_url) as connection:
        if not args.apply:
            connection.execute("SET TRANSACTION READ ONLY")
        result = (
            correct_team_identity(connection, args.data_root, request)
            if args.apply
            else qualify_team_correction(connection, args.data_root, request)
        )
    print(json.dumps(result, sort_keys=True, default=str))
    return (
        0 if result.get("status") == "QUALIFIED" or result.get("disposition") == "CROSSWALK" else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
