"""Validate a release's environment contract against the effective configuration.

The contract (``infrastructure/release/environment-contract.json``) is read
from the candidate commit, so each release is checked against its own
requirements. The configuration is the trusted ``runtime.env`` the services
source, which in the operating workspace sources the workspace ``.env``.

Reports name variables, affected services and the expected form. They never
contain a value, so they are safe for Admin. The only derived value kept is
a SHA-256 fingerprint of build-scope variables, which are compiled into the
public web bundle and are therefore not secret; a contract that marks a
build variable secret is rejected.
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
import zoneinfo
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CONTRACT_PATH = "infrastructure/release/environment-contract.json"
SCOPES = {"runtime", "build", "development"}
REQUIREMENTS = {"required", "optional", "conditional"}
FORMATS = {
    "postgres_url",
    "host_port",
    "http_url",
    "absolute_path",
    "time_zone",
    "duration",
    "schedule",
    "integer",
    "enum",
}
DURATION = re.compile(r"(?:(\d+(?:\.\d+)?)(ns|us|µs|ms|s|m|h))+")
UNIT_SECONDS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1, "m": 60, "h": 3600}
EXPECTED = {
    "postgres_url": "a postgres:// or postgresql:// URL with a host",
    "host_port": "host:port",
    "http_url": "an http:// or https:// URL",
    "absolute_path": "an absolute path",
    "time_zone": "an IANA time zone such as Africa/Lagos",
    "duration": "a Go duration such as 30s or 1h",
    "schedule": "0 or a Go duration of at least 30s",
    "integer": "an integer",
    "enum": "one of the documented values",
}


class ContractError(ValueError):
    pass


def load_contract(text: str) -> dict[str, Any]:
    """Parse and check the contract's own shape; raise ``ContractError`` if invalid."""
    try:
        contract: dict[str, Any] = json.loads(text)
    except json.JSONDecodeError as error:
        raise ContractError(f"Environment contract is not JSON: {error.msg}.") from error
    variables = contract.get("variables") if isinstance(contract, dict) else None
    if contract.get("version") != 1 or not isinstance(variables, dict):
        raise ContractError("Environment contract must be version 1 with variables.")
    for name, spec in variables.items():
        if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", name) or not isinstance(spec, dict):
            raise ContractError(f"{name}: invalid variable entry.")
        if spec.get("scope") not in SCOPES or spec.get("requirement") not in REQUIREMENTS:
            raise ContractError(f"{name}: scope or requirement is not recognised.")
        if spec.get("format") is not None and spec["format"] not in FORMATS:
            raise ContractError(f"{name}: format {spec['format']} is not recognised.")
        if spec["requirement"] == "conditional" and not isinstance(spec.get("required_when"), dict):
            raise ContractError(f"{name}: a conditional variable needs required_when.")
        if spec["scope"] == "build" and spec.get("secret"):
            raise ContractError(f"{name}: build variables are public and cannot be secret.")
        if spec.get("format") == "enum" and not isinstance(spec.get("values"), list):
            raise ContractError(f"{name}: an enum needs values.")
    return contract


def env_example_problems(contract: dict[str, Any], example: str) -> list[str]:
    """Names in .env.example and the contract must match one to one."""
    listed = set(re.findall(r"^([A-Z_][A-Z0-9_]*)=", example, re.M))
    declared = set(contract["variables"])
    return [f"{n} is in .env.example but not the contract." for n in sorted(listed - declared)] + [
        f"{n} is in the contract but not .env.example." for n in sorted(declared - listed)
    ]


def seconds(value: str) -> float | None:
    if value == "0":
        return 0.0
    if not DURATION.fullmatch(value):
        return None
    return sum(
        float(n) * UNIT_SECONDS[u]
        for n, u in re.findall(r"(\d+(?:\.\d+)?)(ns|us|µs|ms|s|m|h)", value)
    )


def format_problem(spec: dict[str, Any], value: str) -> str | None:  # noqa: C901, PLR0911
    """Why ``value`` does not match the variable's format, without quoting it."""
    kind = spec.get("format")
    for forbidden in spec.get("forbid_substrings", []):
        if forbidden in value:
            return f"must not contain {forbidden}"
    if kind is None:
        return None
    if kind == "postgres_url":
        parsed = urllib.parse.urlsplit(value)
        if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname:
            return f"must be {EXPECTED[kind]}"
    elif kind == "host_port":
        match = re.fullmatch(r"(\[[0-9a-fA-F:]+\]|[^:\s\[\]]*):(\d{1,5})", value)
        if not match or not 0 < int(match[2]) < 65536:
            return f"must be {EXPECTED[kind]}"
    elif kind == "http_url":
        parsed = urllib.parse.urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return f"must be {EXPECTED[kind]}"
    elif kind == "absolute_path":
        if not value.startswith("/"):
            return f"must be {EXPECTED[kind]}"
    elif kind == "time_zone":
        try:
            zoneinfo.ZoneInfo(value)
        except (zoneinfo.ZoneInfoNotFoundError, ValueError):
            return f"must be {EXPECTED[kind]}"
    elif kind in {"duration", "schedule"}:
        parsed_seconds = seconds(value)
        floor = 30.0 if kind == "schedule" else float(spec.get("minimum_seconds", 0))
        if parsed_seconds is None or (
            parsed_seconds < floor and not (kind == "schedule" and parsed_seconds == 0)
        ):
            return f"must be {EXPECTED[kind]}"
    elif kind == "integer":
        if not re.fullmatch(r"-?\d+", value):
            return f"must be {EXPECTED[kind]}"
        if not spec.get("minimum", int(value)) <= int(value) <= spec.get("maximum", int(value)):
            return f"must be an integer from {spec.get('minimum')} to {spec.get('maximum')}"
    elif kind == "enum" and value not in spec["values"]:
        return "must be one of " + ", ".join(spec["values"])
    return None


@dataclass(frozen=True)
class Problem:
    name: str
    scope: str
    problem: str  # MISSING, EMPTY, MALFORMED or INCOMPATIBLE
    services: tuple[str, ...]
    instruction: str

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "scope": self.scope,
            "problem": self.problem,
            "services": list(self.services),
            "instruction": self.instruction,
        }


def required(spec: dict[str, Any], environment: dict[str, str]) -> bool:
    if spec["requirement"] == "required":
        return True
    if spec["requirement"] == "conditional":
        return all(environment.get(k) == v for k, v in spec["required_when"].items())
    return False


def validate(
    contract: dict[str, Any], environment: dict[str, str], scopes: set[str]
) -> list[Problem]:
    problems = []
    for name, spec in sorted(contract["variables"].items()):
        if spec["scope"] not in scopes:
            continue
        services = tuple(spec.get("services", ()))
        value = environment.get(name)
        needed = required(spec, environment)
        condition = (
            " because " + ", ".join(f"{k}={v}" for k, v in spec["required_when"].items())
            if spec["requirement"] == "conditional"
            else ""
        )
        if value is None and needed:
            problems.append(
                Problem(name, spec["scope"], "MISSING", services, f"Set {name}{condition}.")
            )
        elif value is not None and not value.strip() and needed:
            problems.append(
                Problem(name, spec["scope"], "EMPTY", services, f"Give {name} a value{condition}.")
            )
        elif needed and value and spec.get("required_value") not in {None, value}:
            problems.append(
                Problem(
                    name,
                    spec["scope"],
                    "MALFORMED",
                    services,
                    f"{name} must be {spec['required_value']}{condition}.",
                )
            )
        elif value and (issue := format_problem(spec, value)):
            problems.append(Problem(name, spec["scope"], "MALFORMED", services, f"{name} {issue}."))
    return problems + rule_problems(contract, environment, scopes)


def rule_problems(
    contract: dict[str, Any], environment: dict[str, str], scopes: set[str]
) -> list[Problem]:
    """Cross-variable rules, such as one timeout that must exceed another."""
    problems = []
    for rule in contract.get("rules", []):
        if rule.get("rule") != "duration_greater_than":
            continue
        spec = contract["variables"].get(rule["name"], {})
        if spec.get("scope") not in scopes:
            continue
        left = seconds(environment.get(rule["name"]) or rule["default"])
        right = seconds(environment.get(rule["other"]) or rule["other_default"])
        if left is not None and right is not None and left <= right:
            problems.append(
                Problem(
                    rule["name"],
                    spec["scope"],
                    "INCOMPATIBLE",
                    tuple(rule.get("services", ())),
                    f"{rule['name']} must be longer than {rule['other']}.",
                )
            )
    return problems


def build_environment(contract: dict[str, Any], environment: dict[str, str]) -> dict[str, str]:
    """The set, non-empty build variables to pass to the web build."""
    return {
        name: environment[name]
        for name, spec in sorted(contract["variables"].items())
        if spec["scope"] == "build" and environment.get(name, "").strip()
    }


def fingerprint(values: dict[str, str]) -> str:
    """SHA-256 over the build variables; they are public, compiled into the web bundle."""
    text = "".join(f"{name}={value}\n" for name, value in sorted(values.items()))
    return hashlib.sha256(text.encode()).hexdigest()


def main() -> None:
    """Check that the contract parses and matches .env.example (used by tests and CI)."""
    root = Path(__file__).resolve().parents[1]
    contract = load_contract((root / CONTRACT_PATH).read_text())
    problems = env_example_problems(contract, (root / ".env.example").read_text())
    for problem in problems:
        print(f"::error file={CONTRACT_PATH},line=1,title=Environment contract::{problem}")
    raise SystemExit(1 if problems else 0)


if __name__ == "__main__":
    main()
