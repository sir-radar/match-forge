"""Validate and import a versioned RivalryRegistryV1 file.

Imports are idempotent per (registry_version, file digest). An entry that an
Admin has reviewed, corrected or disabled keeps the Admin decision: the file
never overwrites it, and the skip is recorded in the audit log.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.domain import normalize_team_name

_SCHEMA_PATH = (
    Path(__file__).resolve().parents[5] / "schemas/contracts/rivalry-registry-v1.schema.json"
)
DEFAULT_REGISTRY_PATH = Path(__file__).resolve().parents[5] / "data/rivalries/registry-v1.json"
REGISTRY_ACTOR_PREFIX = "registry:"
_DEFINITION_FIELDS = (
    "name",
    "display_kind",
    "rivalry_types",
    "geographic_scope",
    "competition_scope",
    "valid_from",
    "valid_to",
    "summary",
    "source_references",
    "review_status",
    "notes",
)


class RegistryError(ValueError):
    """The registry file is invalid or internally inconsistent."""


@dataclass(frozen=True)
class Registry:
    version: str
    curated_at: str
    sha256: str
    clubs: tuple[Mapping[str, Any], ...]
    rivalries: tuple[Mapping[str, Any], ...]


@dataclass
class ImportSummary:
    registry_version: str
    already_imported: bool = False
    clubs_written: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    kept_admin_decision: list[str] = field(default_factory=list)
    retired: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "registry_version": self.registry_version,
            "already_imported": self.already_imported,
            "clubs_written": self.clubs_written,
            "inserted": self.inserted,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "kept_admin_decision": sorted(self.kept_admin_decision),
            "retired": sorted(self.retired),
        }


def load_registry(path: Path) -> Registry:
    payload = path.read_bytes()
    document = json.loads(payload)
    schema = json.loads(_SCHEMA_PATH.read_bytes())
    errors = sorted(
        Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(document),
        key=lambda error: list(error.absolute_path),
    )
    if errors:
        location = "/".join(str(part) for part in errors[0].absolute_path)
        raise RegistryError(f"registry {path} is invalid at {location}: {errors[0].message}")
    _check_consistency(document)
    return Registry(
        version=document["registry_version"],
        curated_at=document["curated_at"],
        sha256=hashlib.sha256(payload).hexdigest(),
        clubs=tuple(document["clubs"]),
        rivalries=tuple(document["rivalries"]),
    )


def _check_consistency(document: Mapping[str, Any]) -> None:
    club_keys = [club["club_key"] for club in document["clubs"]]
    if len(club_keys) != len(set(club_keys)):
        raise RegistryError("registry repeats a club_key")
    known = set(club_keys)
    seen_ids: set[str] = set()
    seen_pairs: set[tuple[str, str, str]] = set()
    for rivalry in document["rivalries"]:
        rivalry_id = rivalry["rivalry_id"]
        if rivalry_id in seen_ids:
            raise RegistryError(f"registry repeats rivalry_id {rivalry_id}")
        seen_ids.add(rivalry_id)
        missing = set(rivalry["club_keys"]) - known
        if missing:
            raise RegistryError(f"{rivalry_id} names unknown clubs {sorted(missing)}")
        low, high = sorted(rivalry["club_keys"])
        pair = (low, high, rivalry["valid_from"])
        if pair in seen_pairs:
            raise RegistryError(f"{rivalry_id} repeats a club pair and start date")
        seen_pairs.add(pair)
        if rivalry["valid_to"] is not None and rivalry["valid_to"] <= rivalry["valid_from"]:
            raise RegistryError(f"{rivalry_id} ends before it starts")


def normalized_aliases(club: Mapping[str, Any]) -> list[str]:
    # "Arsenal F.C." and "Arsenal FC" must both reduce to "arsenal".
    sources = [club["name"], *club["aliases"]]
    names = {normalize_team_name(alias.replace(".", "")) for alias in sources}
    names |= {normalize_team_name(alias) for alias in sources}
    return sorted(name for name in names if name)


def import_registry(connection: Connection[Any], registry: Registry) -> ImportSummary:
    """Write the registry in one transaction. The caller commits."""
    summary = ImportSummary(registry.version)
    actor = REGISTRY_ACTOR_PREFIX + registry.version
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM football.rivalry_registry_imports "
            "WHERE registry_version=%s AND file_sha256=%s",
            (registry.version, registry.sha256),
        )
        if cursor.fetchone():
            summary.already_imported = True
            return summary
    for club in registry.clubs:
        _upsert_club(connection, club)
        summary.clubs_written += 1
    for rivalry in registry.rivalries:
        _import_rivalry(connection, registry, actor, rivalry, summary)
    summary.retired = _retire_dropped(connection, registry, actor)
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO football.rivalry_registry_imports "
            "(registry_version,file_sha256,imported_by,summary) VALUES (%s,%s,%s,%s)",
            (registry.version, registry.sha256, actor, Jsonb(summary.as_dict())),
        )
        cursor.execute(
            "INSERT INTO football.rivalry_events (subject_type,subject_id,action,actor,after) "
            "VALUES ('IMPORT',%s,'IMPORTED',%s,%s)",
            (registry.version, actor, Jsonb(summary.as_dict())),
        )
    return summary


def _upsert_club(connection: Connection[Any], club: Mapping[str, Any]) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            """INSERT INTO football.rivalry_clubs
                   (club_key,name,country,aliases,normalized_aliases,founded,dissolved)
               VALUES (%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (club_key) DO UPDATE SET
                   name=EXCLUDED.name, country=EXCLUDED.country,
                   aliases=ARRAY(SELECT DISTINCT unnest(rivalry_clubs.aliases || EXCLUDED.aliases)
                                 ORDER BY 1),
                   normalized_aliases=ARRAY(
                       SELECT DISTINCT unnest(rivalry_clubs.normalized_aliases
                                              || EXCLUDED.normalized_aliases) ORDER BY 1),
                   founded=EXCLUDED.founded, dissolved=EXCLUDED.dissolved,
                   updated_at=statement_timestamp()
               WHERE (rivalry_clubs.name,rivalry_clubs.country,rivalry_clubs.founded,
                      rivalry_clubs.dissolved)
                     IS DISTINCT FROM (EXCLUDED.name,EXCLUDED.country,EXCLUDED.founded,
                                       EXCLUDED.dissolved)
                  OR NOT rivalry_clubs.aliases @> EXCLUDED.aliases""",
            (
                club["club_key"],
                club["name"],
                club["country"],
                sorted(club["aliases"]),
                normalized_aliases(club),
                club["founded"],
                club["dissolved"],
            ),
        )


def _definition_row(rivalry: Mapping[str, Any]) -> dict[str, Any]:
    row = {name: rivalry[name] for name in _DEFINITION_FIELDS}
    row["club_a"], row["club_b"] = sorted(rivalry["club_keys"])
    return row


def _import_rivalry(
    connection: Connection[Any],
    registry: Registry,
    actor: str,
    rivalry: Mapping[str, Any],
    summary: ImportSummary,
) -> None:
    row = _definition_row(rivalry)
    with connection.cursor() as cursor:
        cursor.execute(
            """SELECT name,display_kind,rivalry_types,geographic_scope,competition_scope,
                      valid_from::text,valid_to::text,summary,source_references,review_status,
                      notes,club_a,club_b,reviewed_by
               FROM football.rivalry_definitions WHERE rivalry_id=%s FOR UPDATE""",
            (rivalry["rivalry_id"],),
        )
        existing = cursor.fetchone()
    if existing is None:
        _insert_rivalry(connection, registry, actor, rivalry["rivalry_id"], row)
        summary.inserted += 1
        return
    current = dict(zip((*_DEFINITION_FIELDS, "club_a", "club_b"), existing[:13], strict=True))
    reviewed_by = existing[13]
    if reviewed_by is not None and not reviewed_by.startswith(REGISTRY_ACTOR_PREFIX):
        summary.kept_admin_decision.append(rivalry["rivalry_id"])
        return
    if current == row:
        summary.unchanged += 1
        return
    _update_rivalry(connection, registry, actor, rivalry["rivalry_id"], current, row)
    summary.updated += 1


def _review_columns(registry: Registry, actor: str, status: str) -> tuple[str | None, str | None]:
    if status == "VERIFIED":
        return actor, registry.curated_at
    return None, None


def _insert_rivalry(
    connection: Connection[Any],
    registry: Registry,
    actor: str,
    rivalry_id: str,
    row: dict[str, Any],
) -> None:
    reviewed_by, reviewed_at = _review_columns(registry, actor, row["review_status"])
    with connection.cursor() as cursor:
        cursor.execute(
            """INSERT INTO football.rivalry_definitions
                   (rivalry_id,name,display_kind,rivalry_types,geographic_scope,competition_scope,
                    valid_from,valid_to,club_a,club_b,summary,source_references,review_status,
                    origin,registry_version,reviewed_by,reviewed_at,notes)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'REGISTRY',%s,%s,%s,%s)""",
            (
                rivalry_id,
                row["name"],
                row["display_kind"],
                row["rivalry_types"],
                row["geographic_scope"],
                row["competition_scope"],
                row["valid_from"],
                row["valid_to"],
                row["club_a"],
                row["club_b"],
                row["summary"],
                Jsonb(row["source_references"]),
                row["review_status"],
                registry.version,
                reviewed_by,
                reviewed_at,
                row["notes"],
            ),
        )
        _event(cursor, rivalry_id, "IMPORTED", actor, None, row)


def _update_rivalry(
    connection: Connection[Any],
    registry: Registry,
    actor: str,
    rivalry_id: str,
    before: dict[str, Any],
    row: dict[str, Any],
) -> None:
    reviewed_by, reviewed_at = _review_columns(registry, actor, row["review_status"])
    with connection.cursor() as cursor:
        cursor.execute(
            """UPDATE football.rivalry_definitions SET
                   name=%s,display_kind=%s,rivalry_types=%s,geographic_scope=%s,
                   competition_scope=%s,valid_from=%s,valid_to=%s,club_a=%s,club_b=%s,summary=%s,
                   source_references=%s,review_status=%s,notes=%s,registry_version=%s,
                   reviewed_by=%s,reviewed_at=%s,revision=revision+1,
                   updated_at=statement_timestamp()
               WHERE rivalry_id=%s""",
            (
                row["name"],
                row["display_kind"],
                row["rivalry_types"],
                row["geographic_scope"],
                row["competition_scope"],
                row["valid_from"],
                row["valid_to"],
                row["club_a"],
                row["club_b"],
                row["summary"],
                Jsonb(row["source_references"]),
                row["review_status"],
                row["notes"],
                registry.version,
                reviewed_by,
                reviewed_at,
                rivalry_id,
            ),
        )
        _event(cursor, rivalry_id, "REGISTRY_UPDATED", actor, before, row)


def _event(
    cursor: Any,
    rivalry_id: str,
    action: str,
    actor: str,
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any],
) -> None:
    cursor.execute(
        "INSERT INTO football.rivalry_events (subject_type,subject_id,action,actor,before,after) "
        "VALUES ('RIVALRY',%s,%s,%s,%s,%s)",
        (
            rivalry_id,
            action,
            actor,
            None if before is None else Jsonb(_jsonable(before)),
            Jsonb(_jsonable(after)),
        ),
    )


def _jsonable(row: Mapping[str, Any]) -> dict[str, Any]:
    return {key: str(value) if hasattr(value, "isoformat") else value for key, value in row.items()}


def _retire_dropped(connection: Connection[Any], registry: Registry, actor: str) -> list[str]:
    """Disable registry entries a newer file no longer contains, unless someone decided them."""
    rows = connection.execute(
        """UPDATE football.rivalry_definitions SET review_status='DISABLED', reviewed_by=%s,
               reviewed_at=statement_timestamp(), revision=revision+1,
               updated_at=statement_timestamp()
           WHERE origin='REGISTRY' AND review_status IN ('VERIFIED','CANDIDATE')
             AND (reviewed_by IS NULL OR reviewed_by LIKE 'registry:%%')
             AND NOT (rivalry_id = ANY(%s))
           RETURNING rivalry_id""",
        (actor, [item["rivalry_id"] for item in registry.rivalries]),
    ).fetchall()
    for (rivalry_id,) in rows:
        connection.execute(
            "INSERT INTO football.rivalry_events (subject_type,subject_id,action,actor,after) "
            "VALUES ('RIVALRY',%s,'REGISTRY_RETIRED',%s,%s)",
            (rivalry_id, actor, Jsonb({"registry_version": registry.version})),
        )
    return sorted(rivalry_id for (rivalry_id,) in rows)


def refold_club_aliases(connection: Connection[Any], *, apply: bool = True) -> int:
    """Add the current fold of each club's names to its stored aliases, so a name with
    letters NFKD cannot decompose ("Sønderjyske") still matches. Idempotent; the caller
    commits. Kept here so forecasting code never reads the registry."""
    changed = []
    for key, name, aliases, stored in connection.execute(
        "SELECT club_key,name,aliases,normalized_aliases FROM football.rivalry_clubs"
    ):
        merged = sorted(set(stored) | set(normalized_aliases({"name": name, "aliases": aliases})))
        if merged != sorted(stored):
            changed.append((merged, key))
    if apply and changed:
        connection.cursor().executemany(
            "UPDATE football.rivalry_clubs SET normalized_aliases=%s WHERE club_key=%s", changed
        )
    return len(changed)
