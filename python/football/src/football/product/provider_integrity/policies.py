"""The versioned provider integrity policy: load, validate and register."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.domain import sha256_json

POLICY_V1 = "config/provider-integrity/policy-v1.json"
CONTRACT = "ProviderIntegrityPolicyV1"
RELATIONS = {"SAME_UPSTREAM", "DERIVED", "DEPENDENT", "INDEPENDENT", "UNKNOWN"}
LAYERS = {"UPSTREAM", "PARSER", "NORMALIZATION", "IDENTITY", "ADMISSION"}
HEALTH_ORDER = ("CRITICAL", "WARNING", "DEGRADED", "HEALTHY", "INSUFFICIENT_EVIDENCE")


class PolicyMismatchError(ValueError):
    """A registered policy version has a different body than the file."""


@dataclass(frozen=True, slots=True)
class RootCause:
    key: str
    layer: str
    systematic: bool
    checks: frozenset[str]
    files: frozenset[str]
    seasons: frozenset[str]
    file_pattern: re.Pattern[str] | None

    def matches(self, check: str, source_path: str) -> bool:
        if check not in self.checks:
            return False
        if self.files and source_path not in self.files:
            return False
        if self.seasons and source_path.split("/", 1)[0] not in self.seasons:
            return False
        return self.file_pattern is None or bool(self.file_pattern.search(source_path))


@dataclass(frozen=True, slots=True)
class Policy:
    version: int
    sha256: str
    body: dict[str, Any]
    causes: tuple[RootCause, ...] = ()

    @classmethod
    def of(cls, body: dict[str, Any], sha256: str | None = None) -> Policy:
        validate(body)
        return cls(int(body["version"]), sha256 or sha256_json(body), body, _root_causes(body))

    @property
    def date_tolerance_days(self) -> int:
        return int(self.body["same_event"]["date_tolerance_days"])

    @property
    def kickoff_tolerance_minutes(self) -> int:
        return int(self.body["kickoff"]["offset_tolerance_minutes"])

    @property
    def season_margin_days(self) -> int:
        return int(self.body["season_span"]["margin_days"])

    @property
    def max_shift_days(self) -> int:
        return int(self.body["date_shift"]["max_days"])

    def window_days(self, name: str) -> int:
        return int(self.body["windows"][name])

    @property
    def official_outcomes(self) -> frozenset[str]:
        return frozenset(self.body["official_results"]["accepted_outcomes"])

    def relation(self, first: str, second: str) -> str:
        """The independence register's relation; an unlisted pair is ``UNKNOWN``."""
        for entry in self.body["independence"]:
            if set(entry["providers"]) == {first, second}:
                return str(entry["relation"])
        return "UNKNOWN"

    def independent(self, flagged: str, other: str) -> bool:
        return self.relation(flagged, other) == "INDEPENDENT"

    def root_cause(self, check: str, source_path: str) -> RootCause | None:
        """The first registered root cause that explains this check on this file."""
        return next((cause for cause in self.causes if cause.matches(check, source_path)), None)


def _root_causes(body: dict[str, Any]) -> tuple[RootCause, ...]:
    return tuple(
        RootCause(
            key=item["key"],
            layer=item["layer"],
            systematic=bool(item["systematic"]),
            checks=frozenset(item["checks"]),
            files=frozenset(item.get("files", ())),
            seasons=frozenset(item.get("seasons", ())),
            file_pattern=re.compile(item["file_pattern"]) if "file_pattern" in item else None,
        )
        for item in body["root_causes"]
    )


def load_policy(path: Path) -> Policy:
    return Policy.of(dict(json.loads(path.read_text())))


def validate(body: dict[str, Any]) -> None:
    if body.get("contract") != CONTRACT or not isinstance(body.get("version"), int):
        raise ValueError("not a provider integrity policy")
    if [rule["health"] for rule in body["health_rules"]] != list(HEALTH_ORDER):
        raise ValueError("health rules must be listed in the order they are checked")
    pairs = [frozenset(entry["providers"]) for entry in body["independence"]]
    if len(set(pairs)) != len(pairs) or any(len(pair) != 2 for pair in pairs):
        raise ValueError("each independence pair names two providers once")
    for entry in body["independence"]:
        if entry["relation"] not in RELATIONS or not str(entry.get("evidence", "")).strip():
            raise ValueError("each independence pair needs a known relation and its evidence")
    keys = [cause["key"] for cause in body["root_causes"]]
    if len(set(keys)) != len(keys):
        raise ValueError("root cause keys must be unique")
    for cause in body["root_causes"]:
        if cause["layer"] not in LAYERS or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,127}", cause["key"]):
            raise ValueError(f"invalid root cause {cause['key']}")
        if "file_pattern" in cause:
            re.compile(cause["file_pattern"])


def register(connection: Connection[Any], policy: Policy) -> bool:
    """Register the policy version once; returns whether this call inserted it."""
    inserted = connection.execute(
        """INSERT INTO football.provider_integrity_policies (version, sha256, body)
           VALUES (%s, %s, %s) ON CONFLICT (version) DO NOTHING""",
        (policy.version, policy.sha256, Jsonb(policy.body)),
    ).rowcount
    registered(connection, policy.version, expected=policy.sha256)
    return inserted == 1


def registered(connection: Connection[Any], version: int, *, expected: str | None = None) -> Policy:
    """The registered policy, verified against its stored digest."""
    row = connection.execute(
        "SELECT sha256, body FROM football.provider_integrity_policies WHERE version = %s",
        (version,),
    ).fetchone()
    if row is None:
        raise LookupError(f"provider integrity policy v{version} is not registered")
    sha, body = row
    if sha256_json(body) != sha or (expected is not None and sha != expected):
        raise PolicyMismatchError(f"provider integrity policy v{version} differs from its file")
    return Policy.of(body, sha)
