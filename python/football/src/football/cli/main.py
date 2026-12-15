from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO
from uuid import UUID

import psycopg
from psycopg import Connection

from football.cli.application import FootballApplication
from football.datasets import DatasetPublicationError
from football.forecasting.corner_labels import CornerLabelError
from football.forecasting.evidence import Sprint2EvidenceProvenanceV1
from football.forecasting.kickoff import KickoffClaimError
from football.forecasting.lifecycle import LifecycleClaimError
from football.forecasting.multimodel_cli import add_multimodel_commands, run_multimodel_command
from football.ingestion import CanonicalIngestionError, SourceIntegrityError
from football.integrity import IntegrityArtifactKind
from football.providers import (
    FootballDataProvider,
    ProviderCapabilityError,
    ProviderCapabilityRegistryV1,
    ProviderFetchError,
    ProviderSyncPolicyRegistryV1,
    StatsBombOpenDataAdapter,
)
from football.reports import IngestionReportError
from football.validation import DatasetValidationError

DEFAULT_DATA_ROOT = Path(".local/football-data")
DEFAULT_SPRINT2_REPORT_ROOT = Path(".local/reports/sprint2")
_PACKAGED_QUALITY_POLICY = (
    Path(__file__).resolve().parents[1] / "validation/statsbomb-quality-policy-v1.json"
)
_REPOSITORY_QUALITY_POLICY = (
    Path(__file__).resolve().parents[5] / "schemas/quality/statsbomb-quality-policy-v1.json"
)
DEFAULT_QUALITY_POLICY = (
    _PACKAGED_QUALITY_POLICY if _PACKAGED_QUALITY_POLICY.is_file() else _REPOSITORY_QUALITY_POLICY
)

ConnectionFactory = Callable[[str], AbstractContextManager[Connection[Any]]]
ProviderFactory = Callable[[str], FootballDataProvider]


def _statsbomb_provider(source_git_sha: str) -> FootballDataProvider:
    return StatsBombOpenDataAdapter(source_git_sha=source_git_sha)


def positive_identifier(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("identifier must be a positive integer") from error
    if parsed <= 0 or str(parsed) != value:
        raise argparse.ArgumentTypeError("identifier must be a positive integer")
    return parsed


def observed_at(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("as-of must be an ISO-8601 timestamp") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise argparse.ArgumentTypeError("as-of must include a timezone")
    return parsed


def immutable_identifier(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("identifier must be a UUID") from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="football", description="Football data pipeline")
    parser.add_argument("--database-url", help="PostgreSQL connection URL")
    parser.add_argument("--data-root", type=Path, help="immutable data root")
    parser.add_argument("--report-root", type=Path, help="Sprint 2 evaluation report root")
    parser.add_argument("--source-git-sha", help="pinned StatsBomb Open Data Git SHA")
    parser.add_argument("--quality-policy", type=Path, help="quality policy JSON path")
    parser.add_argument("--code-commit-sha", help="code Git SHA for evaluation artifacts")
    parser.add_argument(
        "--dependency-lock-sha256", help="dependency lock SHA-256 for evaluation artifacts"
    )
    parser.add_argument(
        "--authoritative-worktree-clean",
        action="store_true",
        help="record the caller's enforced clean-worktree precondition",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    ingest = commands.add_parser("ingest", help="acquire and ingest provider data")
    ingest_scopes = ingest.add_subparsers(dest="scope", required=True)
    ingest_scopes.add_parser("competitions", help="ingest competition and season catalog")
    ingest_season = ingest_scopes.add_parser("season", help="ingest one complete season")
    ingest_season.add_argument("season_id", type=positive_identifier)
    ingest_season.add_argument(
        "--competition-id",
        type=positive_identifier,
        help="provider competition ID; required when season ID is ambiguous or absent from catalog",
    )

    validate = commands.add_parser("validate", help="validate published datasets")
    validate_scopes = validate.add_subparsers(dest="scope", required=True)
    validate_season = validate_scopes.add_parser("season", help="validate latest season dataset")
    validate_season.add_argument("season_id", type=positive_identifier)
    validate_season.add_argument(
        "--competition-id",
        type=positive_identifier,
        help="provider competition ID; required when season ID is ambiguous",
    )

    resolve = commands.add_parser("resolve", help="publish governed source-fact resolutions")
    resolve_scopes = resolve.add_subparsers(dest="scope", required=True)
    resolve_scopes.add_parser(
        "sprint2-lifecycle",
        help="publish completed lifecycle claims for the approved Sprint 2 corpus",
    )
    lifecycle = resolve_scopes.add_parser(
        "lifecycle",
        help="publish completed lifecycle claims for one explicit StatsBomb dataset",
    )
    lifecycle.add_argument("--dataset-version", required=True, type=immutable_identifier)
    lifecycle.add_argument("--source-snapshot", required=True, type=immutable_identifier)
    kickoff = resolve_scopes.add_parser(
        "kickoff",
        help="publish UTC kickoff claims for one explicit StatsBomb dataset",
    )
    kickoff.add_argument("--dataset-version", required=True, type=immutable_identifier)
    kickoff.add_argument("--source-snapshot", required=True, type=immutable_identifier)
    corners = resolve_scopes.add_parser(
        "corners",
        help="publish corner outcome labels for one explicit StatsBomb dataset",
    )
    corners.add_argument("--dataset-version", required=True, type=immutable_identifier)
    corners.add_argument("--source-snapshot", required=True, type=immutable_identifier)
    resolve_scopes.add_parser(
        "sprint2-kickoffs",
        help="publish UTC kickoff claims for the approved Sprint 2 corpus",
    )
    resolve_scopes.add_parser(
        "sprint2-corners",
        help="publish corner outcome labels for the approved Sprint 2 corpus",
    )

    evaluate = commands.add_parser("evaluate", help="run phase-gated historical evaluation")
    evaluate_scopes = evaluate.add_subparsers(dest="scope", required=True)
    evaluate_scopes.add_parser("sprint2", help="run the authoritative Sprint 2 baseline gate")

    provider = commands.add_parser("provider", help="inspect provider operations")
    provider_scopes = provider.add_subparsers(dest="scope", required=True)
    provider_status = provider_scopes.add_parser(
        "status", help="show provider status or capabilities"
    )
    provider_status.add_argument("--provider-id", help="show one registered provider")
    provider_status.add_argument(
        "--resource-key", help="provider resource key for lifecycle status"
    )
    provider_status.add_argument("--scope-key", help="provider lifecycle scope key")
    provider_status.add_argument("--as-of", type=observed_at, help="timezone-aware status clock")
    provider_status.add_argument(
        "--provider-sync-policy-config",
        type=Path,
        help="configured ProviderSyncPolicyRegistryV1 JSON path",
    )

    integrity = commands.add_parser("integrity", help="verify registered immutable bytes")
    integrity_scopes = integrity.add_subparsers(dest="scope", required=True)
    for scope in ("raw", "dataset", "model"):
        check = integrity_scopes.add_parser(scope, help=f"verify one registered {scope}")
        check.add_argument("artifact_id", type=immutable_identifier)
    integrity_scopes.add_parser(
        "hard-gate", help="verify production forecast and evaluation hard-gate scope"
    )

    retire = commands.add_parser("retire", help="record governed immutable-artifact retirement")
    retire_scopes = retire.add_subparsers(dest="scope", required=True)
    retire_test = retire_scopes.add_parser(
        "approved-test-forecast-lineage",
        help="exclude the approved synthetic forecast rows from hard-gate scope",
    )
    retire_test.add_argument("--evidence-reference", required=True)
    retire_evaluation = retire_scopes.add_parser(
        "approved-test-evaluation-lineage",
        help="exclude the approved synthetic evaluation rows from hard-gate scope",
    )
    retire_evaluation.add_argument("--evidence-reference", required=True)
    recover_markets = commands.add_parser(
        "recover-external-markets",
        help="idempotently recover historical external prediction markets",
    )
    recover_markets.add_argument("--source", dest="source_code", default=None)
    recover_markets.add_argument("--apply", action="store_true")
    recover_markets.add_argument("--batch-size", type=int, default=256)
    add_multimodel_commands(commands)
    return parser


def run(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    connection_factory: ConnectionFactory = psycopg.connect,
    provider_factory: ProviderFactory = _statsbomb_provider,
) -> int:
    environment = os.environ if environ is None else environ
    output = sys.stdout if stdout is None else stdout
    errors = sys.stderr if stderr is None else stderr
    args = build_parser().parse_args(argv)
    if args.command in {"models", "benchmarks"}:
        return run_multimodel_command(args, environment, output, errors)
    database_url = (
        args.database_url
        or environment.get("FOOTBALL_DATABASE_URL")
        or environment.get("DATABASE_URL")
    )
    data_root = args.data_root or Path(
        environment.get("FOOTBALL_DATA_ROOT", str(DEFAULT_DATA_ROOT))
    )
    report_root = args.report_root or Path(
        environment.get("FOOTBALL_SPRINT2_REPORT_ROOT", str(DEFAULT_SPRINT2_REPORT_ROOT))
    )
    quality_policy = args.quality_policy or Path(
        environment.get("FOOTBALL_QUALITY_POLICY", str(DEFAULT_QUALITY_POLICY))
    )
    source_git_sha = args.source_git_sha or environment.get("FOOTBALL_STATSBOMB_GIT_SHA")
    code_commit_sha = args.code_commit_sha or environment.get("FOOTBALL_CODE_COMMIT_SHA")
    dependency_lock_sha256 = args.dependency_lock_sha256 or environment.get(
        "FOOTBALL_DEPENDENCY_LOCK_SHA256"
    )
    if args.command == "ingest" and not source_git_sha:
        print(
            "error: source Git SHA is required; set FOOTBALL_STATSBOMB_GIT_SHA or --source-git-sha",
            file=errors,
        )
        return 2
    needs_quality_policy = _needs_quality_policy(args.command, args.scope)
    if needs_quality_policy and not quality_policy.is_file():
        print(
            "error: quality policy does not exist; set FOOTBALL_QUALITY_POLICY or --quality-policy",
            file=errors,
        )
        return 2
    provider_status_result = _provider_status_preflight(args, output, errors)
    if provider_status_result is not None:
        return provider_status_result
    try:
        return _run_database_command(
            args,
            database_url,
            data_root,
            quality_policy,
            report_root,
            source_git_sha,
            code_commit_sha,
            dependency_lock_sha256,
            output,
            errors,
            connection_factory,
            provider_factory,
        )
    except ValueError as error:
        print(f"error: {error}", file=errors)
        return 2
    except (ProviderFetchError, SourceIntegrityError) as error:
        print(f"error: {error}", file=errors)
        return 3
    except (
        CanonicalIngestionError,
        CornerLabelError,
        DatasetPublicationError,
        DatasetValidationError,
        IngestionReportError,
        KickoffClaimError,
        LifecycleClaimError,
    ) as error:
        print(f"error: {error}", file=errors)
        return 4
    except OSError as error:
        path = error.filename or "configured path"
        print(f"error: filesystem operation failed: {path}", file=errors)
        return 4
    except psycopg.Error:
        print("error: database operation failed", file=errors)
        return 4


def _run_database_command(
    args: argparse.Namespace,
    database_url: str | None,
    data_root: Path,
    quality_policy: Path,
    report_root: Path,
    source_git_sha: str | None,
    code_commit_sha: str | None,
    dependency_lock_sha256: str | None,
    output: TextIO,
    errors: TextIO,
    connection_factory: ConnectionFactory,
    provider_factory: ProviderFactory,
) -> int:
    if not database_url:
        print("error: DATABASE_URL is required", file=errors)
        return 2
    provider = (
        provider_factory(source_git_sha) if args.command == "ingest" and source_git_sha else None
    )
    with connection_factory(database_url) as connection:
        if args.command == "evaluate":
            connection.autocommit = True
        evaluation_provenance = (
            Sprint2EvidenceProvenanceV1(
                code_commit_sha,
                dependency_lock_sha256,
                args.authoritative_worktree_clean,
            )
            if code_commit_sha and dependency_lock_sha256
            else None
        )
        provider_sync_policies = (
            ProviderSyncPolicyRegistryV1.from_path(args.provider_sync_policy_config)
            if args.command == "provider" and args.scope == "status"
            else None
        )
        application = FootballApplication(
            connection,
            data_root,
            provider,
            quality_policy,
            report_root,
            evaluation_provenance,
            provider_sync_policies,
        )
        if args.command == "recover-external-markets":
            from football.product.external_prediction_market_recovery import (
                recover_historical_external_markets,
            )

            report = recover_historical_external_markets(
                connection,
                source_code=args.source_code,
                dry_run=not args.apply,
                batch_size=args.batch_size,
            )
            print(json.dumps(report.to_dict(), sort_keys=True), file=output)
            return 0
        return _execute(application, args, output, errors, code_commit_sha)


def main() -> int:
    return run()


def _needs_quality_policy(command: str, scope: str) -> bool:
    return command in ("validate", "evaluate") or (command == "ingest" and scope == "season")


def _provider_status_requested(args: argparse.Namespace) -> bool:
    return any(
        (
            args.resource_key,
            args.scope_key,
            args.as_of,
            args.provider_sync_policy_config,
        )
    )


def _provider_status_preflight(
    args: argparse.Namespace, output: TextIO, errors: TextIO
) -> int | None:
    if args.command != "provider" or args.scope != "status":
        return None
    if _provider_status_requested(args):
        if all(
            (
                args.provider_id,
                args.resource_key,
                args.scope_key,
                args.as_of,
                args.provider_sync_policy_config,
            )
        ):
            return None
        print(
            "error: provider status requires --provider-id, --resource-key, --scope-key, "
            "--as-of, and --provider-sync-policy-config",
            file=errors,
        )
        return 2
    try:
        capabilities = ProviderCapabilityRegistryV1((StatsBombOpenDataAdapter.capability,))
        selected = (capabilities.get(args.provider_id),) if args.provider_id else capabilities.all()
    except ProviderCapabilityError as error:
        print(f"error: {error}", file=errors)
        return 2
    print(
        json.dumps([capability.to_dict() for capability in selected], sort_keys=True), file=output
    )
    return 0


def _execute(
    application: FootballApplication,
    args: argparse.Namespace,
    output: TextIO,
    errors: TextIO,
    code_commit_sha: str | None,
) -> int:
    if args.command == "integrity":
        return _execute_integrity(application, args, output)
    if args.command == "retire":
        return _execute_retirement(application, args, output, errors, code_commit_sha)
    if args.command == "provider" and args.scope == "status":
        status = application.provider_status(
            args.provider_id,
            args.resource_key,
            args.scope_key,
            args.as_of,
        )
        print(json.dumps(status.to_dict(), sort_keys=True), file=output)
        return 0
    if args.command == "ingest" and args.scope == "competitions":
        competition_result = application.ingest_competitions()
        print(
            "ingested competitions: "
            f"source_snapshot_id={competition_result.source_snapshot_id} "
            f"competitions={competition_result.competitions} "
            f"seasons={competition_result.seasons} "
            f"report_json={competition_result.report_json_path} "
            f"report_markdown={competition_result.report_markdown_path}",
            file=output,
        )
        return 0
    if args.command == "ingest":
        season_result = application.ingest_season(args.season_id, args.competition_id)
        print(
            f"ingested season {season_result.season_id}: "
            f"competition_id={season_result.competition_id} "
            f"matches={season_result.matches} events={season_result.events} "
            f"source_snapshot_id={season_result.source_snapshot_id} "
            f"dataset_version_id={season_result.dataset_version_id or 'none'} "
            f"validation_status={season_result.validation_status or 'not_applicable'} "
            f"findings={season_result.findings} report_json={season_result.report_json_path} "
            f"report_markdown={season_result.report_markdown_path}",
            file=output,
        )
        return {"quarantined": 5, "failed": 6}.get(season_result.validation_status or "", 0)
    if args.command == "evaluate":
        evaluation = application.evaluate_sprint2()
        print(
            f"Sprint 2 evaluation: status={evaluation.status} stage={evaluation.stage} "
            f"evaluation_run_id={evaluation.evaluation_run_id} "
            f"report_json={evaluation.json_path} "
            f"report_markdown={evaluation.markdown_path}",
            file=output,
        )
        return 0 if evaluation.status in ("PASS", "PASS_WITH_WARNINGS") else 7
    if args.command == "resolve":
        return _execute_resolution(application, args, output)
    validation_result = application.validate_season(args.season_id, args.competition_id)
    print(
        f"validated season {validation_result.season_id}: "
        f"dataset_version_id={validation_result.dataset_version_id} "
        f"validation_run_id={validation_result.validation_run_id} "
        f"status={validation_result.status} findings={validation_result.findings}",
        file=output,
    )
    return {"quarantined": 5, "failed": 6}.get(validation_result.status, 0)


def _execute_resolution(
    application: FootballApplication, args: argparse.Namespace, output: TextIO
) -> int:
    if args.scope == "lifecycle":
        resolution = application.resolve_lifecycle(args.dataset_version, args.source_snapshot)
        print(
            "resolved lifecycle: "
            f"status={resolution.status} claims={resolution.claims} "
            f"dataset_version_id={resolution.dataset_version_id} "
            f"validation_run_id={resolution.validation_run_id}",
            file=output,
        )
        return 0
    if args.scope == "kickoff":
        kickoff_resolution = application.resolve_kickoffs(
            args.dataset_version, args.source_snapshot
        )
        print(
            "resolved kickoffs: "
            f"status={kickoff_resolution.status} claims={kickoff_resolution.claims} "
            f"chronological_batches={kickoff_resolution.chronological_batches}",
            file=output,
        )
        return 0
    if args.scope == "corners":
        corner_resolution = application.resolve_corners(args.dataset_version, args.source_snapshot)
        print(
            "resolved corners: "
            f"status={corner_resolution.status} labels={corner_resolution.labels} "
            f"corner_events={corner_resolution.corner_events} "
            f"dataset_version_id={corner_resolution.dataset_version_id}",
            file=output,
        )
        return 0
    if args.scope == "sprint2-lifecycle":
        resolution = application.resolve_sprint2_lifecycle()
        print(
            "resolved Sprint 2 lifecycle: "
            f"status={resolution.status} claims={resolution.claims} "
            f"dataset_version_id={resolution.dataset_version_id} "
            f"validation_run_id={resolution.validation_run_id}",
            file=output,
        )
        return 0
    if args.scope == "sprint2-kickoffs":
        kickoffs = application.resolve_sprint2_kickoffs()
        print(
            "resolved Sprint 2 kickoffs: "
            f"status={kickoffs.status} claims={kickoffs.claims} "
            f"chronological_batches={kickoffs.chronological_batches}",
            file=output,
        )
        return 0
    corners = application.resolve_sprint2_corners()
    print(
        "resolved Sprint 2 corners: "
        f"status={corners.status} labels={corners.labels} "
        f"corner_events={corners.corner_events} "
        f"dataset_version_id={corners.dataset_version_id}",
        file=output,
    )
    return 0


def _execute_integrity(
    application: FootballApplication, args: argparse.Namespace, output: TextIO
) -> int:
    if args.scope == "hard-gate":
        hard_gate = application.verify_forecast_evaluation_hard_gate()
        print(json.dumps(hard_gate.to_dict(), sort_keys=True), file=output)
        return 0 if hard_gate.status == "PASS" else 4
    integrity_kinds: dict[str, IntegrityArtifactKind] = {
        "raw": "RAW_RESOURCE",
        "dataset": "DATASET",
        "model": "MODEL_ARTIFACT",
    }
    result = application.verify_integrity(integrity_kinds[args.scope], args.artifact_id)
    print(json.dumps(result.to_dict(), sort_keys=True), file=output)
    return 0 if result.status == "PASS" else 4


def _execute_retirement(
    application: FootballApplication,
    args: argparse.Namespace,
    output: TextIO,
    errors: TextIO,
    code_commit_sha: str | None,
) -> int:
    if not code_commit_sha:
        print(
            "error: code Git SHA is required; set FOOTBALL_CODE_COMMIT_SHA or --code-commit-sha",
            file=errors,
        )
        return 2
    retire = (
        application.retire_approved_synthetic_forecasts
        if args.scope == "approved-test-forecast-lineage"
        else application.retire_approved_synthetic_evaluations
    )
    events = retire(
        evidence_reference=args.evidence_reference,
        recorded_at=datetime.now(UTC),
        code_commit_sha=code_commit_sha,
    )
    print(
        json.dumps(
            {"events": [event.event.to_dict() | {"status": event.status} for event in events]},
            sort_keys=True,
        ),
        file=output,
    )
    return 0
