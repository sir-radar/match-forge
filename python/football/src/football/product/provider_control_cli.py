"""Provider control commands for agents and release operations.

``provider-permission`` prints a provider's effective permission, its current decisions
and the ``control_seq`` a decision must name. ``provider-decision`` records one decision
through ``football.record_provider_decision()`` as origin OPERATION. It cannot reinstate:
it never carries an owner confirmation and refuses to change the cause of a key held
for integrity, which only the owner's reinstatement can lift.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

import psycopg

from football.product.provider_admission import (
    CAUSES,
    CHANNELS,
    INTENT_STATES,
    LEVELS,
    MODEL_INPUT_LEVELS,
    OPERATIONS,
    SCOPE_KINDS,
    TRUST_STATES,
    ProviderDecision,
    ProviderDecisionError,
    current_decisions,
    held_for_integrity,
    provider_permission,
    record_provider_decision,
)

PERMISSION_COMMAND = "provider-permission"
DECISION_COMMAND = "provider-decision"
COMMANDS = (PERMISSION_COMMAND, DECISION_COMMAND)


def _json_object(value: str) -> dict[str, Any]:
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as error:
        raise argparse.ArgumentTypeError(f"invalid JSON: {error}") from error
    if not isinstance(parsed, dict):
        raise argparse.ArgumentTypeError("expected a JSON object")
    return parsed


def add_provider_control_arguments(commands: Any) -> None:
    permission = commands.add_parser(PERMISSION_COMMAND)
    permission.add_argument("--provider", required=True)
    permission.add_argument("--operation", choices=OPERATIONS, default="FETCH")
    permission.add_argument("--channel", choices=CHANNELS)
    permission.add_argument("--scope", type=_json_object, default={})

    decision = commands.add_parser(DECISION_COMMAND)
    decision.add_argument("--provider", required=True)
    decision.add_argument("--kind", choices=("TRUST", "INTENT"), required=True)
    decision.add_argument("--state", choices=(*TRUST_STATES, *INTENT_STATES), required=True)
    decision.add_argument("--channel", choices=("ALL", *CHANNELS), default="ALL")
    decision.add_argument("--scope-kind", choices=SCOPE_KINDS, default="PROVIDER")
    decision.add_argument("--scope-value", default="*")
    decision.add_argument("--canonical-level", choices=LEVELS)
    decision.add_argument("--model-input-level", choices=MODEL_INPUT_LEVELS)
    decision.add_argument("--approved-revision")
    decision.add_argument(
        "--assessment-id", help="the completed assessment that admits a new provider"
    )
    decision.add_argument("--cause", choices=CAUSES, required=True)
    decision.add_argument("--actor", required=True, help="agent:<name> or operation:<id>")
    decision.add_argument("--reason", required=True)
    decision.add_argument("--evidence", type=_json_object, required=True)
    decision.add_argument("--expected-control-seq", type=int, required=True)


def run_provider_control(args: argparse.Namespace) -> int:
    if args.command == PERMISSION_COMMAND:
        return _run_permission(args)
    return _run_decision(args)


def _run_permission(args: argparse.Namespace) -> int:
    with psycopg.connect(args.database_url) as connection:
        connection.read_only = True
        connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        with connection.transaction():
            permission = provider_permission(
                connection,
                args.provider,
                args.operation,
                channel=args.channel,
                scope=args.scope,
            )
            decisions = current_decisions(connection, args.provider)
    result = permission.as_dict() | {"decisions": decisions}
    print(json.dumps(result, sort_keys=True, default=str))
    return 0


def _run_decision(args: argparse.Namespace) -> int:
    decision = ProviderDecision(
        provider_code=args.provider,
        kind=args.kind,
        state=args.state,
        cause=args.cause,
        actor=args.actor,
        reason=args.reason,
        evidence=args.evidence,
        expected_control_seq=args.expected_control_seq,
        channel=args.channel,
        scope_kind=args.scope_kind,
        scope_value=args.scope_value,
        canonical_level=args.canonical_level,
        model_input_level=args.model_input_level,
        approved_revision=args.approved_revision,
        assessment_id=args.assessment_id,
    )
    try:
        decision.validate()
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    with psycopg.connect(args.database_url) as connection:
        if held_for_integrity(connection, decision) and decision.cause != "INTEGRITY":
            print(
                "error: this key is held for integrity; only the owner's reinstatement can "
                "lift it, and this command cannot reinstate",
                file=sys.stderr,
            )
            return 2
        try:
            recorded = record_provider_decision(connection, decision)
        except ProviderDecisionError as error:
            print(f"error: {error}", file=sys.stderr)
            return 3 if error.stale else 2
    print(
        json.dumps(
            {
                "decision_id": recorded.decision_id,
                "control_seq": recorded.control_seq,
                "effective_after": recorded.effective_after,
            },
            sort_keys=True,
        )
    )
    return 0
