"""Operator CLI for MVP synchronization and external-source status."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg

from football.product.api_football import (
    ApiFootballClient,
    ApiFootballError,
    PostgresApiFootballBudget,
)
from football.product.btfscores_sync import (
    VALID_SYNC_MODES as BTFSCORES_SYNC_MODES,
)
from football.product.btfscores_sync import (
    recover_btfscores_results,
    sync_btfscores,
    sync_btfscores_live,
)
from football.product.competition_discovery import add_discovery_arguments, run_discovery
from football.product.competition_geography import refresh_competition_geography
from football.product.competition_identity_aliases import refresh_identity_aliases
from football.product.context_sync import ContextSyncConfig
from football.product.development_provider_preview import development_provider_preview
from football.product.domain import MODEL_ARTIFACT_PATH
from football.product.external_prediction_recovery import (
    SettlementScope,
    reconcile_external_predictions,
)
from football.product.external_prediction_sources import SourceCollection
from football.product.external_predictions import import_predictions, parse_import
from football.product.external_source_collection import CollectionAttempt, collect_registry
from football.product.external_source_collection import attempted as _collection_attempted
from football.product.fixture_same_event import add_same_event_arguments, run_same_event
from football.product.football_data_org import FootballDataOrgClient, FootballDataOrgError
from football.product.football_data_uk import run_backfill as run_football_data_uk_backfill
from football.product.full_sync import (
    FullSyncPipeline,
    FullSyncStep,
    LaneGate,
    StepResult,
    last_successes,
    previous_pipeline,
    resource_pressure,
)
from football.product.history_coverage import history_coverage
from football.product.history_requests import HistoryDeferred, HistoryRequestBudget
from football.product.identity_admission import RetainedEvidenceChanged
from football.product.identity_backlog import add_backlog_arguments, run_backlog
from football.product.mapping_convergence import converge_all_providers
from football.product.openfootball import run_backfill as run_openfootball_backfill
from football.product.operational_provider_sync import OperationalProviderSync
from football.product.provider_admission import (
    PROVIDER_NOT_PERMITTED,
    ProviderSuspendedError,
    require_provider_permission,
    suspended_skip,
)
from football.product.provider_control_cli import COMMANDS as PROVIDER_CONTROL_COMMANDS
from football.product.provider_control_cli import (
    add_provider_control_arguments,
    run_provider_control,
)
from football.product.provider_history_scopes import discover_fotmob, discover_pitchapi, run_scopes
from football.product.result_recovery import (
    RecoveryRequest,
    recover_api_football_results,
    recover_provider_results,
    summarize_recovery,
)
from football.product.result_recovery_audit import add_audit_arguments, run_audit
from football.product.schedule_corroboration import repair_retained_mappings
from football.product.score_refresh import matchday_window, refresh_summary, run_concurrently
from football.product.soccervital_sync import (
    VALID_SYNC_MODES as SOCCERVITAL_SYNC_MODES,
)
from football.product.soccervital_sync import (
    recover_soccervital_results,
    run_post_match,
    run_soccervital_live,
    sync_soccervital,
)
from football.product.soccerway_live import DEFAULT_RUN_SECONDS as DEFAULT_LIVE_SECONDS
from football.product.soccerway_live import LIVE_MODES, run_soccerway_live
from football.product.soccerway_live import MAX_RUN_SECONDS as MAX_LIVE_SECONDS
from football.product.soccerway_recovery import (
    BACKFILL_REQUESTS_PER_HOUR,
    BACKFILL_SECONDS,
    acquire_soccerway_fixtures,
    acquisition_days,
    backfill_soccerway_history,
    recover_soccerway_results,
    refresh_soccerway_catalog,
)
from football.product.sync_progress import (
    ProgressReporter,
    merge_run_summary,
    sync_run_progress,
)
from football.product.team_merge import (
    add_apply_arguments,
    add_census_arguments,
    add_preview_arguments,
    add_reverse_arguments,
    run_apply,
    run_census,
    run_preview,
    run_reverse,
)
from football.product.team_reconciliation import (
    add_activation_arguments,
    add_worker_arguments,
    run_activation,
    run_worker,
)
from football.providers.base import ProviderFetchError, UrllibHttpTransport
from football.providers.fotmob import FotmobClient, normalize_daily_matches
from football.providers.pitchapi import (
    PitchApiClient,
    UrllibPitchApiTransport,
    normalize_pitchapi_matches,
)
from football.providers.soccervital import SoccervitalClient
from football.providers.soccerway import DAY_WINDOW as SOCCERWAY_DAY_WINDOW
from football.providers.soccerway import SoccerwayClient
from football.providers.sources.soccerway import SoccerwaySource
from football.rivalries.maintenance import MaintenanceRequest, run_maintenance
from football.rivalries.registry import DEFAULT_REGISTRY_PATH, RegistryError
from football.work.metrics import render_metrics

if TYPE_CHECKING:
    from football.product.sync import HistoryWorkerFactory, ProductSync


def _product_sync() -> type[ProductSync]:
    """ProductSync loads the forecasting stack (SciPy); import it only when used, so
    light commands such as a score refresh start quickly."""
    from football.product.sync import ProductSync

    return ProductSync


_DATA_OPERATION_ERRORS = (
    RetainedEvidenceChanged,
    ApiFootballError,
    FootballDataOrgError,
    psycopg.Error,
    OSError,
    subprocess.SubprocessError,
    urllib.error.URLError,
    ValueError,
    ProviderFetchError,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="matchforge-product")
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL"),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    sync = commands.add_parser("sync", aliases=["mvp-sync"])
    sync.add_argument("--date", type=date.fromisoformat, default=_lagos_today())
    sync.add_argument("--from-date", type=date.fromisoformat)
    sync.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    for name in ("backfill-openfootball", "backfill-football-data-uk", "backfill-history"):
        backfill = commands.add_parser(name)
        backfill.add_argument("--season")
        backfill.add_argument("--competition")
        backfill.add_argument("--country")
        backfill.add_argument("--all", action="store_true")
        backfill.add_argument("--refresh", action="store_true")
        backfill.add_argument("--provider-scope-budget", type=int, default=8)
        backfill.add_argument("--provider-discovery-budget", type=int, default=8)
        backfill.add_argument(
            "--provider-only",
            choices=("fotmob", "pitchapi", "soccerway", "openfootball", "football_data_uk"),
        )
        if name == "backfill-history":
            backfill.add_argument("--scheduled", action="store_true")
        backfill.add_argument(
            "--data-root",
            type=Path,
            default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
        )
    duplicates = commands.add_parser(
        "resolve-duplicates", help="Fixtures Resolve Duplicates for one local matchday"
    )
    duplicates.add_argument("--matchday", type=date.fromisoformat, required=True)
    duplicates.add_argument("--timezone", default="UTC", help="time zone of --matchday")
    duplicates.add_argument(
        "--competition-id",
        type=UUID,
        help="canonical or member competition UUID to scope duplicate resolution",
    )
    duplicates.add_argument(
        "--to-date",
        type=date.fromisoformat,
        help="historical sweep: every UTC day from --matchday to this day that holds a "
        "candidate duplicate, one committed day at a time (rerun resumes)",
    )
    duplicates.add_argument(
        "--governed-deletion-minutes",
        type=int,
        help="then run governed duplicate deletion (#883) for at most this many minutes",
    )
    duplicates.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    date_correction = commands.add_parser(
        "correct-fixture-dates", help="Fixtures Correct Fixture Dates for one local matchday"
    )
    date_correction.add_argument("--matchday", type=date.fromisoformat, required=True)
    date_correction.add_argument("--timezone", default="UTC", help="time zone of --matchday")
    date_correction.add_argument(
        "--competition-id",
        type=UUID,
        help="canonical or member competition UUID to scope fixture date correction",
    )
    date_correction.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would change without modifying fixtures",
    )
    date_correction.add_argument(
        "--no-provider-query",
        action="store_true",
        help="evaluate stored database evidence only without querying external providers",
    )
    date_correction.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    global_recon = commands.add_parser(
        "global-reconciliation",
        help="Checkpointed global fixture date correction and duplicate reconciliation",
    )
    global_recon.add_argument("--dry-run", action="store_true")
    global_recon.add_argument("--verify", action="store_true")
    global_recon.add_argument("--batch-days", type=int, default=10)
    global_recon.add_argument("--lookback-days", type=int, default=30)
    global_recon.add_argument("--lookahead-days", type=int, default=14)
    global_recon.add_argument("--checkpoint", type=Path)
    integrity_sweep = commands.add_parser(
        "remediate-matchday-integrity",
        help="Bounded system-wide remediation of reassigned orphans and retained observations",
    )
    integrity_sweep.add_argument(
        "--limit",
        type=int,
        default=500,
        help="maximum fixtures per bounded pass (default: 500)",
    )
    integrity_sweep.add_argument(
        "--dry-run",
        action="store_true",
        help="report eligible cases without modifying fixtures",
    )
    duplicate_submit = commands.add_parser(
        "duplicate-submit", help="Execute a queued Mark as Duplicate submit or reverse operation"
    )
    duplicate_submit.add_argument(
        "--operation",
        choices=("duplicate_submit", "duplicate_reverse"),
        required=True,
    )
    duplicate_submit.add_argument("--actor", required=True)
    duplicate_submit.add_argument("--payload", required=True)
    deletion = commands.add_parser(
        "fixture-deletion", help="governed physical deletion of consolidated duplicates (#883)"
    )
    deletion.add_argument("--prepare", action="store_true", help="build, back up and rehearse")
    deletion.add_argument("--execute", metavar="MANIFEST_SHA256", help="run an authorized manifest")
    deletion.add_argument(
        "--cycle",
        action="store_true",
        help="prepare and execute under the standing authorization until no safe progress",
    )
    deletion.add_argument("--rounds", type=int, default=5, help="at most this many manifests")
    deletion.add_argument("--budget-minutes", type=int, help="stop starting manifests after this")
    deletion.add_argument("--limit", type=int, help="at most this many fixtures in the manifest")
    deletion.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    recovery = commands.add_parser("recover-results")
    recovery.add_argument("--date", type=date.fromisoformat)
    recovery.add_argument("--fixture-id", type=UUID)
    recovery.add_argument(
        "--fixture-ids",
        default=None,
        help="comma-separated awaiting-result fixture UUIDs for score refresh",
    )
    recovery.add_argument(
        "--matchday",
        type=date.fromisoformat,
        help="score refresh: recover missing results of this local day only",
    )
    recovery.add_argument("--timezone", default="UTC", help="time zone of --matchday")
    recovery.add_argument(
        "--competition-id",
        type=UUID,
        help="canonical or member competition UUID to scope score refresh",
    )
    recovery.add_argument("--limit", type=int, default=8, help="maximum UTC dates per provider")
    recovery.add_argument(
        "--soccerway-route",
        action="append",
        default=[],
        help="read this Soccerway results route now, e.g. england/premier-league-2015-2016",
    )
    recovery.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    soccerway_backfill = commands.add_parser(
        "soccerway-backfill",
        help="continuous Soccerway historical backfill and mapping repair, apart from recovery",
    )
    soccerway_backfill.add_argument(
        "--requests-per-hour",
        type=int,
        default=int(
            os.environ.get(
                "MATCHFORGE_SOCCERWAY_BACKFILL_REQUESTS_PER_HOUR", str(BACKFILL_REQUESTS_PER_HOUR)
            )
        ),
        help="request ceiling; pacing adapts below it to throttling and slow pages",
    )
    soccerway_backfill.add_argument(
        "--seconds",
        type=float,
        default=float(
            os.environ.get("MATCHFORGE_SOCCERWAY_BACKFILL_SECONDS", str(BACKFILL_SECONDS))
        ),
        help="longest run; it ends earlier once nothing is due",
    )
    soccerway_backfill.add_argument(
        "--max-requests", type=int, default=None, help="stop after this many requests"
    )
    soccerway_live = commands.add_parser(
        "soccerway-live",
        help="one supervised Soccerway live session, a primary provider beside FotMob",
    )
    soccerway_live.add_argument(
        "--mode",
        choices=LIVE_MODES,
        default=os.environ.get("MATCHFORGE_SOCCERWAY_LIVE_MODE", "primary"),
    )
    soccerway_live.add_argument(
        "--seconds",
        type=float,
        default=float(
            os.environ.get("MATCHFORGE_SOCCERWAY_LIVE_SECONDS", str(DEFAULT_LIVE_SECONDS))
        ),
        help="longest session; it ends earlier when no fixture needs Soccerway",
    )
    soccerway_fixtures = commands.add_parser(
        "soccerway-fixtures",
        help="current, upcoming or selected-date Soccerway fixtures on their own lane",
    )
    soccerway_fixtures.add_argument(
        "--incremental",
        action="store_true",
        help="acquire yesterday, today and tomorrow only for routine fast ticks",
    )
    soccerway_backfill.add_argument("--full-history", action="store_true")
    soccerway_backfill.add_argument(
        "--manual",
        action="store_true",
        help="explicitly authorize a manual Soccerway historical backfill",
    )
    soccerway_backfill.add_argument(
        "--yield-to-manual", action="store_true", help=argparse.SUPPRESS
    )
    for soccerway_parser in (soccerway_backfill, soccerway_live, soccerway_fixtures):
        soccerway_parser.add_argument(
            "--date", type=date.fromisoformat, help="Last fixture date (UTC)"
        )
        soccerway_parser.add_argument(
            "--from-date", type=date.fromisoformat, help="First fixture date (UTC)"
        )
        soccerway_parser.add_argument(
            "--data-root",
            type=Path,
            default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
        )
    soccervital_sync = commands.add_parser(
        "soccervital-sync",
        help="SoccerVital fixtures, results, and timed-event synchronization",
    )
    soccervital_sync.add_argument("--from-date", type=date.fromisoformat)
    soccervital_sync.add_argument("--date", type=date.fromisoformat)
    soccervital_sync.add_argument("--mode", choices=SOCCERVITAL_SYNC_MODES, default="all")
    soccervital_sync.add_argument("--details-limit", type=int, default=10)
    soccervital_sync.add_argument("--live-details-limit", type=int, default=10)
    soccervital_sync.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    soccervital_live = commands.add_parser(
        "soccervital-live",
        help="SoccerVital live score and timed-event polling",
    )
    soccervital_live.add_argument("--live-details-limit", type=int, default=10)
    soccervital_live.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    repair_sv = commands.add_parser(
        "repair-soccervital-events",
        help="Temporary governed repair for SoccerVital event associations and penalty flags",
    )
    repair_sv.add_argument(
        "--apply",
        action="store_true",
        help="Apply one bounded repair batch (default is read-only dry-run)",
    )
    repair_sv.add_argument("--batch-size", type=int, default=25)
    repair_sv.add_argument(
        "--scope",
        choices=("all", "associations", "penalties"),
        default="all",
    )
    btfscores_sync = commands.add_parser(
        "btfscores-sync",
        help="BTFScores fixtures, results, and match-detail synchronization",
    )
    btfscores_sync.add_argument("--from-date", type=date.fromisoformat)
    btfscores_sync.add_argument("--date", type=date.fromisoformat)
    btfscores_sync.add_argument("--mode", choices=BTFSCORES_SYNC_MODES, default="all")
    btfscores_sync.add_argument("--details-limit", type=int, default=10)
    btfscores_sync.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    btfscores_live = commands.add_parser(
        "btfscores-live",
        help="BTFScores live score delta polling",
    )
    btfscores_live.add_argument("--max-polls", type=int, default=1)
    btfscores_live.add_argument("--details-limit", type=int, default=5)
    btfscores_live.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    rivalries = commands.add_parser(
        "rivalry-maintenance",
        help="import the rivalry registry, refresh team bindings and discover candidates",
    )
    rivalries.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY_PATH)
    rivalries.add_argument("--discover", action=argparse.BooleanOptionalAction, default=None)
    rivalries.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    statistics = commands.add_parser(
        "recover-statistics",
        help="one bounded historical count-statistics recovery step (V3 R09_STATS)",
    )
    statistics.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    statistics.add_argument("--max-items", type=int, default=60)
    statistics.add_argument("--max-seconds", type=float, default=600.0)
    statistics.add_argument("--live-limit", type=int, default=2_000)
    refresh = commands.add_parser("refresh-forecasts")
    refresh.add_argument("--pending-only", action="store_true")
    context_reports = commands.add_parser(
        "refresh-context-reports",
        help="publish queued public fixture-context reports",
    )
    context_reports.add_argument("--limit", type=int, default=32)
    context_reports.add_argument("--lease-seconds", type=int, default=120)
    context_reports.add_argument(
        "--enqueue-pre-policy",
        type=int,
        default=0,
        help="first queue up to N fixtures whose latest context report predates the form policy",
    )
    context_reports.add_argument(
        "--drain-seconds",
        type=float,
        default=0,
        help="repeat the worker until the queue is empty or this many seconds pass",
    )
    public_reports = commands.add_parser(
        "refresh-public-reports", help="publish queued public reports"
    )
    public_reports.add_argument("--limit", type=int, default=32)
    public_reports.add_argument("--lease-seconds", type=int, default=120)
    public_reports.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
        help="retained responses used to repair missed history qualification",
    )
    binding = commands.add_parser("external-binding-review")
    binding.add_argument("--prediction-id", type=UUID, required=True)
    binding.add_argument("--mapping-id", type=UUID, required=True)
    binding.add_argument("--reason", required=True)
    commands.add_parser("history-coverage")
    commands.add_parser("work-metrics")
    domain_metrics = commands.add_parser("domain-metrics")
    domain_metrics.add_argument("--competition", action="append", type=UUID, required=True)
    domain_metrics.add_argument("--window-start", type=datetime.fromisoformat, required=True)
    domain_metrics.add_argument("--window-end", type=datetime.fromisoformat, required=True)
    domain_metrics.add_argument("--provider", action="append")
    domain_metrics.add_argument("--horizon", default="LATEST")
    domain_metrics.add_argument(
        "--feature-snapshot",
        nargs=2,
        action="append",
        default=[],
        metavar=("SHA256", "PATH"),
        help="Canonical FixtureFeatureSnapshotV1 checksum and explicit export path.",
    )
    geography = commands.add_parser("refresh-competition-geography")
    geography.add_argument("--provider", choices=("fotmob", "pitchapi"), required=True)
    geography.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    for name in (
        "fotmob-enrich-backfill",
        "fotmob-backlog-remediate",
        "fotmob-coach-backfill",
    ):
        fm_cmd = commands.add_parser(name)
        fm_cmd.add_argument("--limit", type=int, default=50)
        fm_cmd.add_argument(
            "--data-root",
            type=Path,
            default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
        )
    mat_cmd = commands.add_parser("materialize-enrichment")
    mat_cmd.add_argument("--provider", choices=("fotmob", "soccerway", "all"), default="all")
    mat_cmd.add_argument("--limit", type=int, default=500)
    mat_cmd.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    for name in ("fotmob-sync", "pitchapi-sync"):
        provider_sync = commands.add_parser(name)
        provider_sync.add_argument("--date", type=date.fromisoformat, default=_lagos_today())
        provider_sync.add_argument("--from-date", type=date.fromisoformat)
        provider_sync.add_argument("--competition")
        provider_sync.add_argument(
            "--details-limit",
            type=int,
            default=int(os.environ.get("MATCHFORGE_PROVIDER_DETAILS_LIMIT", "10")),
        )
        provider_sync.add_argument("--live-details-limit", type=int, default=10)
        provider_sync.add_argument(
            "--data-root",
            type=Path,
            default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
        )
    all_sync = commands.add_parser("sync-all")
    all_sync.add_argument("--date", type=date.fromisoformat, default=_lagos_today())
    all_sync.add_argument("--from-date", type=date.fromisoformat)
    all_sync.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    for command in (sync, all_sync):
        command.add_argument(
            "--history-concurrency",
            type=int,
            default=int(os.environ.get("MVP_HISTORY_SYNC_CONCURRENCY", "3")),
        )
    external = commands.add_parser("external-predictions")
    external.add_argument("--date", type=date.fromisoformat, default=_lagos_today())
    external.add_argument("--from-date", type=date.fromisoformat)
    external.add_argument("--source")
    external.add_argument(
        "--source-operation", choices=("inspect", "test", "preview", "repair", "qualify")
    )
    external.add_argument("--source-timezone", default="Africa/Lagos")
    external.add_argument(
        "--import-file",
        type=Path,
        default=(
            Path(os.environ["MVP_EXTERNAL_PREDICTIONS_IMPORT_FILE"])
            if os.environ.get("MVP_EXTERNAL_PREDICTIONS_IMPORT_FILE")
            else None
        ),
    )
    external.add_argument("--import-html-file", type=Path)
    recovery = commands.add_parser("recover-external-bindings")
    recovery.add_argument("--archive", type=Path, required=True)
    recovery.add_argument("--apply", action="store_true")
    settlement = commands.add_parser("settle-external-predictions")
    settlement.add_argument(
        "--audit-only",
        action="store_true",
        help="Classify retained predictions in a read-only transaction",
    )
    settlement.add_argument("--from-date", type=date.fromisoformat, help="First prediction date")
    settlement.add_argument("--date", type=date.fromisoformat, help="Last prediction date")
    settlement.add_argument("--source", help="Only predictions from this source code")
    settlement.add_argument(
        "--pending-only", action="store_true", help="Process queued automatic work"
    )
    settlement.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    match_recovery = commands.add_parser(
        "recover-awaiting-fixture-reviews",
        help="Run self-healing fixture recovery for Awaiting fixture review and open predictions",
    )
    match_recovery.add_argument(
        "--from-date", type=date.fromisoformat, help="First prediction date"
    )
    match_recovery.add_argument("--date", type=date.fromisoformat, help="Last prediction date")
    match_recovery.add_argument("--source", help="Only predictions from this source code")
    match_recovery.add_argument("--limit", type=int, default=500, help="Max cases to process")
    match_recovery.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    hp_settlement = commands.add_parser(
        "settle-high-probability-predictions",
        help="Settle high-probability market predictions for finished fixtures",
    )
    hp_settlement.add_argument("--date", type=date.fromisoformat, help="Optional matchday date")
    hp_settlement.add_argument("--timezone", default="Africa/Lagos", help="Matchday timezone")
    hp_settlement.add_argument("--limit", type=int, default=256, help="Maximum fixtures per batch")
    hp_settlement.add_argument(
        "--pending-only", action="store_true", help="Process queued automatic work"
    )
    match_audit = commands.add_parser(
        "external-match-audit",
        help="Read-only census of external prediction associations under the contextual policy",
    )
    match_audit.add_argument("--output", type=Path, required=True)
    match_audit.add_argument("--from-date", type=date.fromisoformat, help="First prediction date")
    match_audit.add_argument("--date", type=date.fromisoformat, help="Last prediction date")
    quarantine = commands.add_parser(
        "result-quarantine",
        help="Preview, or with --apply reconcile, quarantines for disputed provider finals",
    )
    quarantine.add_argument("--output", type=Path, help="Write the full preview as JSON")
    quarantine.add_argument("--apply", action="store_true")
    integrity = commands.add_parser(
        "provider-integrity",
        help="Register the integrity policy or run a read-only provider integrity assessment",
    )
    integrity.add_argument("action", choices=("register-policy", "assess", "trial"))
    integrity.add_argument(
        "--provider", default="openfootball", choices=("openfootball", "soccervital")
    )
    integrity.add_argument("--kind", choices=("FULL", "VERIFICATION"), default="FULL")
    integrity.add_argument("--basis", type=UUID, help="the FULL run a VERIFICATION re-derives")
    integrity.add_argument(
        "--policy", type=Path, default=Path("config/provider-integrity/policy-v1.json")
    )
    integrity.add_argument("--mirror", type=Path, help="the upstream mirror a TRIAL reads")
    integrity.add_argument("--revision", help="the revision the TRIAL mirror must be at")
    integrity.add_argument("--actor", default="cli:provider-integrity")
    integrity.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    policy_cmd = commands.add_parser(
        "provider-integrity-policy",
        help="Evaluate completed provider integrity findings or escalate overdue incidents",
    )
    policy_cmd.add_argument("--assessment-id", type=UUID, help="Completed assessment to evaluate")
    policy_cmd.add_argument(
        "--escalate", action="store_true", help="Escalate overdue open incidents"
    )
    policy_cmd.add_argument("--actor", default=None)
    recurrence_cmd = commands.add_parser(
        "provider-integrity-recurrence",
        help="Register recurrence fingerprints or check an assessment for recurrence",
    )
    recurrence_cmd.add_argument("--incident-id", type=UUID, help="Incident to register")
    recurrence_cmd.add_argument("--assessment-id", type=UUID, help="Assessment to check")
    recurrence_cmd.add_argument("--actor", default=None)
    impact_cmd = commands.add_parser(
        "provider-integrity-impact",
        help="Assess downstream impact for affected provider fixtures",
    )
    impact_cmd.add_argument("--provider", required=True)
    impact_cmd.add_argument("--incident-id", type=UUID, default=None)
    impact_cmd.add_argument("--fixture-id", type=UUID, action="append", required=True)
    impact_cmd.add_argument("--actor", default="policy:v1")
    rem_cmd = commands.add_parser(
        "provider-integrity-remediation",
        help="Inspect remediation metrics or confirmed deletion candidates for an incident",
    )
    rem_cmd.add_argument("--provider", default=None)
    rem_cmd.add_argument("--incident-id", type=UUID, default=None)
    result_review = commands.add_parser(
        "result-review",
        help="Preview, or with --apply record, Admin review cases for disputed results",
    )
    result_review.add_argument("--apply", action="store_true")
    result_review.add_argument(
        "--register", type=Path, help="Register the evidence documents in this seed file"
    )
    result_review.add_argument(
        "--submitted-by", help="agent:<name> or owner:<id> recorded as the evidence submitter"
    )
    backfill = commands.add_parser(
        "external-contextual-backfill",
        help="Apply contextual matching and settlement to a bounded batch of open predictions",
    )
    backfill.add_argument("--limit", type=int, required=True)
    standings_backfill = commands.add_parser(
        "backfill-standings-snapshots",
        help="Replay archived standings payloads into historical snapshots and latest standings",
    )
    standings_backfill.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    standings_backfill.add_argument("--limit", type=int)
    standings_backfill.add_argument("--no-update-latest", action="store_true")
    standings_sync = commands.add_parser(
        "sync-standings",
        help="Refresh provider standings snapshots and latest standings for active competitions",
    )
    standings_sync.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    standings_sync.add_argument("--competition")
    standings_sync.add_argument("--season", type=int)
    standings_sync.add_argument("--limit", type=int, default=50)
    standings_sync.add_argument("--force", action="store_true")
    sw_standings = commands.add_parser(
        "soccerway-standings",
        help="Refresh standings snapshots and latest standings from Soccerway",
    )
    sw_standings.add_argument("--competition")
    sw_standings.add_argument("--limit", type=int, default=40)
    sw_standings.add_argument("--all", action="store_true")
    sw_standings.add_argument("--delay-ms", type=int, default=150)
    sw_standings.add_argument("--force", action="store_true")
    sw_standings.add_argument("--report", action="store_true")
    sw_standings.add_argument("--dry-run", action="store_true")
    sw_standings.add_argument("--recover", action="store_true")
    sw_standings.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    review = commands.add_parser("provider-mapping-review")
    review.add_argument("--provider", choices=("fotmob", "pitchapi"))
    review.add_argument("--limit", type=int, default=100)
    review.add_argument("--provider-match-id")
    review.add_argument("--fixture-id", type=UUID)
    backlog = commands.add_parser(
        "identity-backlog",
        help="Read-only evidence scores, duplicate worklist and Resolution Center plan",
    )
    add_backlog_arguments(backlog)
    discovery = commands.add_parser(
        "identity-discovery",
        help="Competition-first identity evidence; --apply needs an owner decision",
    )
    add_discovery_arguments(discovery)
    same_event = commands.add_parser(
        "fixture-same-event",
        help="Classify fixtures split by an unlinked team; --apply resolves AUTO_ELIGIBLE ones",
    )
    add_same_event_arguments(same_event)
    recovery_audit = commands.add_parser(
        "result-recovery-audit",
        help="Read-only recovery path for every fixture whose result is missing after kickoff",
    )
    add_audit_arguments(recovery_audit)
    team_census = commands.add_parser(
        "team-duplicate-census",
        help="Read-only count of matches recorded twice under different canonical team IDs",
    )
    add_census_arguments(team_census)
    team_preview = commands.add_parser(
        "team-merge-preview",
        help="Read-only evidence, gate and impact of one canonical-team merge",
    )
    add_preview_arguments(team_preview)
    team_apply = commands.add_parser(
        "team-merge-apply",
        help="Plan, or with --confirm record, one owner-approved canonical-team merge",
    )
    add_apply_arguments(team_apply)
    team_reverse = commands.add_parser(
        "team-merge-reverse",
        help="Plan, or with --confirm record, the reversal of the merge in force",
    )
    add_reverse_arguments(team_reverse)
    team_reconciliation = commands.add_parser(
        "team-reconciliation",
        help="Audited pass of ProductTeamMergeAutomationPolicyV1; dry run unless --apply",
    )
    add_worker_arguments(team_reconciliation)
    team_activation = commands.add_parser(
        "team-reconciliation-activate",
        help="Record the owner switch for unattended merges; refuses while any gate fails",
    )
    add_activation_arguments(team_activation)
    comp_std = commands.add_parser(
        "standardize-competitions",
        help="Canonical competition standardization and consolidation; dry run unless --apply",
    )
    comp_std.add_argument("--apply", action="store_true")
    comp_std.add_argument("--budget-seconds", type=int, default=600)
    historical = commands.add_parser(
        "historical-recovery",
        help="Plan, or with --execute run or resume, the one-time historical recovery",
    )
    historical.add_argument("--execute", action="store_true")
    historical.add_argument(
        "--programme",
        choices=("comprehensive", "result-recovery-drain"),
        default="comprehensive",
        help="the one-time #471 recovery, or a post-deployment result recovery drain",
    )
    historical.add_argument(
        "--kind", help="ledger kind of a result-recovery-drain run, e.g. OPERATION_SOCCERWAY_492"
    )
    historical.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    official = commands.add_parser("official-sources")
    official.add_argument(
        "--source-operation",
        choices=(
            "reconcile",
            "inspect",
            "sync",
            "reparse",
            "discover",
            "admit-fixture",
            "reconcile-fixture",
            "resolve-duplicate",
        ),
        required=True,
    )
    official.add_argument("--source")
    official.add_argument("--scope")
    official.add_argument("--snapshot-id", type=UUID)
    official.add_argument("--fixture-id", type=UUID)
    official.add_argument("--native-id")
    official.add_argument("--date", type=date.fromisoformat)
    official.add_argument("--from-date", type=date.fromisoformat)
    official.add_argument("--scheduled", action="store_true")
    official.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
    )
    preview = commands.add_parser("development-provider-preview")
    preview.add_argument("--fixture-id", type=UUID, required=True)
    preview.add_argument("--knowledge-cutoff", type=datetime.fromisoformat, required=True)
    preview.add_argument("--provider", choices=("pitchapi", "fotmob"), default="pitchapi")
    coverage_audit = commands.add_parser("coverage-audit")
    coverage_audit.add_argument("--provider", default="all")
    coverage_audit.add_argument("--date", type=date.fromisoformat)
    coverage_audit.add_argument("--from-date", type=date.fromisoformat)
    coverage_audit.add_argument("--to-date", type=date.fromisoformat)
    coverage_audit.add_argument("--timezone", default="UTC")
    coverage_audit.add_argument("--country")
    coverage_audit.add_argument("--competition")
    coverage_audit.add_argument("--season")
    coverage_audit.add_argument("--stage")
    coverage_audit.add_argument(
        "--status", choices=("live", "today", "upcoming", "finished", "historical")
    )
    coverage_audit.add_argument("--no-persist", action="store_true")
    for name in ("repair-coverage-gaps", "retry-recoverable-mappings"):
        repair_cmd = commands.add_parser(name)
        repair_cmd.add_argument(
            "--provider",
            default="all" if name == "retry-recoverable-mappings" else "soccerway",
        )
        repair_cmd.add_argument("--date", type=date.fromisoformat)
        repair_cmd.add_argument("--from-date", type=date.fromisoformat)
        repair_cmd.add_argument("--to-date", type=date.fromisoformat)
        repair_cmd.add_argument("--limit", type=int, default=50)
        repair_cmd.add_argument("--budget-seconds", type=int, default=120)
        repair_cmd.add_argument(
            "--data-root",
            type=Path,
            default=Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
        )
    club_strength = commands.add_parser("club-strength-sync")
    club_strength.add_argument(
        "--provider", choices=("statsultra", "opta_power_rankings"), default="statsultra"
    )
    club_strength.add_argument("--from-html-file", type=Path)
    opta_sync = commands.add_parser("opta-power-rankings-sync")
    opta_sync.add_argument("--scheduled-for")
    opta_sync.add_argument("--from-men-clubs-file", type=Path)
    opta_sync.add_argument("--from-women-clubs-file", type=Path)
    opta_sync.add_argument("--from-men-leagues-file", type=Path)
    opta_sync.add_argument("--from-women-leagues-file", type=Path)
    opta_sync.add_argument("--no-derive-leagues", action="store_true")
    opta_sync.add_argument("--coverage-report", action="store_true")
    commands.add_parser("opta-power-rankings-audit")
    consolidate_cmd = commands.add_parser("consolidate-identities")
    consolidate_cmd.add_argument("--dry-run", action="store_true")
    consolidate_cmd.add_argument("--batch-size", type=int, default=100)
    club_strength_eval = commands.add_parser("club-strength-evaluate")
    club_strength_eval.add_argument("--provider", choices=("statsultra",), default="statsultra")
    club_strength_eval.add_argument("--season-start", default="2026-07-01T00:00:00+00:00")
    club_strength_eval.add_argument("--min-eval-matches", type=int, default=100)
    add_provider_control_arguments(commands)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.database_url:
        print("error: DATABASE_URL is required", file=sys.stderr)
        return 2
    if args.command in {"work-metrics", "domain-metrics"}:
        return {"work-metrics": _run_work_metrics, "domain-metrics": _run_domain_metrics}[
            args.command
        ](args)
    if args.command in {
        "external-predictions",
        "settle-external-predictions",
        "recover-awaiting-fixture-reviews",
        "settle-high-probability-predictions",
        "external-match-audit",
        "external-contextual-backfill",
        "club-strength-sync",
        "opta-power-rankings-sync",
        "opta-power-rankings-audit",
        "consolidate-identities",
        "club-strength-evaluate",
    }:
        return {
            "external-predictions": _run_external_predictions,
            "settle-external-predictions": _run_external_settlement,
            "recover-awaiting-fixture-reviews": _run_recover_awaiting_fixture_reviews,
            "settle-high-probability-predictions": _run_high_probability_settlement,
            "external-match-audit": _run_external_match_audit,
            "external-contextual-backfill": _run_external_contextual_backfill,
            "club-strength-sync": _run_club_strength_sync,
            "opta-power-rankings-sync": _run_opta_power_rankings_sync,
            "opta-power-rankings-audit": _run_opta_power_rankings_audit,
            "consolidate-identities": _run_consolidate_identities,
            "club-strength-evaluate": _run_club_strength_evaluate,
        }[args.command](args)
    if args.command in {
        "refresh-competition-geography",
        "rivalry-maintenance",
        "recover-statistics",
        "result-quarantine",
        "official-sources",
        "historical-recovery",
        "result-review",
        "provider-integrity",
        "provider-integrity-policy",
        "provider-integrity-recurrence",
        "provider-integrity-impact",
        "provider-integrity-remediation",
        "coverage-audit",
        "repair-coverage-gaps",
        "retry-recoverable-mappings",
        *PROVIDER_CONTROL_COMMANDS,
    }:
        return {
            "provider-integrity": _run_provider_integrity,
            "provider-integrity-policy": _run_provider_integrity_policy,
            "provider-integrity-recurrence": _run_provider_integrity_recurrence,
            "provider-integrity-impact": _run_provider_integrity_impact,
            "provider-integrity-remediation": _run_provider_integrity_remediation,
            "coverage-audit": _run_coverage_audit,
            "repair-coverage-gaps": _run_coverage_repair,
            "retry-recoverable-mappings": _run_coverage_repair,
            "official-sources": _run_official_sources,
            "historical-recovery": _run_historical_recovery,
            "refresh-competition-geography": _run_competition_geography,
            "rivalry-maintenance": _run_rivalry_maintenance,
            "recover-statistics": _run_statistics_recovery,
            "result-quarantine": _run_result_quarantine,
            "result-review": _run_result_review,
            **dict.fromkeys(PROVIDER_CONTROL_COMMANDS, run_provider_control),
        }[args.command](args)
    if args.command in {
        "provider-mapping-review",
        "external-binding-review",
        "recover-external-bindings",
        "identity-backlog",
        "identity-discovery",
        "fixture-same-event",
        "result-recovery-audit",
        "team-duplicate-census",
        "team-merge-preview",
        "team-merge-apply",
        "team-merge-reverse",
        "team-reconciliation",
        "team-reconciliation-activate",
        "standardize-competitions",
        "fotmob-enrich-backfill",
        "fotmob-backlog-remediate",
        "fotmob-coach-backfill",
        "materialize-enrichment",
        "backfill-standings-snapshots",
        "sync-standings",
        "soccerway-standings",
    }:
        return {
            "team-duplicate-census": run_census,
            "team-merge-preview": run_preview,
            "team-merge-apply": run_apply,
            "team-merge-reverse": run_reverse,
            "team-reconciliation": run_worker,
            "team-reconciliation-activate": run_activation,
            "standardize-competitions": _run_standardize_competitions,
            "identity-backlog": run_backlog,
            "identity-discovery": run_discovery,
            "fixture-same-event": run_same_event,
            "result-recovery-audit": run_audit,
            "provider-mapping-review": _run_provider_mapping_review,
            "external-binding-review": _run_external_binding_review,
            "recover-external-bindings": _run_external_binding_recovery,
            "fotmob-enrich-backfill": _run_fotmob_remediation_command,
            "fotmob-backlog-remediate": _run_fotmob_remediation_command,
            "fotmob-coach-backfill": _run_fotmob_remediation_command,
            "materialize-enrichment": _run_materialize_enrichment,
            "backfill-standings-snapshots": _run_standings_snapshot_backfill,
            "sync-standings": _run_sync_standings,
            "soccerway-standings": _run_soccerway_standings,
        }[args.command](args)
    if args.command == "development-provider-preview":
        return _run_development_provider_preview(args)
    if args.command in {"fotmob-sync", "pitchapi-sync"}:
        return _run_operational_provider_sync(args)
    if args.command in {
        "backfill-openfootball",
        "backfill-football-data-uk",
        "backfill-history",
        "recover-results",
        "resolve-duplicates",
        "correct-fixture-dates",
        "global-reconciliation",
        "remediate-matchday-integrity",
        "duplicate-submit",
        "fixture-deletion",
        "soccerway-backfill",
        "soccerway-live",
        "soccerway-fixtures",
        "soccervital-sync",
        "soccervital-live",
        "repair-soccervital-events",
        "btfscores-sync",
        "btfscores-live",
        "refresh-forecasts",
        "refresh-context-reports",
        "refresh-public-reports",
        "history-coverage",
        "sync-all",
    }:
        return _run_data_operation(args)
    api_key = os.environ.get("API_FOOTBALL_API_KEY", "")
    try:
        fallback_token = os.environ.get("FOOTBALL_DATA_DOT_ORG_API_TOKEN", "")
        history_fallback = FootballDataOrgClient(fallback_token) if fallback_token else None
        sync_run_id = _sync_run_id()
        with psycopg.connect(args.database_url) as connection:
            client = ApiFootballClient(
                api_key, request_budget=PostgresApiFootballBudget(args.database_url)
            )
            result = _with_progress(
                _product_sync()(
                    connection,
                    client,
                    args.data_root,
                    MODEL_ARTIFACT_PATH,
                    history_fallback,
                    history_worker_factory=_history_worker_factory(
                        args.database_url,
                        api_key,
                        fallback_token,
                        args.data_root,
                        sync_run_id,
                    ),
                    sync_run_id=sync_run_id,
                ),
                args.database_url,
            ).run(
                args.date,
                fixture_from_date=args.from_date,
                history_concurrency=args.history_concurrency,
            )
    except (ApiFootballError, FootballDataOrgError, psycopg.Error, OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


def _run_standardize_competitions(args: argparse.Namespace) -> int:
    from football.product import competition_standardization

    with psycopg.connect(args.database_url) as connection:
        payload = competition_standardization.run(
            connection,
            apply=bool(args.apply),
            budget=timedelta(seconds=max(1, int(args.budget_seconds))),
        )
    print(json.dumps(payload, indent=2, default=str))
    return 0


def _run_provider_mapping_review(args: argparse.Namespace) -> int:
    if not 1 <= args.limit <= 1000:
        print("error: limit must be between 1 and 1000", file=sys.stderr)
        return 2
    applying = args.provider_match_id is not None or args.fixture_id is not None
    if applying and (not args.provider or not args.provider_match_id or not args.fixture_id):
        print(
            "error: apply requires --provider, --provider-match-id, and --fixture-id",
            file=sys.stderr,
        )
        return 2
    with psycopg.connect(args.database_url) as connection, connection.cursor() as cursor:
        if applying:
            OperationalProviderSync(
                connection,
                Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
                provider_code=args.provider,
            ).apply_reviewed_mapping(args.provider_match_id, args.fixture_id)
            connection.commit()
            print(
                json.dumps(
                    {
                        "status": "MANUAL_ACCEPTED",
                        "provider": args.provider,
                        "provider_match_id": args.provider_match_id,
                        "fixture_id": str(args.fixture_id),
                    },
                    sort_keys=True,
                )
            )
            return 0
        cursor.execute(
            """SELECT provider_code, provider_match_id, candidate_fixture_id,
                      disposition, reason, evidence, observed_at
                 FROM football.product_provider_mapping_decisions
                WHERE disposition IN ('REVIEW_REQUIRED', 'CONTRADICTORY')
                  AND (%s IS NULL OR provider_code = %s)
                ORDER BY observed_at DESC, decision_id DESC LIMIT %s""",
            (args.provider, args.provider, args.limit),
        )
        rows = cursor.fetchall()
    print(
        json.dumps(
            [
                {
                    "provider": row[0],
                    "provider_match_id": row[1],
                    "candidate_fixture_id": str(row[2]) if row[2] else None,
                    "disposition": row[3],
                    "reason": row[4],
                    "evidence": row[5],
                    "observed_at": row[6].isoformat(),
                }
                for row in rows
            ],
            sort_keys=True,
        )
    )
    return 0


def _run_development_provider_preview(args: argparse.Namespace) -> int:
    try:
        with psycopg.connect(args.database_url) as connection:
            result = development_provider_preview(
                connection,
                args.fixture_id,
                args.knowledge_cutoff,
                MODEL_ARTIFACT_PATH,
                provider_code=args.provider,
            )
    except (psycopg.Error, OSError, ValueError, RetainedEvidenceChanged) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


def _run_domain_metrics(args: argparse.Namespace) -> int:
    from football.observability.domain_metrics import PROVIDERS, render_domain_metrics

    try:
        features = tuple(
            (digest, json.loads(Path(path).read_bytes())) for digest, path in args.feature_snapshot
        )
        with psycopg.connect(args.database_url) as connection, connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            output = render_domain_metrics(
                connection,
                competitions=tuple(args.competition),
                window_start=args.window_start,
                window_end=args.window_end,
                providers=tuple(args.provider) if args.provider else PROVIDERS,
                horizon=args.horizon,
                features=features,
            )
    except (psycopg.Error, OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(output, end="")
    return 0


def _run_work_metrics(args: argparse.Namespace) -> int:
    try:
        with psycopg.connect(args.database_url) as connection, connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            output = render_metrics(connection)
    except (psycopg.Error, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(output, end="")
    return 0


def _run_reports(connection: psycopg.Connection[Any], args: argparse.Namespace) -> dict[str, Any]:
    from football.product.public_reports import (
        drain_context_reports,
        enqueue_pre_policy_context_reports,
        report_provenance,
        run_pending_context_reports,
        run_pending_public_reports,
    )

    code_commit_sha, dependency_lock_sha256 = report_provenance(os.environ)
    worker = (
        run_pending_public_reports
        if args.command == "refresh-public-reports"
        else run_pending_context_reports
    )
    options: dict[str, Any] = {}
    if args.command == "refresh-public-reports":
        options["data_root"] = args.data_root
    backfill: dict[str, Any] = {}
    if args.command == "refresh-context-reports" and args.enqueue_pre_policy:
        backfill = enqueue_pre_policy_context_reports(connection, args.enqueue_pre_policy)
    if args.command == "refresh-context-reports" and args.drain_seconds > 0:
        result = drain_context_reports(
            connection,
            seconds=args.drain_seconds,
            lease_duration=timedelta(seconds=args.lease_seconds),
            code_commit_sha=code_commit_sha,
            dependency_lock_sha256=dependency_lock_sha256,
        )
    else:
        result = worker(
            connection,
            limit=args.limit,
            lease_duration=timedelta(seconds=args.lease_seconds),
            code_commit_sha=code_commit_sha,
            dependency_lock_sha256=dependency_lock_sha256,
            **options,
        )
    if backfill:
        result["backfill"] = backfill
    return result


def _run_data_operation(args: argparse.Namespace) -> int:
    try:
        with psycopg.connect(args.database_url) as connection:
            if args.command == "refresh-forecasts":
                product = _product_sync()(
                    connection,
                    ApiFootballClient("stored-data-only"),
                    Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data")),
                    MODEL_ARTIFACT_PATH,
                )
                if args.pending_only:
                    result: dict[str, object] = product.refresh_pending_forecasts()
                else:
                    result = {"forecasts_created": product.refresh_forecasts(commit_batches=True)}
                connection.commit()
            elif args.command in ("refresh-context-reports", "refresh-public-reports"):
                result = _run_reports(connection, args)
            elif args.command == "history-coverage":
                result = history_coverage(connection)
            else:
                result = _DATA_OPERATIONS.get(args.command, _sync_all)(connection, args)
    except _DATA_OPERATION_ERRORS as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 1 if result.get("status") in {"COMPLETED_WITH_ERRORS", "FAILED"} else 0


def _run_rivalry_maintenance(args: argparse.Namespace) -> int:
    request = MaintenanceRequest(args.registry, args.data_root, args.discover)
    try:
        with psycopg.connect(args.database_url, autocommit=True) as connection:
            result = run_maintenance(connection, request)
    except (*_DATA_OPERATION_ERRORS, RegistryError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 1 if result["status"] == "COMPLETED_WITH_ERRORS" else 0


def _run_statistics_recovery(args: argparse.Namespace) -> int:
    from football.product import statistics_recovery

    try:
        limits = statistics_recovery.RecoveryLimits(
            args.max_items, args.max_seconds, args.live_limit
        )
        with psycopg.connect(args.database_url, autocommit=True) as connection:
            result = statistics_recovery.run(connection, args.data_root, limits)
    except _DATA_OPERATION_ERRORS as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, default=str))
    return 1 if result["status"] == "COMPLETED_WITH_ERRORS" else 0


def _run_historical_recovery(args: argparse.Namespace) -> int:
    from football.product import historical_recovery

    owners = historical_recovery.default_owners(args.database_url, args.data_root)
    try:
        programme = historical_recovery.COMPREHENSIVE
        if args.programme != "comprehensive":
            programme = historical_recovery.PROGRAMMES[args.programme](args.kind or "")
        elif args.kind:
            raise ValueError("--kind applies only to a result-recovery-drain programme")
        with psycopg.connect(args.database_url) as connection:
            result = historical_recovery.recover(
                connection, owners, args.data_root, execute=args.execute, programme=programme
            )
    except (
        *_DATA_OPERATION_ERRORS,
        psycopg.Error,
        historical_recovery.PlanRefused,
        ValueError,
    ) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, default=str))
    return 0


def _run_official_sources(args: argparse.Namespace) -> int:
    run_id = _sync_run_id()
    try:
        with psycopg.connect(args.database_url, autocommit=True) as connection:
            result = _official_source_operation(connection, args, run_id)
    except (*_DATA_OPERATION_ERRORS, psycopg.Error) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, default=str))
    return 1 if result.get("status") == "FAILED" else 0


def _official_source_operation(
    connection: psycopg.Connection[Any], args: argparse.Namespace, run_id: UUID | None
) -> dict[str, Any]:
    if args.source_operation in {"admit-fixture", "reconcile-fixture", "resolve-duplicate"}:
        from football.product.official_sources import reconcile_results

        if not all((args.source, args.scope, args.snapshot_id, args.fixture_id, args.native_id)):
            raise ValueError("Provide source, scope, snapshot ID, fixture ID and native ID")
        report = reconcile_results(
            connection,
            args.source,
            args.scope,
            args.data_root,
            snapshot_id=str(args.snapshot_id),
            target=(args.fixture_id, args.native_id),
            admit_only=args.source_operation == "admit-fixture",
            duplicate_only=args.source_operation == "resolve-duplicate",
        )
        if skipped := report.get("skipped"):
            raise ValueError(skipped)
        return report
    if any((args.snapshot_id, args.fixture_id, args.native_id)):
        raise ValueError(
            "Fixture and snapshot arguments are only used for scoped official fixture operations"
        )
    from football.product.official_sources import run_operation as run_official_operation

    return run_official_operation(
        connection,
        args.source_operation,
        data_root=args.data_root,
        publisher=args.source,
        scope=args.scope,
        run_id=str(run_id) if run_id else None,
        scheduled=args.scheduled,
        from_date=args.from_date,
        to_date=args.date,
    )


def _live_fotmob_client(
    connection: psycopg.Connection[Any], *, yield_to_live: bool = False
) -> FotmobClient:
    budget = HistoryRequestBudget(
        connection, "fotmob", historical=False, yield_to_live=yield_to_live
    )
    return FotmobClient(
        access_approved=os.environ.get("MATCHFORGE_FOTMOB_ENABLED", "false") == "true",
        timeout_seconds=float(os.environ.get("MATCHFORGE_PROVIDER_REQUEST_TIMEOUT_SECONDS", "20")),
        transport=UrllibHttpTransport(
            accept="application/json",
            request_guard=budget.before_request,
            http_error_observer=budget.record_http_error,
        ),
        **_fotmob_web_options(connection, budget),
    )


def _fotmob_web_options(
    connection: psycopg.Connection[Any], budget: HistoryRequestBudget
) -> dict[str, Any]:
    """Public-page acquisition shares the API's request budget and 429 handling.

    The daily web listing reads only leagues with fixtures within a day of the
    requested date, so routine syncs never walk every league.
    """

    def league_ids(day: date) -> list[str]:
        # Canonical fixtures from any provider find leagues whose retained FotMob
        # schedule is stale or missing; cooling IDs (stage IDs, failed pages) wait.
        rows = connection.execute(
            """WITH scope AS (
                   SELECT provider_competition_id AS id, 10 AS weight
                   FROM football.product_provider_fixture_observations
                   WHERE provider_code = 'fotmob'
                     AND kickoff_at >= %(day)s::date - 1 AND kickoff_at < %(day)s::date + 2
                   UNION ALL
                   SELECT mapping.provider_competition_id, 10 AS weight
                   FROM football.product_fixtures fixture
                   JOIN football.competition_provider_mappings mapping
                     ON mapping.competition_id = fixture.competition_id
                    AND mapping.valid_to IS NULL
                   JOIN football.providers provider
                     ON provider.id = mapping.provider_id AND provider.code = 'fotmob'
                   WHERE fixture.kickoff_at >= %(day)s::date - 1
                     AND fixture.kickoff_at < %(day)s::date + 2
                   UNION ALL
                   SELECT DISTINCT provider_competition_id, 1 AS weight
                   FROM football.product_provider_history_scopes
                   WHERE provider_code = 'fotmob'
               )
               , resolved AS (
                   -- A stage ID is read through the parent league its match page named.
                   SELECT coalesce(parent.provider_competition_id, scope.id) AS id,
                          scope.weight
                   FROM scope LEFT JOIN football.product_provider_history_discovery parent
                     ON parent.provider_code = 'fotmob'
                    AND parent.resource_name = 'league-parent-' || scope.id
                    AND parent.last_error IS NULL
               )
               SELECT resolved.id FROM resolved
               WHERE NOT EXISTS (
                   SELECT 1 FROM football.product_provider_history_discovery cooling
                   WHERE cooling.provider_code = 'fotmob'
                     AND cooling.resource_name = 'league-page-' || resolved.id
                     AND cooling.last_error IS NOT NULL
                     AND cooling.next_attempt_at > clock_timestamp())
               GROUP BY resolved.id ORDER BY sum(resolved.weight) DESC, resolved.id""",
            {"day": day},
        ).fetchall()
        known = [str(row[0]) for row in rows]
        seen = set(known)
        sitemap_row = connection.execute(
            """SELECT resource.sha256, snapshot.manifest_path
               FROM football.source_snapshots snapshot
               JOIN football.providers provider ON provider.id = snapshot.provider_id
               JOIN football.source_resources resource ON resource.source_snapshot_id = snapshot.id
                 AND resource.provider_path = 'sitemap-leagues'
               WHERE provider.code = 'fotmob' AND snapshot.source_identity = 'sitemap-leagues'
                 AND snapshot.status = 'validated'
               ORDER BY snapshot.acquired_at DESC LIMIT 1"""
        ).fetchone()
        if sitemap_row is not None:
            extra = _rotating_sitemap_league_ids(connection, seen, day)
            known.extend(extra)
        return known

    from football.providers.fotmob_browser import (
        fetch_league_via_browser,
        fetch_match_via_browser,
    )

    browser_enabled = os.environ.get("MATCHFORGE_FOTMOB_BROWSER_FALLBACK", "true") != "false"
    options: dict[str, Any] = {
        "acquisition": os.environ.get("MATCHFORGE_FOTMOB_ACQUISITION", "auto").strip() or "auto",
        "web_transport": UrllibHttpTransport(
            user_agent="MatchForge/0.1 approved-provider-adapter",
            accept="text/html",
            compressed=True,
            keep_alive=True,
            request_guard=budget.before_request,
            http_error_observer=budget.record_http_error,
        ),
        "web_league_ids": league_ids,
        "web_max_leagues": int(os.environ.get("MATCHFORGE_FOTMOB_WEB_MAX_LEAGUES", "200")),
    }
    if browser_enabled:
        options["browser_league_fetcher"] = fetch_league_via_browser
        options["browser_match_fetcher"] = fetch_match_via_browser
    return options


def _rotating_sitemap_league_ids(
    connection: psycopg.Connection[Any], seen: set[str], day: date
) -> list[str]:
    """Rotate through sitemap-discovered leagues not yet in the matchday active set."""
    from football.product.operational_provider_sync import OperationalProviderSync
    from football.product.provider_history_scopes import RetainedLeaguePages

    data_root = Path(os.environ.get("FOOTBALL_DATA_ROOT", ".local/football-data"))
    sync = OperationalProviderSync(connection, data_root, provider_code="fotmob")
    discovered = RetainedLeaguePages(sync).load_sitemap_leagues() or []
    cooling = {
        str(r[0]).removeprefix("league-page-")
        for r in connection.execute(
            """SELECT resource_name FROM football.product_provider_history_discovery
               WHERE provider_code = 'fotmob' AND resource_name LIKE 'league-page-%'
                 AND last_error IS NOT NULL AND next_attempt_at > clock_timestamp()"""
        ).fetchall()
    }
    candidates = [
        str(item["league_id"])
        for item in discovered
        if item.get("league_id")
        and str(item["league_id"]) not in seen
        and str(item["league_id"]) not in cooling
    ]
    if not candidates:
        return []
    offset = (day.toordinal() * 40) % len(candidates)
    return candidates[offset:] + candidates[:offset]


def _pitchapi_live_settings() -> dict[str, Any]:
    """Gate-4 settings: the rollback switch (off unless "true"), per-run cap, mode and
    the FotMob staleness that makes a match a PitchAPI fallback target."""
    enabled = os.environ.get("MATCHFORGE_PITCHAPI_LIVE_ENABLED", "false").strip() == "true"
    max_matches = int(os.environ.get("MATCHFORGE_PITCHAPI_LIVE_MAX_MATCHES", "20"))
    if not 1 <= max_matches <= 60:
        raise ValueError("MATCHFORGE_PITCHAPI_LIVE_MAX_MATCHES must be between 1 and 60")
    mode = os.environ.get("MATCHFORGE_PITCHAPI_LIVE_MODE", "fallback").strip()
    if mode not in {"fallback", "all"}:
        raise ValueError("MATCHFORGE_PITCHAPI_LIVE_MODE must be fallback or all")
    fallback_after = int(os.environ.get("MATCHFORGE_PITCHAPI_LIVE_FALLBACK_AFTER_SECONDS", "150"))
    if not 60 <= fallback_after <= 3600:
        raise ValueError(
            "MATCHFORGE_PITCHAPI_LIVE_FALLBACK_AFTER_SECONDS must be between 60 and 3600"
        )
    return {
        "live_enabled": enabled,
        "live_max_matches": max_matches,
        "live_mode": mode,
        "live_fallback_after": timedelta(seconds=fallback_after),
    }


def _pitchapi_scoped_league_id(
    connection: psycopg.Connection[Any], competition_root: UUID
) -> str | None:
    """Return the single trusted PitchAPI league ID for ``competition_root``, if unique."""
    rows = connection.execute(
        """SELECT DISTINCT m.provider_competition_id
             FROM football.competition_provider_mappings m
             JOIN football.providers p ON p.id = m.provider_id AND p.code = 'pitchapi'
            WHERE football.product_competition_root(m.competition_id) = %s
              AND m.valid_to IS NULL
              AND m.mapping_confidence = 1
              AND m.mapping_method IN ('deterministic', 'explicit_crosswalk', 'manual')
              AND football.product_mapping_trusted('competition', m.id, m.competition_id)
              AND m.provider_competition_id ~ '^l_[A-Za-z0-9]+$'""",
        (competition_root,),
    ).fetchall()
    connection.commit()
    return str(rows[0][0]) if len(rows) == 1 else None


def _pitchapi_fetch_fn(
    connection: psycopg.Connection[Any],
    client: PitchApiClient,
    competition_root: UUID | None,
) -> Callable[[date], Any]:
    if competition_root is not None:
        league_id = _pitchapi_scoped_league_id(connection, competition_root)
        if league_id is not None:

            def fetch_league(_day: date) -> Any:
                return client.league_matches(league_id, status="all")

            return fetch_league
    return client.matches_by_date


def _live_pitchapi_client(
    connection: psycopg.Connection[Any], *, yield_to_live: bool = False, max_attempts: int = 4
) -> PitchApiClient:
    budget = HistoryRequestBudget(
        connection, "pitchapi", historical=False, yield_to_live=yield_to_live
    )
    return PitchApiClient(
        os.environ.get("PITCH_API_TOKEN", ""),
        connection_timeout_seconds=float(
            os.environ.get("MATCHFORGE_PROVIDER_CONNECTION_TIMEOUT_SECONDS", "5")
        ),
        request_timeout_seconds=float(
            os.environ.get("MATCHFORGE_PROVIDER_REQUEST_TIMEOUT_SECONDS", "20")
        ),
        transport=UrllibPitchApiTransport(
            max_attempts=max_attempts,
            request_guard=budget.before_request,
            http_error_observer=budget.record_http_error,
        ),
    )


def _api_football_recovery_window() -> int | None:
    """Days before today that API-Football may be asked for; "all" removes the bound.

    The plan observed in operation refuses older dates but still charges the request.
    """
    value = os.environ.get("MATCHFORGE_API_FOOTBALL_RECOVERY_WINDOW_DAYS", "1").strip()
    if value.casefold() == "all":
        return None
    days = int(value)
    if days < 0:
        raise ValueError("MATCHFORGE_API_FOOTBALL_RECOVERY_WINDOW_DAYS must be >= 0 or 'all'")
    return days


def _api_football_recovery_reserve() -> int:
    """Remaining daily API-Football requests that recovery leaves for live sync (90/10 policy)."""
    reserve = int(os.environ.get("MATCHFORGE_API_FOOTBALL_RECOVERY_RESERVE", "10"))
    if reserve < 0:
        raise ValueError("MATCHFORGE_API_FOOTBALL_RECOVERY_RESERVE must be >= 0")
    return reserve


def _recover_results(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    if args.limit <= 0:
        raise ValueError("result recovery limit must be positive")
    if getattr(args, "matchday", None) is not None:
        return _refresh_scores(connection, args)
    results: dict[str, object] = {}
    errors: dict[str, str] = {}
    # Soccerway runs before API-Football: a final Soccerway recovers spends none of
    # API-Football's quota.
    for name, step in _recovery_steps(args, None):
        results[name] = _run_sync_step(connection, name, partial(step, connection), errors)
    summary = summarize_recovery(
        connection, RecoveryRequest(args.limit, args.date, args.fixture_id), results, errors
    )
    if args.fixture_id is not None:
        try:
            from football.product.score_consensus import reconcile_consensus_for_fixtures

            summary["consensus_verification"] = reconcile_consensus_for_fixtures(
                connection, [args.fixture_id], apply=True, allow_correction=True
            )
        except Exception as error:  # noqa: BLE001
            summary["consensus_verification"] = {"error": str(error)[:200]}
    summary["provider_configuration"] = _recovery_provider_configuration()
    return summary


RecoveryStep = Callable[[psycopg.Connection[Any]], dict[str, object]]


def _score_refresh_fotmob_client(
    connection: psycopg.Connection[Any],
    *,
    day: date | None,
    window: tuple[datetime, datetime] | None,
    fixture_id: UUID | None,
    competition_root: UUID | None,
    fixture_ids: Sequence[UUID] | None = None,
) -> tuple[FotmobClient, Any]:
    from football.product.score_refresh_fotmob import create_score_refresh_fotmob_client

    return create_score_refresh_fotmob_client(
        connection,
        day=day,
        window=window,
        fixture_id=fixture_id,
        fixture_ids=fixture_ids,
        competition_root=competition_root,
    )


def _merge_fotmob_deferrals(summary: dict[str, object], plan: Any, client: FotmobClient) -> None:
    deferred = list(plan.deferred_entries())
    runtime_deferred = client.last_deferred_leagues
    if runtime_deferred:
        by_id = {target.league_id: target for target in plan.selected}
        for item in runtime_deferred:
            lid = str(item.get("league_id", ""))
            target = by_id.get(lid)
            entry: dict[str, object] = {
                "league_id": lid,
                "reason": str(item.get("reason", "deferred")),
            }
            if target is not None:
                entry["exclusive_fixtures"] = target.exclusive_fixtures
                entry["unresolved_fixtures"] = target.unresolved_fixtures
                entry["fixture_ids"] = list(target.fixture_ids)
            if not any(existing.get("league_id") == lid for existing in deferred):
                deferred.append(entry)
    if deferred:
        summary["deferred_leagues"] = deferred
        deferred_fixtures = sorted(
            {
                str(fid)
                for entry in deferred
                for fid in cast(list[str], entry.get("fixture_ids") or [])
            }
        )
        if deferred_fixtures:
            summary["deferred_fixtures"] = deferred_fixtures


def _score_refresh_fotmob_step(
    args: argparse.Namespace,
    window: tuple[datetime, datetime] | None,
    competition_root: UUID | None,
    *,
    fixture_ids: Sequence[UUID] | None = None,
) -> tuple[str, RecoveryStep]:
    from football.product.provider_history_scopes import RetainedLeaguePages

    def run_score_refresh_fotmob(connection: psycopg.Connection[Any]) -> dict[str, object]:
        sync = OperationalProviderSync(
            connection,
            args.data_root,
            provider_code="fotmob",
            stale_after_seconds=int(os.environ.get("MATCHFORGE_LIVE_STALE_AFTER_SECONDS", "180")),
            minimum_interval_seconds=float(
                os.environ.get("MATCHFORGE_PROVIDER_MIN_INTERVAL_SECONDS", "1")
            ),
            score_only=True,
        )
        client, plan = _score_refresh_fotmob_client(
            connection,
            day=args.date,
            window=window,
            fixture_id=args.fixture_id,
            competition_root=competition_root,
            fixture_ids=fixture_ids,
        )
        client.attach_page_cache(RetainedLeaguePages(sync))
        try:
            summary = recover_provider_results(
                sync,
                client.matches_by_date,
                normalize_daily_matches,
                limit=args.limit,
                day=args.date,
                fixture_id=args.fixture_id,
                fixture_ids=fixture_ids,
                window=window,
                competition_root=competition_root,
            )
        finally:
            client.attach_page_cache(None)
        _merge_fotmob_deferrals(summary, plan, client)
        return summary

    return ("fotmob", run_score_refresh_fotmob)


def _maybe_add_score_refresh_fotmob(
    steps: list[tuple[str, RecoveryStep]],
    args: argparse.Namespace,
    window: tuple[datetime, datetime] | None,
    competition_root: UUID | None,
    *,
    score_only: bool,
    fixture_ids: Sequence[UUID] | None = None,
) -> None:
    from football.product.score_refresh_fotmob import score_refresh_fotmob_enabled

    if score_only and score_refresh_fotmob_enabled():
        steps.append(
            _score_refresh_fotmob_step(args, window, competition_root, fixture_ids=fixture_ids)
        )


def _maybe_add_btfscores_step(
    steps: list[tuple[str, RecoveryStep]],
    args: argparse.Namespace,
    window: tuple[datetime, datetime] | None,
    competition_root: UUID | None,
    *,
    score_only: bool,
    fixture_ids: Sequence[UUID] | None,
) -> None:
    if not _btfscores_enabled():
        return

    def run_btfscores(connection: psycopg.Connection[Any]) -> dict[str, object]:
        sync, client = _btfscores_sync(connection, args.data_root, score_only=score_only)
        return recover_btfscores_results(
            sync,
            client,
            limit=args.limit,
            day=args.date,
            fixture_id=args.fixture_id,
            fixture_ids=fixture_ids,
            window=window,
            competition_root=competition_root,
        )

    steps.append(("btfscores", run_btfscores))


def _recovery_steps(
    args: argparse.Namespace,
    window: tuple[datetime, datetime] | None,
    competition_root: UUID | None = None,
    *,
    score_only: bool = False,
    fixture_ids: Sequence[UUID] | None = None,
    api_football_fixture_ids: Sequence[UUID] | None = None,
) -> list[tuple[str, RecoveryStep]]:
    """Each enabled provider's recovery pass, in preference order, on a given connection.

    ``score_only`` (score refresh) keeps every pass to existing fixtures: Soccerway
    reads no competition pages and aligns no competition, and API-Football resolves
    no entity it does not already map.
    """
    steps: list[tuple[str, RecoveryStep]] = []
    _maybe_add_score_refresh_fotmob(
        steps, args, window, competition_root, score_only=score_only, fixture_ids=fixture_ids
    )
    providers: tuple[
        tuple[
            str,
            Callable[[psycopg.Connection[Any]], FotmobClient | PitchApiClient],
            Callable[[Any], Any],
        ],
        ...,
    ] = (
        (("pitchapi", _live_pitchapi_client, normalize_pitchapi_matches),)
        if score_only
        else (
            ("fotmob", _live_fotmob_client, normalize_daily_matches),
            ("pitchapi", _live_pitchapi_client, normalize_pitchapi_matches),
        )
    )
    for provider, make_client, normalize in providers:
        if os.environ.get(f"MATCHFORGE_{provider.upper()}_ENABLED") != "true":
            continue

        def run_provider(
            connection: psycopg.Connection[Any],
            make_client: Callable[
                [psycopg.Connection[Any]], FotmobClient | PitchApiClient
            ] = make_client,
            provider: str = provider,
            normalize: Callable[[Any], Any] = normalize,
        ) -> dict[str, object]:
            client = make_client(connection)
            sync = OperationalProviderSync(
                connection,
                args.data_root,
                provider_code=provider,
                stale_after_seconds=int(
                    os.environ.get("MATCHFORGE_LIVE_STALE_AFTER_SECONDS", "180")
                ),
                minimum_interval_seconds=float(
                    os.environ.get("MATCHFORGE_PROVIDER_MIN_INTERVAL_SECONDS", "1")
                ),
                score_only=score_only,
            )
            fetch_fn = (
                _pitchapi_fetch_fn(connection, cast(PitchApiClient, client), competition_root)
                if provider == "pitchapi"
                else client.matches_by_date
            )
            return recover_provider_results(
                sync,
                fetch_fn,
                normalize,
                limit=args.limit,
                day=args.date,
                fixture_id=args.fixture_id,
                fixture_ids=fixture_ids,
                window=window,
                competition_root=competition_root,
            )

        steps.append((provider, run_provider))
    if _soccerway_enabled():

        def run_soccerway(connection: psycopg.Connection[Any]) -> dict[str, object]:
            sync, client = _soccerway_sync(connection, args.data_root, score_only=score_only)
            return recover_soccerway_results(
                sync,
                client,
                limit=args.limit,
                day=args.date,
                fixture_id=args.fixture_id,
                fixture_ids=fixture_ids,
                routes=tuple(getattr(args, "soccerway_route", ()) or ()),
                window=window,
                competition_root=competition_root,
                score_only=score_only,
            )

        steps.append(("soccerway", run_soccerway))
    if _soccervital_enabled():

        def run_soccervital(connection: psycopg.Connection[Any]) -> dict[str, object]:
            sync, client = _soccervital_sync(connection, args.data_root, score_only=score_only)
            return recover_soccervital_results(
                sync,
                client,
                limit=args.limit,
                day=args.date,
                fixture_id=args.fixture_id,
                fixture_ids=fixture_ids,
                window=window,
                competition_root=competition_root,
            )

        steps.append(("soccervital", run_soccervital))
    _maybe_add_btfscores_step(
        steps,
        args,
        window,
        competition_root,
        score_only=score_only,
        fixture_ids=fixture_ids,
    )
    api_key = os.environ.get("API_FOOTBALL_API_KEY", "")
    af_ids = api_football_fixture_ids if api_football_fixture_ids is not None else fixture_ids
    if api_key and (af_ids is None or len(af_ids) > 0):

        def run_api_football(connection: psycopg.Connection[Any]) -> dict[str, object]:
            product = _product_sync()(
                connection,
                ApiFootballClient(
                    api_key, request_budget=PostgresApiFootballBudget(args.database_url)
                ),
                args.data_root,
                MODEL_ARTIFACT_PATH,
            )
            refresh = OperationalProviderSync(
                connection, args.data_root, provider_code="api_football"
            )
            return recover_api_football_results(
                product,
                refresh,
                limit=args.limit,
                day=args.date,
                fixture_id=args.fixture_id,
                fixture_ids=af_ids,
                window_days=_api_football_recovery_window(),
                reserve=_api_football_recovery_reserve(),
                window=window,
                competition_root=competition_root,
                score_only=score_only,
            )

        steps.append(("api_football", run_api_football))
    return steps


def _reconcile_score_consensus(
    connection: psycopg.Connection[Any],
    fixtures: list[tuple[UUID, datetime, str]],
) -> dict[str, object]:
    try:
        from football.product.score_consensus import reconcile_consensus_for_fixtures

        return reconcile_consensus_for_fixtures(
            connection, [fid for fid, _, _ in fixtures], apply=True, allow_correction=False
        )
    except Exception as error:  # noqa: BLE001 - consensus error must never lose scores
        return {
            "applied": [],
            "corrected": [],
            "verification_needed": [],
            "error": str(error)[:200],
        }


def _apply_consensus_to_summary(summary: dict[str, object], consensus: dict[str, object]) -> None:
    consensus_applied = consensus.get("applied")
    if isinstance(consensus_applied, list) and consensus_applied:
        existing_rec = set(cast(list[str], summary.get("recovered_fixtures", [])))
        merged_rec = sorted(existing_rec | {str(fid) for fid in consensus_applied})
        summary["recovered_fixtures"] = merged_rec
        summary["recovered"] = len(merged_rec)
    summary["consensus"] = consensus


def _classify_score_refresh_repairs(
    connection: psycopg.Connection[Any],
    window: tuple[datetime, datetime],
    results: dict[str, object],
    args: argparse.Namespace,
    competition_root: UUID | None,
    *,
    consensus: dict[str, object] | None = None,
    fixture_ids: Sequence[UUID] | None = None,
) -> dict[str, object]:
    try:
        from football.product.score_refresh_repairs import build_repair_plan

        return build_repair_plan(
            connection,
            window,
            results,
            matchday=args.matchday,
            timezone=args.timezone,
            competition_root=competition_root,
            consensus=consensus,
            fixture_ids=fixture_ids,
        )
    except Exception as error:  # noqa: BLE001 - repair classification must never lose scores
        return {"actions": [], "manual_review": [], "classification_error": str(error)[:200]}


def _parse_fixture_ids(raw: str | None) -> list[UUID]:
    if not raw:
        return []
    parsed: list[UUID] = []
    seen: set[UUID] = set()
    for token in raw.split(","):
        cleaned = token.strip()
        if not cleaned:
            continue
        fid = UUID(cleaned)
        if fid not in seen:
            seen.add(fid)
            parsed.append(fid)
    return parsed


def _run_score_refresh_providers(
    args: argparse.Namespace,
    window: tuple[datetime, datetime],
    competition_root: UUID | None,
    remaining_after_prepass: Sequence[UUID],
    resolved_by_prepass: set[str],
    fixtures_count: int,
    errors: dict[str, str],
    timings: dict[str, float],
    report: Callable[[dict[str, object]], None],
) -> dict[str, object]:
    from football.product.result_recovery import RESOLVED
    from football.product.score_refresh import SCORE_ONLY, bind_write_scope

    wave1_steps = _recovery_steps(
        args,
        window,
        competition_root=competition_root,
        score_only=True,
        fixture_ids=remaining_after_prepass,
        api_football_fixture_ids=[],
    )
    has_api_football = bool(os.environ.get("API_FOOTBALL_API_KEY", ""))
    progress: dict[str, object] = {
        "phase": "PROVIDERS",
        "fixtures_in_scope": fixtures_count,
        "providers_total": len(wave1_steps) + (1 if has_api_football else 0),
        "providers_completed": 0,
    }
    report(progress)
    completed = 0
    lock = threading.Lock()

    def isolated(name: str, step: RecoveryStep) -> Callable[[], dict[str, object] | None]:
        def run() -> dict[str, object] | None:
            nonlocal completed
            begun = time.monotonic()
            with psycopg.connect(
                args.database_url, application_name=f"matchforge-score-refresh-{name}"
            ) as own:
                bind_write_scope(own, SCORE_ONLY)
                result = _run_sync_step(own, name, partial(step, own), errors)
            with lock:
                timings[f"provider:{name}"] = round(time.monotonic() - begun, 3)
                completed += 1
                report({**progress, "phase": "PROVIDERS", "providers_completed": completed})
            return result

        return run

    scheduled_wave1 = [(name, isolated(name, step)) for name, step in wave1_steps]
    if has_api_football:
        scheduled_wave1.append(
            ("api_football_import", lambda: {"loaded": _product_sync() is not None})
        )
    results = run_concurrently(scheduled_wave1)
    results.pop("api_football_import", None)

    resolved_so_far = set(resolved_by_prepass)
    for result in results.values():
        if isinstance(result, Mapping):
            rf = result.get("fixtures")
            if isinstance(rf, Mapping):
                resolved_so_far |= {f for f, o in rf.items() if o in RESOLVED}
    remaining_af = [fid for fid in remaining_after_prepass if str(fid) not in resolved_so_far]
    if has_api_football and remaining_af:
        af_steps = [
            (name, isolated(name, step))
            for name, step in _recovery_steps(
                args,
                window,
                competition_root=competition_root,
                score_only=True,
                fixture_ids=remaining_af,
            )
            if name == "api_football"
        ]
        results.update(run_concurrently(af_steps))
    report({**progress, "phase": "SUMMARY", "providers_completed": completed})
    return results


def _refresh_scores(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    """Score refresh for awaiting-result fixtures of one local matchday.

    Scores only: every session runs under the ``score_only`` write scope, and no
    identity reconciliation, duplicate consolidation, kickoff relocation, fixture
    discovery or competition alignment runs. Only the submitted Awaiting Results
    fixture IDs (revalidated against ``is_awaiting_result``) are processed; the
    refresh never falls back to all fixtures of the day.
    """
    if args.date is not None or args.fixture_id is not None:
        raise ValueError("--matchday cannot be combined with --date or --fixture-id")
    requested_ids = _parse_fixture_ids(getattr(args, "fixture_ids", None))
    if not requested_ids:
        raise ValueError("--matchday score refresh requires non-empty --fixture-ids")
    try:
        window = matchday_window(args.matchday, args.timezone)
    except (ValueError, LookupError) as error:
        raise ValueError(f"invalid time zone {args.timezone!r}") from error
    from football.product.score_refresh import (
        SCORE_ONLY,
        bind_write_scope,
        empty_refresh_summary,
        recover_from_retained_evidence,
        resolve_competition_root,
        select_eligible_awaiting_fixtures,
    )

    started = time.monotonic()
    timings: dict[str, float] = {}
    run_id = _sync_run_id()
    errors: dict[str, str] = {}

    def report(patch: dict[str, object]) -> None:
        if run_id is not None:
            merge_run_summary(args.database_url, run_id, {"progress": patch})

    def timed(name: str, since: float) -> float:
        now = time.monotonic()
        timings[name] = round(now - since, 3)
        return now

    mark = time.monotonic()
    bind_write_scope(connection, SCORE_ONLY)
    competition_root = resolve_competition_root(connection, getattr(args, "competition_id", None))
    fixtures, skipped_ids, fixture_names = select_eligible_awaiting_fixtures(
        connection, requested_ids, window=window, competition_root=competition_root
    )
    mark = timed("fixture_selection", mark)
    if not fixtures:
        summary = empty_refresh_summary(
            window,
            requested_count=len(requested_ids),
            skipped_count=len(skipped_ids),
            competition_root=competition_root,
        )
        timings["total"] = round(time.monotonic() - started, 3)
        summary["timings"] = timings
        return summary

    eligible_ids = [fid for fid, _, _ in fixtures]
    prepass = recover_from_retained_evidence(connection, fixtures)
    mark = timed("retained_evidence", mark)
    resolved_by_prepass = set(prepass["remediated_fixtures"])
    remaining_after_prepass = [fid for fid in eligible_ids if str(fid) not in resolved_by_prepass]

    if remaining_after_prepass:
        results = _run_score_refresh_providers(
            args,
            window,
            competition_root,
            remaining_after_prepass,
            resolved_by_prepass,
            len(fixtures),
            errors,
            timings,
            report,
        )
    else:
        results = {}
        report(
            {
                "phase": "SUMMARY",
                "fixtures_in_scope": len(fixtures),
                "providers_total": 0,
                "providers_completed": 0,
            }
        )
    mark = timed("providers", mark)
    consensus = _reconcile_score_consensus(connection, fixtures)
    mark = timed("consensus", mark)
    repair_plan = _classify_score_refresh_repairs(
        connection,
        window,
        results,
        args,
        competition_root,
        consensus=consensus,
        fixture_ids=eligible_ids,
    )
    mark = timed("repair_classification", mark)
    summary = refresh_summary(
        connection,
        window,
        results,
        errors,
        prepass=prepass,
        competition_root=competition_root,
        consensus=consensus,
        repair_plan=repair_plan,
        fixture_ids=eligible_ids,
        requested_count=len(requested_ids),
        skipped_count=len(skipped_ids),
        fixture_names=fixture_names,
    )
    _apply_consensus_to_summary(summary, consensus)
    if repair_plan:
        summary["repair_plan"] = repair_plan
    timed("summary", mark)
    timings["total"] = round(time.monotonic() - started, 3)
    summary["fixtures_in_scope"] = len(fixtures)
    summary["timings"] = timings
    return summary


def _resolve_duplicates(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    """Resolve Duplicates for one local matchday (``fixture_matchday_duplicates``)."""
    from football.product.fixture_matchday_duplicates import resolve_matchday

    try:
        ZoneInfo(args.timezone)
    except (ValueError, LookupError) as error:
        raise ValueError(f"invalid time zone {args.timezone!r}") from error
    competition_id = getattr(args, "competition_id", None)
    minutes = getattr(args, "governed_deletion_minutes", None)
    if not minutes and getattr(args, "to_date", None) is None:
        # The fixture-page action consolidates existing fixtures only. The nightly
        # sweep (with governed deletion) is administrative and keeps its own scope.
        from football.product.score_refresh import NO_NEW_IDENTITY, bind_write_scope

        bind_write_scope(connection, NO_NEW_IDENTITY)
    if getattr(args, "to_date", None) is not None:
        from football.product.fixture_matchday_duplicates import resolve_range

        result = resolve_range(connection, args.matchday, args.to_date)
    else:
        result = resolve_matchday(
            connection, args.matchday, args.timezone, competition_id=competition_id
        )
    connection.commit()
    result = {
        **result,
        "kickoff_reassessment": _reassess_kickoffs(
            connection, args, bool(minutes), competition_id=competition_id
        ),
    }
    if minutes:
        from football.product import fixture_deletion, matchday_integrity

        orphan_sweep = matchday_integrity.consolidate_reassigned_orphans(
            connection, fixture_ids=None, limit=500, apply=True, actor="system:nightly-orphan-sweep"
        )
        connection.commit()
        result = {
            **result,
            "reassigned_orphan_sweep": {
                "examined": len(orphan_sweep),
                "consolidated": sum(1 for item in orphan_sweep if item["applied"]),
            },
            "coverage_gap_repair": _repair_coverage_gaps(connection, args.data_root),
            "governed_deletion": fixture_deletion.run_cycle(
                connection, args.data_root, budget=timedelta(minutes=minutes)
            ),
        }
    return result


def _repair_coverage_gaps(
    connection: psycopg.Connection[Any], data_root: Path
) -> dict[str, object]:
    """Replay eligible held observations and discover unmatched external fixtures."""
    from football.product import competition_redirects
    from football.product.external_match_recovery import recover
    from football.product.mapping_convergence import converge_all_providers
    from football.product.provider_coverage_recovery import repair_provider_coverage_gaps

    sw_coverage_repair = repair_provider_coverage_gaps(
        connection, data_root, provider="soccerway", limit=25, budget_seconds=90
    )
    aliases = _refresh_identity_aliases(connection)
    convergence = converge_all_providers(connection, data_root, limit=200)
    # Proven competition copies first, so recovery sees their fixtures as one competition.
    redirects = competition_redirects.record_proven_copies(connection)
    external_discovery = recover(connection, data_root, limit=200, budget=timedelta(minutes=10))
    fotmob_remediation: dict[str, object] = {}
    if os.environ.get("MATCHFORGE_FOTMOB_ENABLED", "false") == "true":
        from football.product.fotmob_details import (
            audit_fotmob_coach_integrity,
            backfill_fotmob_coach_observations,
            recover_fotmob_details,
            remediate_fotmob_backlog,
        )
        from football.product.fotmob_discovery import discover_fixture_first
        from football.product.operational_provider_sync import OperationalProviderSync

        fm_sync = OperationalProviderSync(
            connection, data_root, provider_code="fotmob", season_calendar_inference=True
        )
        fm_client = _live_fotmob_client(connection, yield_to_live=True)
        fotmob_remediation = {
            "backlog": remediate_fotmob_backlog(fm_sync, limit=50),
            "fixture_discovery": discover_fixture_first(fm_sync, fm_client, limit=25),
            "enrichment": recover_fotmob_details(fm_sync, fm_client, limit=25),
            "coach_backfill": backfill_fotmob_coach_observations(connection, limit=200),
            "coach_audit": audit_fotmob_coach_integrity(connection),
        }
    connection.commit()
    return {
        "soccerway_repair": sw_coverage_repair.get("soccerway_repair"),
        "soccerway_coverage_repair": sw_coverage_repair,
        "identity_aliases": aliases,
        "mapping_convergence": convergence,
        "competition_redirects": redirects,
        "external_discovery": external_discovery,
        "fotmob_remediation": fotmob_remediation,
    }


def _run_soccerway_standings(args: argparse.Namespace) -> int:
    from football.product.soccerway_standings import (
        plan_standings_recovery,
        recover_standings,
        standings_coverage_report,
        sync_soccerway_standings,
    )

    try:
        with psycopg.connect(args.database_url, autocommit=True) as connection:
            if args.report:
                summary = standings_coverage_report(connection)
            elif getattr(args, "dry_run", False):
                summary = plan_standings_recovery(
                    connection,
                    limit=None if args.all else args.limit,
                    competition=args.competition,
                )
            elif getattr(args, "recover", False):
                sw_client: SoccerwayClient | None = None
                try:
                    require_provider_permission(connection, "soccerway")
                    sw_client = SoccerwayClient(SoccerwaySource())
                except ProviderSuspendedError:
                    sw_client = None
                api_key = os.environ.get("API_FOOTBALL_API_KEY", "").strip()
                af_client = (
                    ApiFootballClient(
                        api_key, request_budget=PostgresApiFootballBudget(args.database_url)
                    )
                    if api_key
                    else None
                )
                fd_token = os.environ.get("FOOTBALL_DATA_DOT_ORG_API_TOKEN", "").strip()
                fd_client = FootballDataOrgClient(fd_token) if fd_token else None
                summary = recover_standings(
                    connection,
                    soccerway_client=sw_client,
                    api_football_client=af_client,
                    football_data_client=fd_client,
                    data_root=args.data_root,
                    limit=None if args.all else args.limit,
                    competition=args.competition,
                    delay_seconds=max(0, args.delay_ms) / 1000.0,
                )
            else:
                require_provider_permission(connection, "soccerway")
                client = SoccerwayClient(SoccerwaySource())
                summary = sync_soccerway_standings(
                    connection,
                    client,
                    competition=args.competition,
                    limit=None if args.all else args.limit,
                    force=args.force,
                    delay_seconds=max(0, args.delay_ms) / 1000.0,
                )
    except _DATA_OPERATION_ERRORS as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(summary, sort_keys=True, default=str))
    return 0


def _run_standings_snapshot_backfill(args: argparse.Namespace) -> int:
    from football.product.standings_backfill import backfill_standings_from_source_snapshots

    with psycopg.connect(args.database_url) as connection:
        summary = backfill_standings_from_source_snapshots(
            connection,
            args.data_root,
            limit=args.limit,
            update_latest=not args.no_update_latest,
        )
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


def _sync_one_competition_standings(
    sync: ProductSync,
    client: ApiFootballClient,
    *,
    api_key: str,
    history_fallback: FootballDataOrgClient | None,
    comp_id: UUID,
    comp_name: str,
    league_id: int,
    season: int,
    force: bool,
    summary: dict[str, Any],
) -> None:
    from football.product.identity_crosswalks import FOOTBALL_DATA_COMPETITIONS

    if not force and sync._has_fresh_standings_snapshot(league_id, season):
        summary["skipped_fresh"] += 1
        return
    standings_response = None
    if api_key:
        try:
            standings_response = client.standings(league_id, season)
        except ApiFootballError as exc:
            summary["errors"].append(f"{comp_name} (api_football): {exc}")
    if standings_response is not None and standings_response.rows:
        snap_id = sync._record_response(f"standings-{league_id}-{season}", standings_response)
        stored = sync._store_standings(
            standings_response.rows, snap_id, standings_response.fetched_at
        )
        if stored > 0:
            summary["competitions_updated"] += 1
            summary["rows_stored"] += stored
        return
    if history_fallback is not None and league_id in FOOTBALL_DATA_COMPETITIONS:
        try:
            fb = sync._fallback_standings(league_id, season)
        except FootballDataOrgError as exc:
            summary["errors"].append(f"{comp_name} (football_data_org): {exc}")
            fb = None
        if fb is not None and fb.rows:
            snap_id = sync._record_fallback_response(f"standings-{league_id}-{season}", fb)
            stored = sync._store_fallback_standings(
                fb.rows, comp_id, snap_id, fb.fetched_at, season_label=str(season)
            )
            if stored > 0:
                summary["competitions_updated"] += 1
                summary["rows_stored"] += stored


def _run_sync_standings(args: argparse.Namespace) -> int:
    api_key = os.environ.get("API_FOOTBALL_API_KEY", "").strip()
    fallback_token = os.environ.get("FOOTBALL_DATA_DOT_ORG_API_TOKEN", "").strip()
    if not api_key and not fallback_token:
        raise SystemExit(
            "API_FOOTBALL_API_KEY or FOOTBALL_DATA_DOT_ORG_API_TOKEN is required for sync-standings"
        )
    history_fallback = FootballDataOrgClient(fallback_token) if fallback_token else None
    client = (
        ApiFootballClient(api_key, request_budget=PostgresApiFootballBudget(args.database_url))
        if api_key
        else ApiFootballClient("unused-when-fallback-only")
    )

    with psycopg.connect(args.database_url) as connection:
        sync = _product_sync()(
            connection,
            client,
            args.data_root,
            MODEL_ARTIFACT_PATH,
            history_fallback,
        )
        filters = [
            "f.kickoff_at >= clock_timestamp() - interval '7 days'",
            "f.kickoff_at <= clock_timestamp() + interval '14 days'",
            "c.competition_type IN ('LEAGUE', 'CUP')",
        ]
        params: list[Any] = []
        if args.competition:
            filters.append("(c.name ILIKE %s OR c.competition_id::text = %s)")
            params.extend([f"%{args.competition}%", args.competition])
        rows = connection.execute(
            f"""
            SELECT DISTINCT
                c.competition_id,
                c.name,
                c.season_label,
                cpm.provider_competition_id
            FROM football.product_competitions c
            JOIN football.product_fixtures f ON f.competition_id = c.competition_id
            JOIN football.competition_provider_mappings cpm
              ON football.product_competition_root(cpm.competition_id) = c.competition_id
            JOIN football.providers p ON p.id = cpm.provider_id
            WHERE p.code = 'api_football'
              AND cpm.valid_to IS NULL
              AND {" AND ".join(filters)}
            ORDER BY c.name
            LIMIT %s
            """,
            [*params, args.limit],
        ).fetchall()

        summary: dict[str, Any] = {
            "competitions_scanned": len(rows),
            "competitions_updated": 0,
            "rows_stored": 0,
            "skipped_fresh": 0,
            "errors": [],
        }
        for comp_id, comp_name, season_label, raw_league_id in rows:
            if not str(raw_league_id).isdecimal():
                continue
            season = args.season or (
                int(str(season_label)[:4])
                if len(str(season_label)) >= 4 and str(season_label)[:4].isdecimal()
                else datetime.now(UTC).year
            )
            _sync_one_competition_standings(
                sync,
                client,
                api_key=api_key,
                history_fallback=history_fallback,
                comp_id=comp_id,
                comp_name=comp_name,
                league_id=int(raw_league_id),
                season=season,
                force=args.force,
                summary=summary,
            )
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


def _run_fotmob_remediation_command(args: argparse.Namespace) -> int:
    from football.product.fotmob_details import (
        audit_fotmob_coach_integrity,
        backfill_fotmob_coach_observations,
        recover_fotmob_details,
        remediate_fotmob_backlog,
    )
    from football.product.operational_provider_sync import OperationalProviderSync

    summary: dict[str, Any]
    with psycopg.connect(args.database_url) as connection:
        sync = OperationalProviderSync(
            connection, args.data_root, provider_code="fotmob", season_calendar_inference=True
        )
        if args.command == "fotmob-enrich-backfill":
            summary = recover_fotmob_details(
                sync, _live_fotmob_client(connection), limit=args.limit
            )
        elif args.command == "fotmob-backlog-remediate":
            summary = remediate_fotmob_backlog(sync, limit=args.limit)
        else:
            summary = {
                "backfill": backfill_fotmob_coach_observations(connection, limit=args.limit),
                "audit": audit_fotmob_coach_integrity(connection),
            }
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


def _run_coverage_audit(args: argparse.Namespace) -> int:
    from football.product.provider_coverage_audit import CoverageAuditScope, run_coverage_audit

    from_date = args.from_date or args.date
    to_date = args.to_date or args.date
    scope = CoverageAuditScope(
        provider=args.provider,
        from_date=from_date,
        to_date=to_date,
        timezone=args.timezone,
        country=args.country,
        competition=args.competition,
        season=args.season,
        stage=args.stage,
        status=args.status,
    )
    with psycopg.connect(args.database_url) as connection:
        summary = run_coverage_audit(connection, scope, persist=not args.no_persist)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


def _run_coverage_repair(args: argparse.Namespace) -> int:
    from football.product.provider_coverage_recovery import repair_provider_coverage_gaps

    from_date = args.from_date or args.date
    to_date = args.to_date or args.date
    with psycopg.connect(args.database_url) as connection:
        summary = repair_provider_coverage_gaps(
            connection,
            args.data_root,
            provider=args.provider,
            from_date=from_date,
            to_date=to_date,
            limit=args.limit,
            budget_seconds=args.budget_seconds,
            retry_only=(args.command == "retry-recoverable-mappings"),
        )
    print(json.dumps(summary, sort_keys=True))
    return 0


def _run_materialize_enrichment(args: argparse.Namespace) -> int:
    from football.product.enrichment_materialization import (
        audit_lineup_materialization,
        materialize_retained_lineups,
    )
    from football.product.provider_admission import provider_permission

    providers = ("fotmob", "soccerway") if args.provider == "all" else (args.provider,)
    summary: dict[str, Any] = {}
    with psycopg.connect(args.database_url) as connection:
        for provider in providers:
            permission = provider_permission(connection, provider, "CANONICAL")
            connection.commit()
            if not permission.allows("FULL"):
                summary[provider] = {"skipped_reason": f"DISABLED_{permission.level}"}
                continue
            summary[provider] = materialize_retained_lineups(
                connection, provider_code=provider, limit=args.limit
            )
        summary["audit"] = audit_lineup_materialization(
            connection, provider_code=None if args.provider == "all" else args.provider
        )
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


def _reassess_kickoffs(
    connection: psycopg.Connection[Any],
    args: argparse.Namespace,
    census: bool,
    *,
    competition_id: UUID | None = None,
) -> dict[str, int]:
    """Kickoffs the evidence now decides (#910): the matchday's, or every served
    fixture's on the nightly run, so a wrongly dated fixture anywhere in history is
    corrected once its in-play or final reports agree."""
    from football.product.fixture_kickoff_authority import reassess_kickoffs
    from football.product.score_refresh import resolve_competition_root

    competition_root = resolve_competition_root(connection, competition_id)
    if census:
        outcomes = reassess_kickoffs(connection, limit=100000)
    else:
        start = datetime.combine(args.matchday, datetime.min.time(), ZoneInfo(args.timezone))
        last = getattr(args, "to_date", None) or args.matchday
        end = datetime.combine(last, datetime.min.time(), ZoneInfo(args.timezone))
        outcomes = reassess_kickoffs(
            connection, start=start, end=end + timedelta(days=1), competition_root=competition_root
        )
    connection.commit()
    return {
        "candidates": len(outcomes),
        "corrected": sum(1 for o in outcomes if o["applied"]),
        "refused": sum(1 for o in outcomes if o.get("refusal")),
        "inconclusive": sum(1 for o in outcomes if o["status"] == "INCONCLUSIVE"),
    }


def _correct_fixture_dates(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    """Correct Fixture Dates for one local matchday (``fixture_date_correction``).

    It may move and consolidate existing fixtures but never creates an identity."""
    from football.product.fixture_date_correction import correct_matchday_dates
    from football.product.score_refresh import NO_NEW_IDENTITY, bind_write_scope

    try:
        ZoneInfo(args.timezone)
    except (ValueError, LookupError) as error:
        raise ValueError(f"invalid time zone {args.timezone!r}") from error
    bind_write_scope(connection, NO_NEW_IDENTITY)
    return correct_matchday_dates(
        connection,
        args.matchday,
        args.timezone,
        competition_id=getattr(args, "competition_id", None),
        apply=not getattr(args, "dry_run", False),
        query_providers=not getattr(args, "no_provider_query", False),
        data_root=getattr(args, "data_root", None),
    )


def _global_reconciliation(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    """Checkpointed global fixture date correction and duplicate reconciliation."""
    from football.product.global_reconciliation import run_global_reconciliation

    return run_global_reconciliation(
        connection,
        checkpoint_path=getattr(args, "checkpoint", None),
        batch_days=getattr(args, "batch_days", 10),
        apply=not getattr(args, "dry_run", False),
        verify=bool(getattr(args, "verify", False)),
        lookback_days=getattr(args, "lookback_days", 30),
        lookahead_days=getattr(args, "lookahead_days", 14),
    )


def _remediate_matchday_integrity(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    """Bounded system-wide remediation of reassigned orphans and retained observations."""
    from football.product import coach_enrichment, matchday_integrity, soccerway_details

    limit = getattr(args, "limit", 500)
    apply = not getattr(args, "dry_run", False)
    result = matchday_integrity.sweep_system_wide(connection, limit=limit, apply=apply)
    backfill = (
        soccerway_details.backfill_soccerway_coach_observations(connection, limit=min(limit, 500))
        if apply
        else {"checked": 0, "inserted": 0}
    )
    result["coach_enrichment"] = {
        "backfill": backfill,
        "audit": coach_enrichment.audit_coach_identity_integrity(connection),
    }
    return result


def _fixture_deletion(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    """Prepare, execute an authorized manifest, or run the automatic cycle."""
    from football.product import fixture_deletion

    if args.cycle:
        budget = timedelta(minutes=args.budget_minutes) if args.budget_minutes else None
        return fixture_deletion.run_cycle(
            connection, args.data_root, limit=args.limit, rounds=args.rounds, budget=budget
        )
    if args.execute:
        return fixture_deletion.execute(connection, args.execute)
    if args.prepare:
        result = fixture_deletion.prepare(connection, args.data_root, args.limit)
        connection.commit()
        return result
    manifest = fixture_deletion.build_manifest(connection, args.limit)
    return {
        key: manifest[key]
        for key in ("manifest_sha256", "tables", "hidden", "retained_records", "retained_reasons")
    } | {"fixtures": len(manifest["fixtures"])}


def _duplicate_submit(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    from football.product import fixture_duplicate_reports as duplicates

    payload = json.loads(args.payload)
    if args.operation == "duplicate_reverse":
        return duplicates.reverse(connection, payload, args.actor, lock_wait_seconds=None)
    return duplicates.submit(connection, payload, args.actor, lock_wait_seconds=None)


_DATA_OPERATIONS: dict[
    str, Callable[[psycopg.Connection[Any], argparse.Namespace], dict[str, object]]
] = {
    "backfill-openfootball": lambda connection, args: _openfootball(connection, args),
    "backfill-football-data-uk": lambda connection, args: _football_data_uk(connection, args),
    "backfill-history": lambda connection, args: _history_backfill(connection, args),
    "recover-results": lambda connection, args: _recover_results(connection, args),
    "resolve-duplicates": lambda connection, args: _resolve_duplicates(connection, args),
    "correct-fixture-dates": lambda connection, args: _correct_fixture_dates(connection, args),
    "global-reconciliation": lambda connection, args: _global_reconciliation(connection, args),
    "remediate-matchday-integrity": lambda connection, args: _remediate_matchday_integrity(
        connection, args
    ),
    "duplicate-submit": lambda connection, args: _duplicate_submit(connection, args),
    "fixture-deletion": lambda connection, args: _fixture_deletion(connection, args),
    "soccerway-backfill": lambda connection, args: _soccerway_backfill(connection, args),
    "soccerway-live": lambda connection, args: _soccerway_live(connection, args),
    "soccerway-fixtures": lambda connection, args: _soccerway_fixtures(connection, args),
    "soccervital-sync": lambda connection, args: _soccervital_sync_cmd(connection, args),
    "soccervital-live": lambda connection, args: _soccervital_live_cmd(connection, args),
    "repair-soccervital-events": lambda connection, args: _repair_soccervital_events_cmd(
        connection, args
    ),
    "btfscores-sync": lambda connection, args: _btfscores_sync_cmd(connection, args),
    "btfscores-live": lambda connection, args: _btfscores_live_cmd(connection, args),
}


def _btfscores_enabled() -> bool:
    return os.environ.get("MATCHFORGE_BTFSCORES_ENABLED", "true").strip().lower() != "false"


def _btfscores_sync(
    connection: psycopg.Connection[Any],
    data_root: Path,
    *,
    score_only: bool = False,
) -> tuple[OperationalProviderSync, Any]:
    from football.providers.btfscores import BTFScoresClient

    if not _btfscores_enabled():
        raise ValueError("BTFScores is disabled (MATCHFORGE_BTFSCORES_ENABLED=false)")
    require_provider_permission(connection, "btfscores")
    connection.commit()
    budget = HistoryRequestBudget(connection, "btfscores", historical=False, yield_to_live=False)
    sync = OperationalProviderSync(
        connection,
        data_root,
        provider_code="btfscores",
        minimum_interval_seconds=1.0,
        score_only=score_only,
    )
    return sync, BTFScoresClient(budget=budget)


def _btfscores_sync_cmd(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    today = datetime.now(UTC).date()
    through_date = args.date or (today + timedelta(days=1))
    from_date = args.from_date or (args.date or (today - timedelta(days=1)))
    sync, client = _btfscores_sync(connection, args.data_root)
    return sync_btfscores(
        sync,
        client,
        from_date,
        through_date,
        mode=args.mode,
        details_limit=args.details_limit,
    )


def _btfscores_live_cmd(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    sync, client = _btfscores_sync(connection, args.data_root)
    summary = sync_btfscores_live(
        sync,
        client,
        max_polls=args.max_polls,
        details_limit=args.details_limit,
    )
    return {
        "provider": summary.provider,
        "polls": summary.polls,
        "deltas_applied": summary.deltas_applied,
        "events_stored": summary.events_stored,
        "stopped_reason": summary.stopped_reason,
        "counts": summary.counts,
    }


def _soccervital_enabled() -> bool:
    return os.environ.get("MATCHFORGE_SOCCERVITAL_ENABLED", "true").strip().lower() != "false"


def _soccervital_sync(
    connection: psycopg.Connection[Any], data_root: Path, *, score_only: bool = False
) -> tuple[OperationalProviderSync, SoccervitalClient]:
    if not _soccervital_enabled():
        raise ValueError("SoccerVital is disabled (MATCHFORGE_SOCCERVITAL_ENABLED=false)")
    require_provider_permission(connection, "soccervital")
    connection.commit()
    budget = HistoryRequestBudget(connection, "soccervital", historical=False, yield_to_live=False)
    sync = OperationalProviderSync(
        connection,
        data_root,
        provider_code="soccervital",
        minimum_interval_seconds=1.0,
        score_only=score_only,
    )
    return sync, SoccervitalClient(request_budget=budget)


def _soccervital_sync_cmd(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    today = datetime.now(UTC).date()
    through_date = args.date or (today + timedelta(days=1))
    from_date = args.from_date or (args.date or (today - timedelta(days=1)))
    sync, client = _soccervital_sync(connection, args.data_root)
    if args.mode == "post_match":
        return run_post_match(sync, client)
    return sync_soccervital(
        sync,
        client,
        from_date,
        through_date,
        mode=args.mode,
        details_limit=args.details_limit,
        live_details_limit=args.live_details_limit,
    )


def _soccervital_live_cmd(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    sync, client = _soccervital_sync(connection, args.data_root)
    return run_soccervital_live(
        sync,
        client,
        live_details_limit=args.live_details_limit,
    )


def _repair_soccervital_events_cmd(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    from football.product.soccervital_event_repair import run_repair

    return run_repair(
        connection,
        apply=bool(args.apply),
        batch_size=int(args.batch_size),
        scope=str(args.scope),
    )


# Soccerway pages are fetched politely: at most one request every two seconds.
SOCCERWAY_MIN_INTERVAL_SECONDS = 2.0
# The backfill ceiling can never ask for more than that spacing allows.
MAX_BACKFILL_REQUESTS_PER_HOUR = int(3600 / SOCCERWAY_MIN_INTERVAL_SECONDS)


def _soccerway_sync(
    connection: psycopg.Connection[Any],
    data_root: Path,
    *,
    historical: bool = False,
    score_only: bool = False,
) -> tuple[OperationalProviderSync, SoccerwayClient]:
    if not _soccerway_enabled():
        raise ValueError("Soccerway is disabled (MATCHFORGE_SOCCERWAY_ENABLED=false)")
    require_provider_permission(connection, "soccerway")
    connection.commit()
    sync = OperationalProviderSync(
        connection,
        data_root,
        provider_code="soccerway",
        minimum_interval_seconds=SOCCERWAY_MIN_INTERVAL_SECONDS,
        score_only=score_only,
    )
    # The live and backfill workers have separate lanes and share the provider's cooldown.
    budget = HistoryRequestBudget(
        connection, "soccerway", historical=historical, yield_to_live=False
    )

    def before_request() -> None:
        # Every Soccerway session already ends cleanly on HistoryDeferred, so a decision
        # taken during a run stops it before its next request.
        try:
            require_provider_permission(connection, "soccerway")
        except ProviderSuspendedError as refused:
            raise HistoryDeferred(PROVIDER_NOT_PERMITTED, datetime.now(UTC)) from refused
        sync.pacer.wait()
        budget.before_request()

    return sync, SoccerwayClient(
        SoccerwaySource(request_guard=before_request, http_error_observer=budget.record_http_error)
    )


_NOT_PERMITTED_ISSUE = "Soccerway stopped: a provider decision no longer permits fetching."


def _soccerway_dates(args: argparse.Namespace) -> tuple[date, date] | None:
    if args.date is None:
        if args.from_date is not None:
            raise ValueError("date is required with from_date")
        return None
    first = args.from_date or args.date
    if first > args.date:
        raise ValueError("from_date must not be after date")
    return first, args.date


def _require_manual_soccerway_backfill(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> None:
    """Enforce the permanent manual-only Soccerway backfill policy at worker execution."""
    if getattr(args, "yield_to_manual", False):
        raise ValueError("automatic Soccerway historical backfill is disabled (manual-only policy)")
    sync_run_id = _sync_run_id()
    if sync_run_id is not None:
        if not getattr(args, "manual", False):
            raise ValueError(
                "automatic Soccerway historical backfill is disabled (manual-only policy)"
            )
        row = connection.execute(
            """SELECT coalesce(parameters->>'soccerway_manual', 'false') = 'true'
               FROM football.product_sync_runs WHERE run_id = %s""",
            (sync_run_id,),
        ).fetchone()
        connection.commit()
        if not row or not row[0]:
            raise ValueError(
                "automatic Soccerway historical backfill is disabled (manual-only policy)"
            )
        return
    if not getattr(args, "manual", False) and args.date is None and not args.full_history:
        raise ValueError(
            "Soccerway historical backfill is manual-only; "
            "pass --manual with --date or --full-history"
        )


def _soccerway_backfill(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    """SOCCERWAY_BACKFILL: manual-only historical backfill on its own lane (#505)."""
    _require_manual_soccerway_backfill(connection, args)
    if not 1 <= args.requests_per_hour <= MAX_BACKFILL_REQUESTS_PER_HOUR:
        raise ValueError(
            "MATCHFORGE_SOCCERWAY_BACKFILL_REQUESTS_PER_HOUR must be between 1 and "
            f"{MAX_BACKFILL_REQUESTS_PER_HOUR}"
        )
    dates = _soccerway_dates(args)
    today = datetime.now(UTC).date()
    if dates and (args.full_history or dates[1] > today + timedelta(days=SOCCERWAY_DAY_WINDOW)):
        raise ValueError(
            f"dates must end within {SOCCERWAY_DAY_WINDOW} days after today (UTC) "
            "and cannot accompany --full-history"
        )
    sync, client = _soccerway_sync(connection, args.data_root, historical=True)
    _with_progress(sync, args.database_url)
    acquisition: dict[str, object] | None = None
    in_listing_window = dates is not None and bool(acquisition_days(today, dates))
    if in_listing_window or (dates is None and not _soccerway_fixture_lane()):
        # Only read daily listings when the requested range intersects Soccerway's
        # daily listing window (or when full history runs without a fixture lane).
        sync.progress("Acquiring Soccerway daily fixtures")
        acquisition = acquire_soccerway_fixtures(
            sync, client, dates=dates, forced=dates is not None
        )
    history_dates = None if dates is None else (dates[0], min(dates[1], today))
    if history_dates is not None and history_dates[0] > history_dates[1]:
        return {
            "mode": "FIXTURE_ACQUISITION",
            "ended": "COMPLETED",
            "fixture_acquisition": acquisition,
        }
    catalog = (
        refresh_soccerway_catalog(sync, client)
        if dates is None and args.max_requests is None
        else None
    )
    summary = backfill_soccerway_history(
        sync,
        client,
        requests_per_hour=args.requests_per_hour,
        seconds=max(1.0, min(args.seconds, 3500.0)),
        max_requests=None if args.max_requests is None else max(1, args.max_requests),
        dates=history_dates,
        yield_to_manual=False,
        previous_spacing=_soccerway_backfill_spacing(connection),
    )
    summary["fixture_acquisition"] = acquisition
    if catalog is not None:
        summary["discovery_catalog"] = catalog
    if summary["ended"] in {"PROVIDER_RETRY_AFTER", "PROVIDER_BUDGET_EXHAUSTED"}:
        summary.update(status="FAILED", issue="Soccerway deferred by the shared provider budget.")
    elif summary["ended"] == PROVIDER_NOT_PERMITTED:
        summary.update(status="FAILED", issue=_NOT_PERMITTED_ISSUE)
    elif summary["ended"] in {"SOCCERWAY_HTTP_403", "SOCCERWAY_HTTP_429"}:
        summary.update(
            status="FAILED",
            issue="Soccerway rate-limited this backfill. Check the cooldown before trying again.",
        )
    return summary


def _soccerway_fixtures(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    """SOCCERWAY_FIXTURES: current, upcoming or selected-date fixtures on their own
    lane (#910), apart from historical backfill, identity work and Full Sync."""
    dates = _soccerway_dates(args)
    today = datetime.now(UTC).date()
    if dates and dates[1] > today + timedelta(days=SOCCERWAY_DAY_WINDOW):
        raise ValueError(f"dates must end within {SOCCERWAY_DAY_WINDOW} days after today (UTC)")
    sync, client = _soccerway_sync(connection, args.data_root)
    _with_progress(sync, args.database_url)
    sync.progress("Acquiring Soccerway fixtures")
    acquisition = acquire_soccerway_fixtures(
        sync,
        client,
        dates=dates,
        forced=dates is not None,
        incremental=bool(getattr(args, "incremental", False)),
    )
    return {"mode": "FIXTURE_ACQUISITION", "ended": "COMPLETED", "fixture_acquisition": acquisition}


def _soccerway_fixture_lane() -> bool:
    """Whether SOCCERWAY_FIXTURES runs on its own schedule (the API's
    MATCHFORGE_SOCCERWAY_FIXTURES_INTERVAL, default fifteen minutes). The
    backfills then leave current and upcoming fixtures to it, and Full Sync leaves it the
    days after tomorrow."""
    interval = os.environ.get("MATCHFORGE_SOCCERWAY_FIXTURES_INTERVAL", "15m").strip()
    return _soccerway_enabled() and interval not in {"0", "0s", "0m", "0h"}


def _soccerway_backfill_spacing(connection: psycopg.Connection[Any]) -> float:
    """Carry spacing forward only after recent HTTP 403/429 throttling."""
    row = connection.execute(
        """SELECT summary->'pacing'->>'spacing_seconds'
           FROM football.product_sync_runs
           WHERE sync_type='SOCCERWAY_BACKFILL' AND started_at IS NOT NULL
             AND finished_at IS NOT NULL
             AND finished_at >= clock_timestamp() - interval '1 hour'
             AND summary->>'ended' IN ('SOCCERWAY_HTTP_403','SOCCERWAY_HTTP_429')
           ORDER BY finished_at DESC LIMIT 1"""
    ).fetchone()
    connection.commit()
    return float(row[0]) if row and row[0] is not None else 0.0


def _soccerway_live(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    """SOCCERWAY_LIVE: a primary live provider with continuous sessions (#505)."""
    sync, client = _soccerway_sync(connection, args.data_root)
    _with_progress(sync, args.database_url)
    fallback = os.environ.get("MATCHFORGE_SOCCERWAY_LIVE_FALLBACK_AFTER_SECONDS", "150")
    summary = run_soccerway_live(
        sync,
        client,
        mode=args.mode,
        dates=_soccerway_dates(args),
        fallback_after=timedelta(seconds=int(fallback)),
        seconds=max(0.0, min(args.seconds, float(MAX_LIVE_SECONDS))),
    )
    if summary["ended"] in {"PROVIDER_RETRY_AFTER", "PROVIDER_BUDGET_EXHAUSTED"}:
        summary.update(status="FAILED", issue="Soccerway deferred by the shared provider budget.")
    elif summary["ended"] == PROVIDER_NOT_PERMITTED:
        summary.update(status="FAILED", issue=_NOT_PERMITTED_ISSUE)
    elif summary["ended"] == "LISTING_UNAVAILABLE":
        summary.update(status="FAILED", issue="The Soccerway live fixture listing request failed.")
    elif summary["ended"] in {"SOCCERWAY_LIVE_FAILING", "TARGETS_NOT_LISTED"}:
        summary.update(
            status="FAILED",
            issue="Soccerway live feed could not supply the selected current fixtures.",
        )
    return summary


def _soccerway_enabled() -> bool:
    """Soccerway recovery runs unless an operator turns it off."""
    return os.environ.get("MATCHFORGE_SOCCERWAY_ENABLED", "true") != "false"


def _recovery_provider_configuration() -> dict[str, dict[str, object]]:
    """Effective worker configuration per recovery provider; never a secret value."""
    window = _api_football_recovery_window()
    return {
        "fotmob": {"enabled": os.environ.get("MATCHFORGE_FOTMOB_ENABLED") == "true"},
        "pitchapi": {"enabled": os.environ.get("MATCHFORGE_PITCHAPI_ENABLED") == "true"},
        "soccerway": {"enabled": _soccerway_enabled()},
        "api_football": {
            "enabled": bool(os.environ.get("API_FOOTBALL_API_KEY")),
            "credential_present": bool(os.environ.get("API_FOOTBALL_API_KEY")),
            "request_window_days": "all" if window is None else window,
            "live_sync_reserve": _api_football_recovery_reserve(),
        },
    }


def _run_competition_geography(args: argparse.Namespace) -> int:
    try:
        with psycopg.connect(args.database_url) as connection:
            result = refresh_competition_geography(connection, args.data_root, args.provider)
    except _DATA_OPERATION_ERRORS as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 1 if result["invalid_snapshots"] else 0


def _refresh_identity_aliases(connection: psycopg.Connection[Any]) -> dict[str, object]:
    """Register the competition and team names current evidence proves. It runs in its own
    transaction, so a failure changes nothing and never stops the caller."""
    try:
        return refresh_identity_aliases(connection)
    except Exception as error:
        return {"error": f"{type(error).__name__}: {error}"[:500]}


def _converge_mappings(connection: psycopg.Connection[Any], data_root: Path) -> dict[str, object]:
    """Bind held natives of every provider to fixtures admitted since; never fails the sync."""
    try:
        return {
            "identity_aliases": _refresh_identity_aliases(connection),
            **converge_all_providers(connection, data_root),
        }
    except Exception as error:
        connection.rollback()
        return {"error": f"{type(error).__name__}: {error}"[:500]}


def _repair_mappings(
    connection: psycopg.Connection[Any], data_root: Path, provider: str
) -> dict[str, object]:
    """Reassess held natives from retained evidence before any request, so a provider
    refusing access does not stop identity repair (V3 R08_ID)."""
    try:
        return repair_retained_mappings(
            OperationalProviderSync(connection, data_root, provider_code=provider)
        )
    except Exception as error:
        # Reassessment never blocks acquisition; the run summary keeps the error.
        connection.rollback()
        return {"error": f"{type(error).__name__}: {error}"[:500]}


def _run_operational_provider_sync(args: argparse.Namespace) -> int:
    from_date = args.from_date or args.date
    try:
        with psycopg.connect(args.database_url) as connection:
            stale_after = int(os.environ.get("MATCHFORGE_LIVE_STALE_AFTER_SECONDS", "180"))
            minimum_interval = float(
                os.environ.get("MATCHFORGE_PROVIDER_MIN_INTERVAL_SECONDS", "1")
            )
            provider = "fotmob" if args.command == "fotmob-sync" else "pitchapi"
            repair = _repair_mappings(connection, args.data_root, provider)
            if args.command == "fotmob-sync":
                result = _with_progress(
                    OperationalProviderSync(
                        connection,
                        args.data_root,
                        provider_code="fotmob",
                        stale_after_seconds=stale_after,
                        minimum_interval_seconds=minimum_interval,
                    ),
                    args.database_url,
                ).sync_fotmob(
                    _live_fotmob_client(connection),
                    from_date,
                    args.date,
                    details_limit=args.details_limit,
                    live_details_limit=args.live_details_limit,
                    competition_id=args.competition,
                )
            else:
                live_settings = _pitchapi_live_settings()
                result = _with_progress(
                    OperationalProviderSync(
                        connection,
                        args.data_root,
                        provider_code="pitchapi",
                        stale_after_seconds=stale_after,
                        minimum_interval_seconds=minimum_interval,
                    ),
                    args.database_url,
                ).sync_pitchapi(
                    _live_pitchapi_client(connection),
                    from_date,
                    args.date,
                    details_limit=args.details_limit,
                    live_details_limit=args.live_details_limit,
                    competition_id=args.competition,
                    # A live request is never retried: each one spends the key allowance.
                    live_client=_live_pitchapi_client(connection, max_attempts=1),
                    **live_settings,
                )
            result["mapping_repair"] = repair
            result["mapping_convergence"] = _converge_mappings(connection, args.data_root)
            connection.commit()
    except _DATA_OPERATION_ERRORS as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 1 if result.get("status") in {"COMPLETED_WITH_ERRORS", "FAILED"} else 0


def _openfootball(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    result = run_openfootball_backfill(
        connection,
        mirror=Path(os.environ.get("OPENFOOTBALL_MIRROR", ".local/providers/openfootball")),
        data_root=args.data_root,
        season=args.season,
        competition=args.competition,
        country=args.country,
    )
    if args.refresh:
        result["forecasts_created"] = _refresh(connection, args.data_root)
    return result


def _football_data_uk(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    result = run_football_data_uk_backfill(
        connection,
        data_root=args.data_root,
        season=args.season,
        competition=args.competition,
        country=args.country,
    )
    if args.refresh:
        result["forecasts_created"] = _refresh(connection, args.data_root)
    return result


def _history_backfill(
    connection: psycopg.Connection[Any], args: argparse.Namespace
) -> dict[str, object]:
    scheduled = getattr(args, "scheduled", False)
    if scheduled and os.environ.get("MATCHFORGE_HISTORY_SYNC_ENABLED", "false") != "true":
        raise ValueError("automatic history acquisition is disabled")
    if scheduled and args.provider_only not in (None, "fotmob", "pitchapi"):
        raise ValueError("scheduled history requires a FotMob or PitchAPI provider")
    errors: dict[str, str] = {}
    providers = {
        provider: _run_sync_step(
            connection,
            provider,
            partial(_operational_history, connection, args, provider, errors),
            errors,
        )
        for provider in ("pitchapi", "fotmob")
        if args.provider_only in (None, provider)
    }
    openfootball = football_data_uk = None
    if not scheduled and args.provider_only in (None, "openfootball"):
        openfootball = _run_sync_step(
            connection,
            "openfootball",
            lambda: _openfootball(connection, args),
            errors,
        )
    if not scheduled and args.provider_only in (None, "football_data_uk"):
        football_data_uk = _run_sync_step(
            connection, "football-data-uk", lambda: _football_data_uk(connection, args), errors
        )
    soccerway: dict[str, object] | None = None
    if args.provider_only == "soccerway":
        raise ValueError(
            "Soccerway historical backfill is manual-only; run soccerway-backfill explicitly"
        )
    if args.provider_only is None and _soccerway_enabled():
        # Soccerway historical backfill is permanently manual-only and is never
        # triggered indirectly by the general historical backfill job.
        soccerway = {"status": "MANUAL_ONLY", "policy": "SOCCERWAY_BACKFILL_MANUAL_ONLY"}
    return {
        "status": "COMPLETED_WITH_ERRORS" if errors else "COMPLETED",
        "errors": errors,
        "soccerway": soccerway,
        "openfootball": openfootball,
        "football_data_uk": football_data_uk,
        "fotmob": providers.get("fotmob", {"stored": None, "acquired": []}),
        "pitchapi": providers.get("pitchapi", {"stored": None, "acquired": []}),
    }


def _operational_history(
    connection: psycopg.Connection[Any],
    args: argparse.Namespace,
    provider: str,
    errors: dict[str, str],
) -> dict[str, Any]:
    sync = OperationalProviderSync(connection, args.data_root, provider_code=provider)
    stored = None
    if not getattr(args, "scheduled", False):
        stored = _run_sync_step(
            connection, f"{provider}-stored", sync.backfill_stored_history, errors
        )
    result: dict[str, Any] = {"stored": stored, "discovery": None, "acquired": []}
    if os.environ.get(f"MATCHFORGE_{provider.upper()}_ENABLED", "false") != "true":
        return result
    scopes, discovery = _history_limits(args, provider)
    budget = HistoryRequestBudget(connection, provider)
    client: PitchApiClient | FotmobClient = (
        PitchApiClient(
            os.environ.get("PITCH_API_TOKEN", ""),
            transport=UrllibPitchApiTransport(
                request_guard=budget.before_request,
                http_error_observer=budget.record_http_error,
            ),
            connection_timeout_seconds=float(
                os.environ.get("MATCHFORGE_PROVIDER_CONNECTION_TIMEOUT_SECONDS", "5")
            ),
            request_timeout_seconds=float(
                os.environ.get("MATCHFORGE_PROVIDER_REQUEST_TIMEOUT_SECONDS", "20")
            ),
        )
        if provider == "pitchapi"
        else FotmobClient(
            access_approved=True,
            transport=UrllibHttpTransport(
                user_agent="MatchForge/0.1 approved-provider-adapter",
                accept="application/json",
                request_guard=budget.before_request,
                http_error_observer=budget.record_http_error,
            ),
            **_fotmob_web_options(connection, budget),
        )
    )
    if discovery:
        result["discovery"] = _run_sync_step(
            connection,
            f"{provider}-discovery",
            lambda: _discover_history(sync, client, args, discovery),
            errors,
        )
    result["acquired"] = run_scopes(
        sync,
        client,
        budget=scopes,
        competition=args.competition,
        season=args.season,
        refresh=args.refresh,
    )
    return result


def _discover_history(
    sync: OperationalProviderSync,
    client: PitchApiClient | FotmobClient,
    args: argparse.Namespace,
    budget: int,
) -> dict[str, object]:
    try:
        if isinstance(client, PitchApiClient):
            return {"scopes": discover_pitchapi(sync, client, refresh=args.refresh)}
        return discover_fotmob(
            sync, client, budget=budget, refresh=args.refresh, competition=args.competition
        )
    except HistoryDeferred as deferred:
        sync.connection.rollback()
        return {"status": "DEFERRED", "reason": str(deferred), "until": deferred.until.isoformat()}


def _history_limits(args: argparse.Namespace, provider: str) -> tuple[int, int]:
    if not getattr(args, "scheduled", False):
        return args.provider_scope_budget, args.provider_discovery_budget
    scopes = int(
        os.environ.get(
            f"MATCHFORGE_{provider.upper()}_HISTORY_SCOPE_LIMIT", args.provider_scope_budget
        )
    )
    discovery = int(
        os.environ.get("MATCHFORGE_HISTORY_DISCOVERY_LIMIT", args.provider_discovery_budget)
    )
    if scopes < 0 or discovery < 0:
        raise ValueError("scheduled history budgets must be nonnegative")
    return scopes, discovery


FullSyncOperation = Callable[[psycopg.Connection[Any], ProgressReporter], object]

# How long predictions wait for their inputs once API-Football's fixtures are in. They
# then start with what is there, and run again for inputs that arrive later.
_FULL_SYNC_INPUT_WAIT = timedelta(minutes=20)

_FULL_SYNC_STAGES = (
    ("API_FOOTBALL", "API-Football"),
    ("FAST_PROVIDERS", "Other providers"),
    ("EXTERNAL_PREDICTIONS", "External predictions"),
    ("INTERNAL_PREDICTIONS", "MatchForge predictions"),
    ("FOTMOB", "FotMob"),
)


@dataclass(frozen=True, slots=True)
class FullSyncProvider:
    """A provider Full Sync can read. Whether it may is decided when its step starts,
    by the provider control ledger; ``enabled`` is only this installation's setting."""

    code: str
    label: str
    sync_type: str
    enabled: bool
    operation: Callable[
        [argparse.Namespace, date, psycopg.Connection[Any], ProgressReporter], object
    ]
    # Archives share one sync lane, so they are read one after the other.
    after: tuple[str, ...] = ()
    patience: timedelta = timedelta(minutes=20)


def full_sync_providers() -> tuple[FullSyncProvider, ...]:
    """Every provider with a Full Sync adapter, beside API-Football, which runs first."""
    return (
        FullSyncProvider(
            "openfootball", "OpenFootball", "OPENFOOTBALL", True, _full_sync_openfootball
        ),
        FullSyncProvider(
            "football_data_uk",
            "Football-Data.co.uk",
            "FOOTBALL_DATA_UK",
            True,
            _full_sync_football_data_uk,
            after=("openfootball",),
        ),
        FullSyncProvider(
            "soccerway",
            "Soccerway",
            "SOCCERWAY_FIXTURES",
            _soccerway_enabled(),
            _full_sync_soccerway,
        ),
        FullSyncProvider(
            "pitchapi",
            "PitchAPI",
            "PITCHAPI_SYNC",
            os.environ.get("MATCHFORGE_PITCHAPI_ENABLED", "false") == "true",
            _full_sync_pitchapi,
        ),
        FullSyncProvider(
            "soccervital",
            "SoccerVital",
            "SOCCERVITAL_SYNC",
            _soccervital_enabled(),
            _full_sync_soccervital,
        ),
        FullSyncProvider(
            "fotmob",
            "FotMob",
            "FOTMOB_SYNC",
            os.environ.get("MATCHFORGE_FOTMOB_ENABLED", "false") == "true",
            _full_sync_fotmob,
            patience=timedelta(minutes=60),
        ),
    )


def _sync_all(connection: psycopg.Connection[Any], args: argparse.Namespace) -> dict[str, object]:
    """Full Sync: API-Football's fixtures, then every other provider at once, predictions
    as soon as their inputs are in, and FotMob last. Nothing refreshes predictions after
    FotMob."""
    sync_run_id = _sync_run_id()
    start = args.from_date or args.date - timedelta(days=1)

    def publish(record: dict[str, Any]) -> None:
        if sync_run_id is not None:
            merge_run_summary(args.database_url, sync_run_id, {"pipeline": record})

    pipeline = FullSyncPipeline(
        _FULL_SYNC_STAGES,
        _full_sync_steps(connection, args, start),
        window=(start, args.date),
        publish=publish,
        pressure=partial(_full_sync_pressure, args.database_url),
        previous=previous_pipeline(connection, sync_run_id),
    )
    results = pipeline.run()

    mvp, from_history = results["mvp"], results["fixture_history"]
    if isinstance(mvp, dict):
        mvp |= cast(dict[str, Any], results["api_football_history"] or {})
        if isinstance(from_history, int):
            mvp["fixtures_from_history"] = cast(int, mvp["fixtures_from_history"]) + from_history
    created = [results[name] for name in ("forecasts", "late_forecasts")]
    return {
        "status": "COMPLETED_WITH_ERRORS" if pipeline.errors else "COMPLETED",
        "errors": pipeline.errors,
        "pipeline": pipeline.record(),
        "mvp": mvp,
        "history": {name: results[name] for name in _ARCHIVES},
        "fixtures_from_history": from_history,
        "forecasts_created": sum(count for count in created if isinstance(count, int)),
        # Absent when a retry kept the earlier collection.
        **(
            {"external_predictions": results["external_predictions"]}
            if results["external_predictions"] is not None
            else {}
        ),
        "operational_providers": {
            provider.code: results[provider.code]
            for provider in full_sync_providers()
            if provider.code not in _ARCHIVES and results[provider.code] is not None
        },
    }


def _full_sync_steps(
    connection: psycopg.Connection[Any], args: argparse.Namespace, start: date
) -> list[FullSyncStep]:
    progress = sync_run_progress(args.database_url, _sync_run_id())
    succeeded = last_successes(connection)
    held = _provider_holds()

    def step(
        name: str,
        label: str,
        stage: str,
        operation: FullSyncOperation,
        sync_type: str | None = None,
        provider: str | None = None,
        **needs: Any,
    ) -> FullSyncStep:
        def run() -> StepResult:
            # Each step owns its connection: independent steps run at once.
            with psycopg.connect(
                args.database_url, application_name=f"matchforge-full-sync-{name}"
            ) as own:
                if provider is not None:
                    require_provider_permission(own, provider)
                    own.commit()
                value = operation(own, lambda phase: progress(f"{label}: {phase}"))
            return StepResult(value, _structured_failures(value))

        known = [succeeded[key] for key in (name, sync_type) if key in succeeded]
        return FullSyncStep(
            name,
            label,
            stage,
            run,
            last_succeeded_at=max(known, default=None),
            sync_type=sync_type,
            **needs,
        )

    def provider_step(provider: FullSyncProvider, stage: str, after: tuple[str, ...]) -> None:
        steps.append(
            step(
                provider.code,
                provider.label,
                stage,
                partial(provider.operation, args, start),
                provider.sync_type,
                provider.code,
                after=after,
                gate=LaneGate(
                    lambda: psycopg.connect(args.database_url, autocommit=True, connect_timeout=5),
                    provider.sync_type,
                    (start, args.date),
                    held.get(provider.code),
                ),
                patience=provider.patience,
                disabled=None if provider.enabled else "disabled in this installation",
            )
        )

    *fast, last = full_sync_providers()
    canonical = tuple(p.code for p in fast if _feeds_forecasts(connection, p.code))
    steps = [
        step(
            "mvp",
            "API-Football fixtures",
            "API_FOOTBALL",
            partial(_full_sync_mvp, args),
            "MVP_SYNC",
            "api_football",
        ),
        step(
            "api_football_history",
            "API-Football history queue",
            "API_FOOTBALL",
            partial(_full_sync_api_football_history, args),
            # A manual API-Football sync also works through the history queue, so it
            # is this step's retry too.
            "MVP_SYNC",
            provider="api_football",
            after=("mvp",),
        ),
    ]
    for provider in fast:
        provider_step(provider, "FAST_PROVIDERS", ("mvp", *provider.after))
    steps.append(
        step(
            "fixture_history",
            "Fixtures from history",
            "FAST_PROVIDERS",
            partial(_full_sync_fixture_history, args, start),
            after=("api_football_history", *_ARCHIVES),
            derived=True,
        )
    )
    steps.append(
        FullSyncStep(
            "external_predictions",
            "External predictions",
            "EXTERNAL_PREDICTIONS",
            lambda: _full_sync_external(args),
            after=("mvp",),
            # Matched to canonical fixtures. SoccerVital publishes fixtures and predictions
            # on one site, which Full Sync reads once at a time.
            inputs=tuple(dict.fromkeys((*canonical, "soccervital"))),
            input_wait=_FULL_SYNC_INPUT_WAIT,
            derived=True,
            last_succeeded_at=max(
                (succeeded[k] for k in _EXTERNAL_SUCCESS_KEYS if k in succeeded), default=None
            ),
            sync_type="EXTERNAL_PREDICTIONS",
        )
    )
    inputs = (*canonical, "api_football_history", "fixture_history")
    steps.append(
        step(
            "forecasts",
            "MatchForge predictions",
            "INTERNAL_PREDICTIONS",
            lambda own, _report: _refresh(own, args.data_root),
            "FORECAST_REFRESH",
            after=("mvp",),
            inputs=inputs,
            input_wait=_FULL_SYNC_INPUT_WAIT,
            # The archives answer from their cache, so they say nothing about today.
            any_of=("mvp", *(code for code in canonical if code not in _ARCHIVES)),
            derived=True,
        )
    )
    steps.append(
        step(
            "late_forecasts",
            "MatchForge predictions for late inputs",
            "INTERNAL_PREDICTIONS",
            lambda own, _report: _refresh(own, args.data_root),
            after=("forecasts", *inputs),
            follows="forecasts",
            derived=True,
        )
    )
    provider_step(last, "FOTMOB", tuple(item.name for item in steps))
    return steps


# Historical files on one shared lane; every other provider reports current fixtures.
_ARCHIVES = ("openfootball", "football_data_uk")
_EXTERNAL_SUCCESS_KEYS = ("external_predictions", "EXTERNAL_PREDICTIONS")


def _feeds_forecasts(connection: psycopg.Connection[Any], provider: str) -> bool:
    """Forecasts read canonical data, so they wait only for providers that may write it."""
    try:
        require_provider_permission(connection, provider, "CANONICAL")
    except ProviderSuspendedError:
        return False
    finally:
        connection.commit()
    return True


def _provider_holds() -> dict[str, datetime]:
    """Providers the API holds off after repeated access refusals, and until when."""
    holds = json.loads(os.environ.get("MATCHFORGE_PROVIDER_HOLDS") or "{}")
    return {provider: datetime.fromisoformat(until) for provider, until in holds.items()}


def _full_sync_pressure(database_url: str) -> str | None:
    try:
        with psycopg.connect(database_url, autocommit=True, connect_timeout=5) as connection:
            return resource_pressure(connection)
    except psycopg.Error as error:
        return f"the database did not answer ({type(error).__name__})"


def _full_sync_fixture_history(
    args: argparse.Namespace,
    start: date,
    connection: psycopg.Connection[Any],
    _report: ProgressReporter,
) -> int:
    return _product_sync()(
        connection, ApiFootballClient("stored-data-only"), args.data_root, MODEL_ARTIFACT_PATH
    ).backfill_fixtures_from_history(start, args.date, datetime.now(UTC))


def _full_sync_product(
    args: argparse.Namespace, connection: psycopg.Connection[Any], report: ProgressReporter
) -> ProductSync:
    api_key = os.environ.get("API_FOOTBALL_API_KEY", "")
    fallback_token = os.environ.get("FOOTBALL_DATA_DOT_ORG_API_TOKEN", "")
    sync_run_id = _sync_run_id()
    sync = _product_sync()(
        connection,
        ApiFootballClient(api_key, request_budget=PostgresApiFootballBudget(args.database_url)),
        args.data_root,
        MODEL_ARTIFACT_PATH,
        FootballDataOrgClient(fallback_token) if fallback_token else None,
        history_worker_factory=_history_worker_factory(
            args.database_url, api_key, fallback_token, args.data_root, sync_run_id
        ),
        sync_run_id=sync_run_id,
    )
    sync.progress = report
    return sync


def _full_sync_mvp(
    args: argparse.Namespace, connection: psycopg.Connection[Any], report: ProgressReporter
) -> dict[str, Any]:
    return _full_sync_product(args, connection, report).run(
        args.date,
        fixture_from_date=args.from_date,
        history_concurrency=args.history_concurrency,
        refresh=False,
        process_history=False,
    )


def _full_sync_api_football_history(
    args: argparse.Namespace, connection: psycopg.Connection[Any], report: ProgressReporter
) -> dict[str, int]:
    return _full_sync_product(args, connection, report).process_history(args.history_concurrency)


def _archive_selectors(args: argparse.Namespace) -> argparse.Namespace:
    return argparse.Namespace(
        data_root=args.data_root, season=None, competition=None, country=None, refresh=False
    )


def _full_sync_openfootball(
    args: argparse.Namespace,
    _start: date,
    connection: psycopg.Connection[Any],
    _report: ProgressReporter,
) -> object:
    return _openfootball(connection, _archive_selectors(args))


def _full_sync_football_data_uk(
    args: argparse.Namespace,
    _start: date,
    connection: psycopg.Connection[Any],
    _report: ProgressReporter,
) -> object:
    return _football_data_uk(connection, _archive_selectors(args))


def _full_sync_soccerway(
    args: argparse.Namespace,
    _start: date,
    connection: psycopg.Connection[Any],
    report: ProgressReporter,
) -> dict[str, object]:
    sync, client = _soccerway_sync(connection, args.data_root)
    sync.progress = report
    # The fixture lane reads the full lookahead on its own schedule; without it Full Sync
    # is the only reader and takes the whole window.
    return acquire_soccerway_fixtures(sync, client, incremental=_soccerway_fixture_lane())


def _full_sync_pitchapi(
    args: argparse.Namespace,
    start: date,
    connection: psycopg.Connection[Any],
    report: ProgressReporter,
) -> dict[str, object]:
    sync = OperationalProviderSync(connection, args.data_root, provider_code="pitchapi")
    sync.progress = report
    return sync.sync_pitchapi(
        _live_pitchapi_client(connection, yield_to_live=True), start, args.date
    )


def _full_sync_soccervital(
    args: argparse.Namespace,
    start: date,
    connection: psycopg.Connection[Any],
    report: ProgressReporter,
) -> dict[str, object]:
    # A current Full Sync also reads tomorrow, as SoccerVital's own sync does.
    through = args.date + timedelta(days=1) if args.date == _lagos_today() else args.date
    sync, client = _soccervital_sync(connection, args.data_root)
    report("Fetching fixtures, results and events")
    result = sync_soccervital(sync, client, start, through)
    # A day that cannot be read is only counted, so say when none could.
    if result["attempted_requests"] and not result["successful_requests"]:
        return {**result, "status": "FAILED", "error": "no SoccerVital request succeeded"}
    return result


def _full_sync_fotmob(
    args: argparse.Namespace,
    start: date,
    connection: psycopg.Connection[Any],
    report: ProgressReporter,
) -> dict[str, object]:
    """Acquire FotMob coverage and reassess its mappings, as ``fotmob-sync`` does."""
    repair = _repair_mappings(connection, args.data_root, "fotmob")
    sync = OperationalProviderSync(connection, args.data_root, provider_code="fotmob")
    sync.progress = report
    result = sync.sync_fotmob(_live_fotmob_client(connection, yield_to_live=True), start, args.date)
    result["mapping_repair"] = repair
    result["mapping_convergence"] = _converge_mappings(connection, args.data_root)
    return result


def _full_sync_external(args: argparse.Namespace) -> StepResult:
    external, failed = _external_collection_summary(
        argparse.Namespace(
            database_url=args.database_url, date=args.date, from_date=args.from_date, source=None
        )
    )
    # A source that failed on its own is reported beside the ones that did not.
    return StepResult(external, [str(external["issue"])] if failed else [])


def _run_sync_step[T](
    connection: psycopg.Connection[Any],
    name: str,
    operation: Callable[[], T],
    errors: dict[str, str],
) -> T | None:
    try:
        result = operation()
        connection.commit()
        failures = _structured_failures(result)
        if failures:
            errors[name] = "; ".join(failures)
        return result
    except ProviderSuspendedError as error:
        # Composite syncs skip a provider that is not permitted, with its reasons; its
        # direct command still fails. Earlier batches stay committed.
        connection.rollback()
        return cast(T, suspended_skip(error))
    except _DATA_OPERATION_ERRORS as error:
        connection.rollback()
        errors[name] = str(error)
        return None


def _structured_failures(value: object) -> list[str]:
    if isinstance(value, dict):
        failures = []
        if value.get("status") in ("FAILED", "TIMED_OUT", "CANCELLED", "COMPLETED_WITH_ERRORS"):
            failures.append(str(value.get("error") or value["status"]))
        if value.get("errors"):
            failures.append(str(value["errors"]))
        for key, child in value.items():
            if key != "errors":
                failures.extend(_structured_failures(child))
        return failures
    if isinstance(value, list):
        return [failure for child in value for failure in _structured_failures(child)]
    return []


def _refresh(connection: psycopg.Connection[Any], data_root: Path) -> int:
    count = _product_sync()(
        connection, ApiFootballClient("stored-data-only"), data_root, MODEL_ARTIFACT_PATH
    ).refresh_forecasts(commit_batches=True)
    connection.commit()
    return count


def _lagos_today() -> date:
    return datetime.now(ZoneInfo("Africa/Lagos")).date()


def _sync_run_id() -> UUID | None:
    value = os.environ.get("MATCHFORGE_SYNC_RUN_ID")
    return UUID(value) if value else None


def _with_progress[S: (ProductSync, OperationalProviderSync)](sync: S, database_url: str) -> S:
    """Report this sync's phases on the admin run that started the process."""
    sync.progress = sync_run_progress(database_url, _sync_run_id())
    return sync


def _history_worker_factory(
    database_url: str,
    api_key: str,
    fallback_token: str,
    data_root: Path,
    sync_run_id: UUID | None,
) -> HistoryWorkerFactory:
    # History backfill is bulk work: it leaves the configured daily reserve for live
    # sync and for the last in-window result request of each date.
    floor = ContextSyncConfig.from_environ(os.environ).daily_reserve

    from football.product.history_worker import HistorySyncWorker

    @contextmanager
    def create_worker() -> Iterator[HistorySyncWorker]:
        fallback = FootballDataOrgClient(fallback_token) if fallback_token else None
        with psycopg.connect(database_url) as connection:
            yield HistorySyncWorker(
                connection,
                ApiFootballClient(
                    api_key, request_budget=PostgresApiFootballBudget(database_url, floor)
                ),
                data_root,
                MODEL_ARTIFACT_PATH,
                fallback,
                sync_run_id=sync_run_id,
            )

    return create_worker


def _run_external_settlement(args: argparse.Namespace) -> int:
    # The Go runner owns sync-run rows: a worker session carries the run identity and
    # the worker fence rejects its writes to football.product_sync_runs. Settlement
    # therefore reports through its final summary line, like every other worker.
    sync_run_id = _sync_run_id()
    requested_at = datetime.now(UTC)
    scope = SettlementScope(from_date=args.from_date, to_date=args.date, source=args.source)
    with psycopg.connect(args.database_url) as connection:
        if args.pending_only:
            if args.audit_only or args.date or args.from_date or args.source:
                raise ValueError("queued settlement cannot be combined with audit or manual scope")
            result = _run_queued_external_settlement(connection, requested_at, args.data_root)
        elif args.audit_only:
            connection.read_only = True
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            with connection.transaction():
                result = reconcile_external_predictions(
                    connection, requested_at, audit_only=True, scope=scope
                )
        else:
            report = sync_run_progress(args.database_url, sync_run_id)

            def progress(snapshot: dict[str, Any]) -> None:
                report(f"{snapshot['examined']} of {snapshot['total']} predictions checked")

            result = reconcile_external_predictions(
                connection, requested_at, scope=scope, progress=progress
            )
    failed = result["counts"].get("FAILED", 0)
    if sync_run_id is not None:
        # Job history exposes aggregate counts. The operator CLI can report exact IDs.
        result.pop("changed_prediction_ids", None)
    print(
        json.dumps(
            {
                "status": "COMPLETED_WITH_ERRORS" if failed else "COMPLETED",
                "settlement": result,
                **({"errors": {"settlement": f"{failed} predictions failed"}} if failed else {}),
            },
            sort_keys=True,
        )
    )
    return 1 if failed else 0


def _run_recover_awaiting_fixture_reviews(args: argparse.Namespace) -> int:
    from football.product.external_match_recovery import recover_awaiting_fixture_reviews

    with psycopg.connect(args.database_url) as connection:
        summary = recover_awaiting_fixture_reviews(
            connection,
            args.data_root,
            from_date=args.from_date,
            to_date=args.date,
            source=args.source,
            limit=args.limit,
        )
    payload = {"status": summary.get("status", "COMPLETED"), "recovery": summary}
    print(json.dumps(payload, sort_keys=True))
    return 1 if summary.get("failed", 0) else 0


def _run_queued_external_settlement(
    connection: psycopg.Connection[Any], requested_at: datetime, data_root: Path
) -> dict[str, Any]:
    """Settle queued predictions, then repair and rematch the ones still without a fixture."""
    from collections import Counter

    from football.product.external_match_recovery import recover
    from football.product.external_prediction_recovery import settle_pending_predictions

    counts: Counter[str] = Counter()
    revisions = settle_pending_predictions(connection, requested_at, outcomes=counts)
    with connection.transaction():
        pending = connection.execute(
            """SELECT count(*),min(requested_at),count(*) FILTER (WHERE failure_count>0)
            FROM football.external_prediction_refresh_work WHERE generation>completed_generation"""
        ).fetchone()
    assert pending is not None
    recovery = recover(connection, data_root)
    return {
        "mode": "QUEUED",
        "examined": sum(counts.values()),
        "counts": dict(counts),
        "revisions": revisions,
        "pending": pending[0],
        "oldest_pending_at": pending[1].isoformat() if pending[1] else None,
        "pending_with_failures": pending[2],
        "match_recovery": recovery,
    }


def _run_high_probability_settlement(args: argparse.Namespace) -> int:
    from football.product.high_probability_settlement import (
        settle_pending_high_probability_predictions,
    )

    with psycopg.connect(args.database_url) as connection:
        summary = settle_pending_high_probability_predictions(
            connection,
            pending_only=args.pending_only,
            matchday=args.date.isoformat() if args.date else None,
            timezone_name=args.timezone,
            limit=args.limit,
        )
    print(json.dumps(summary, sort_keys=True))
    return 0


def _run_external_match_audit(args: argparse.Namespace) -> int:
    from football.product.external_match_audit import census

    with psycopg.connect(args.database_url) as connection:
        connection.read_only = True
        connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        with connection.transaction():
            result = census(connection, from_date=args.from_date, through_date=args.date)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for key in ("predictions", "by_competition", "by_prediction_date", "status_census"):
        result.pop(key, None)
    print(json.dumps(result, sort_keys=True))
    return 0


def _run_result_quarantine(args: argparse.Namespace) -> int:
    from football.product.result_quarantine import preview, reconcile

    with psycopg.connect(args.database_url) as connection:
        if args.apply:
            print(json.dumps(reconcile(connection), sort_keys=True))
            return 0
        connection.read_only = True
        connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        with connection.transaction():
            result = preview(connection)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(result, indent=2, sort_keys=True) + "\n"
        args.output.write_text(text, encoding="utf-8")
    result.pop("fixtures")
    print(json.dumps(result, sort_keys=True))
    return 0


def _run_provider_integrity(args: argparse.Namespace) -> int:
    """Assessments read product data and write only provider integrity rows."""
    from football.product.provider_integrity import openfootball as assessment
    from football.product.provider_integrity import policies, soccervital

    policy = policies.load_policy(args.policy)
    with psycopg.connect(args.database_url) as connection:
        if args.action == "register-policy":
            result: dict[str, Any] = {
                "version": policy.version,
                "sha256": policy.sha256,
                "inserted": policies.register(connection, policy),
            }
            connection.commit()
        else:
            policy = policies.registered(connection, policy.version, expected=policy.sha256)
            connection.commit()
            if args.provider == "soccervital":
                if args.action != "assess" or args.kind != "FULL":
                    raise SystemExit("SoccerVital has only a FULL assessment")
                result = soccervital.assess(connection, policy=policy, actor=args.actor)
            elif args.action == "trial":
                if args.mirror is None:
                    raise SystemExit("trial requires --mirror")
                result = assessment.trial(
                    connection,
                    mirror=args.mirror,
                    policy=policy,
                    actor=args.actor,
                    revision=args.revision,
                )
            else:
                result = assessment.assess(
                    connection,
                    kind=args.kind,
                    policy=policy,
                    data_root=args.data_root,
                    actor=args.actor,
                    basis=args.basis,
                    provider=args.provider,
                )
    print(json.dumps(result, sort_keys=True, default=str))
    return 0


def _run_provider_integrity_policy(args: argparse.Namespace) -> int:
    """Evaluate assessment findings for incidents/restrictions or escalate overdue incidents."""
    from football.product.provider_integrity import policy as integrity_policy

    if not args.assessment_id and not args.escalate:
        raise SystemExit("specify --assessment-id and/or --escalate")
    out: dict[str, Any] = {}
    with psycopg.connect(args.database_url) as connection:
        if args.assessment_id:
            res = integrity_policy.evaluate_assessment(
                connection, args.assessment_id, actor=args.actor
            )
            out["evaluation"] = res.as_dict()
        if args.escalate:
            escalated = integrity_policy.escalate_overdue_incidents(
                connection, actor=args.actor or "policy:v1"
            )
            out["escalated"] = escalated
        connection.commit()
    print(json.dumps(out, sort_keys=True))
    return 0


def _run_provider_integrity_recurrence(args: argparse.Namespace) -> int:
    """Register recurrence fingerprints or check a completed assessment for recurrence."""
    from football.product.provider_integrity import recurrence

    if not args.incident_id and not args.assessment_id:
        raise SystemExit("specify --incident-id and/or --assessment-id")
    out: dict[str, Any] = {}
    with psycopg.connect(args.database_url) as connection:
        if args.incident_id:
            out["registered"] = recurrence.register_fingerprints(
                connection, incident_id=args.incident_id
            )
        if args.assessment_id:
            res = recurrence.check_assessment_recurrence(
                connection, args.assessment_id, actor=args.actor
            )
            out["recurrence_check"] = res.as_dict()
        connection.commit()
    print(json.dumps(out, sort_keys=True))
    return 0


def _run_provider_integrity_impact(args: argparse.Namespace) -> int:
    """Run a downstream IMPACT assessment for affected fixtures."""
    from football.product.provider_integrity import impact

    with psycopg.connect(args.database_url) as connection:
        res = impact.assess_impact(
            connection,
            provider_code=args.provider,
            fixture_ids=args.fixture_id,
            incident_id=args.incident_id,
            actor=args.actor,
        )
        connection.commit()
    print(json.dumps(res.as_dict(), sort_keys=True))
    return 0


def _run_provider_integrity_remediation(args: argparse.Namespace) -> int:
    """Report receipt-backed remediation metrics or deletion candidates for an incident."""
    from football.product.provider_integrity import remediation

    with psycopg.connect(args.database_url) as connection:
        connection.read_only = True
        connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        with connection.transaction():
            out: dict[str, Any] = {
                "metrics": remediation.remediation_metrics(
                    connection, provider_code=args.provider
                ).as_dict()
            }
            if args.incident_id:
                out["deletion_candidates"] = remediation.assess_confirmed_deletion_candidates(
                    connection, incident_id=args.incident_id
                )
    print(json.dumps(out, sort_keys=True))
    return 0


def _run_result_review(args: argparse.Namespace) -> int:
    from football.product.result_review import reconcile, register_file

    if args.register and not args.submitted_by:
        raise SystemExit("--register requires --submitted-by")
    result: dict[str, Any] = {"mode": "APPLIED" if args.apply else "PREVIEW_ROLLED_BACK"}
    with (
        psycopg.connect(args.database_url) as connection,
        # A preview runs the same writes and rolls them back.
        connection.transaction(force_rollback=not args.apply),
    ):
        if args.register:
            result["evidence"] = register_file(connection, args.register, args.submitted_by)
        result["detection"] = reconcile(connection)
    print(json.dumps(result, sort_keys=True))
    return 0


def _run_external_contextual_backfill(args: argparse.Namespace) -> int:
    from football.product import external_match_recovery
    from football.product.external_prediction_recovery import backfill_contextual_associations
    from football.product.provider_admission import provider_permission

    with psycopg.connect(args.database_url) as connection:
        result = backfill_contextual_associations(connection, datetime.now(UTC), limit=args.limit)
        allowed = [
            code
            for code in external_match_recovery.PROVIDERS
            if provider_permission(connection, code, "CANONICAL").allows("FULL")
        ]
        external_match_recovery.refresh_cases(connection, allowed)
    print(json.dumps(result, sort_keys=True))
    return 0


def _run_external_predictions(args: argparse.Namespace) -> int:
    if args.from_date is not None and (
        args.source_operation or args.import_file is not None or args.import_html_file is not None
    ):
        print("error: --from-date is only supported for automated collection", file=sys.stderr)
        return 2
    if args.source_operation:
        return _run_external_source_review(args)
    if args.import_html_file is not None:
        return _run_external_html_import(args)
    if args.import_file is not None:
        return _run_external_import(args)
    summary, exit_code = _external_collection_summary(args)
    print(json.dumps(summary, sort_keys=True))
    return exit_code


def _external_collection_summary(args: argparse.Namespace) -> tuple[dict[str, object], int]:
    usage_mode = os.environ.get("EXTERNAL_PREDICTION_USAGE_MODE", "PRIVATE_LOCAL")
    summary: dict[str, object] = {
        "collected": 0,
        "requested_date": args.date.isoformat(),
        "requested_source": args.source,
        "usage_mode": usage_mode,
    }
    if args.from_date is not None:
        summary["from_date"] = args.from_date.isoformat()
        if args.from_date > args.date:
            return {**summary, "status": "FAILED", "issue": "from_date must not be after date"}, 1
    if usage_mode != "PRIVATE_LOCAL":
        return {**summary, "enabled_sources": 0, "status": "USAGE_MODE_DISABLED"}, 0
    try:
        attempts = collect_registry(
            args.database_url,
            args.date,
            _lagos_today(),
            args.source,
            from_date=args.from_date,
        )
    except ValueError as error:
        return {**summary, "status": "FAILED", "issue": str(error)}, 1
    except psycopg.Error:
        return {**summary, "status": "FAILED", "issue": "The source registry could not be read"}, 1
    return _summarize_collection(summary, attempts)


def _summarize_collection(
    summary: dict[str, object],
    attempts: list[CollectionAttempt],
) -> tuple[dict[str, object], int]:
    results = [attempt.outcome for attempt in attempts]
    attempted = [result for result in results if _collection_attempted(result)]
    failures = [
        attempt
        for attempt in attempts
        if _collection_attempted(attempt.outcome)
        and (
            attempt.outcome.operational_error
            or attempt.outcome.status not in {"ENABLED", "NO_PREDICTIONS", "PARTIAL"}
        )
    ]
    status = _collection_status(results)
    if failures:
        first = failures[0]
        issue = first.outcome.error or first.outcome.status
        summary["issue"] = f"{first.outcome.source_code} on {first.requested_date}: {issue}"
    return {
        **summary,
        "collected": sum(
            attempt.publication.inserted for attempt in attempts if attempt.publication
        ),
        "enabled_sources": sum(
            result.status != "SOURCE_DISABLED" and result.source_code != "forebet"
            for result in results
        ),
        "attempted_sources": len(attempted),
        "successful_sources": sum(
            result.status in {"ENABLED", "NO_PREDICTIONS"} for result in attempted
        ),
        "partial_sources": sum(
            result.status == "PARTIAL" and not result.operational_error for result in attempted
        ),
        "failed_sources": len(failures),
        "skipped_sources": len(results) - len(attempted),
        "sources": [_collection_payload(attempt) for attempt in attempts],
        "status": status,
    }, int(bool(failures))


def _run_external_source_review(args: argparse.Namespace) -> int:
    from football.product.external_source_jobs import run_review

    if not args.source:
        print("error: --source is required for source review", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(args.database_url) as connection:
            result = run_review(
                connection,
                args.source,
                args.source_operation.upper(),
                args.date,
                args.source_timezone,
                _lagos_today(),
            )
    except (psycopg.Error, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 1 if result["status"] == "FAILED" else 0


def _collection_status(results: list[SourceCollection]) -> str:
    attempted = [item for item in results if _collection_attempted(item)]
    if not attempted:
        if any(item.status == "NO_DATE_PAGE" for item in results):
            return "OUTSIDE_WINDOW"
        if any(
            item.status != "SOURCE_DISABLED" and item.source_code != "forebet" for item in results
        ):
            return "SKIPPED"
        return "DISABLED"
    successful = sum(item.status in {"ENABLED", "NO_PREDICTIONS"} for item in attempted)
    partial = any(item.status == "PARTIAL" for item in attempted)
    if successful == len(attempted):
        outstanding = {"NOT_YET_PUBLISHED", "SOURCE_BUSY", "SOURCE_COOLDOWN"}
        return (
            "COMPLETED_WITH_ERRORS"
            if any(item.status in outstanding for item in results)
            else "COMPLETED"
        )
    return "COMPLETED_WITH_ERRORS" if successful or partial else "FAILED"


def _collection_payload(attempt: CollectionAttempt) -> dict[str, object]:
    result = attempt.outcome
    publication = asdict(attempt.publication) if attempt.publication else {}
    return {
        "attempted": _collection_attempted(result),
        "source": result.source_code,
        "source_page": result.source_page,
        "requested_date": attempt.requested_date.isoformat(),
        "source_local_date": attempt.requested_date.isoformat()
        if result.status in {"ENABLED", "PARTIAL", "NO_PREDICTIONS"}
        else None,
        "configuration_version": attempt.configuration_version,
        "observed_at": attempt.observed_at.isoformat() if attempt.observed_at else None,
        "status": result.status,
        "operational_error": result.operational_error,
        "parsed": attempt.parsed,
        "detected": result.detected,
        "rejected": result.rejected,
        "duplicates": result.duplicates,
        "conflicts": result.conflicts,
        "error": result.error,
        **publication,
        "source_revisions": publication.get("inserted"),
    }


def _run_external_binding_recovery(args: argparse.Namespace) -> int:
    from football.product.external_prediction_history import recover_external_prediction_bindings

    with psycopg.connect(args.database_url) as connection:
        connection.read_only = not args.apply
        result = recover_external_prediction_bindings(
            connection,
            args.archive,
            audit_only=not args.apply,
        )
    print(json.dumps(result, sort_keys=True))
    return 0


def _run_external_binding_review(args: argparse.Namespace) -> int:
    from football.product.external_prediction_recovery import bind_reviewed_prediction

    try:
        with psycopg.connect(args.database_url) as connection:
            created = bind_reviewed_prediction(
                connection, args.prediction_id, args.mapping_id, reason=args.reason
            )
    except (psycopg.Error, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"status": "BOUND" if created else "UNCHANGED"}, sort_keys=True))
    return 0


def _run_external_import(args: argparse.Namespace) -> int:
    try:
        with psycopg.connect(args.database_url) as connection:
            if args.source and args.source != "manual_import":
                active = connection.execute(
                    """SELECT source_lifecycle='ACTIVE'
                       FROM football.external_source_lock(%s, false)""",
                    (args.source,),
                ).fetchone()
                if not active or not active[0]:
                    raise ValueError("Use an active source for imports")
            collected = import_predictions(
                connection,
                parse_import(args.import_file),
                source_code=args.source or "manual_import",
            )
    except (json.JSONDecodeError, psycopg.Error, OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "collected": collected,
                "enabled_sources": 1,
                "requested_date": args.date.isoformat(),
                "requested_source": args.source,
                "status": "IMPORTED",
            },
            sort_keys=True,
        )
    )
    return 0


def _run_external_html_import(args: argparse.Namespace) -> int:
    if args.source != "predictz":
        print("error: --import-html-file only supports --source predictz", file=sys.stderr)
        return 2
    from collections import Counter

    import football.product.external_prediction_sources as external_sources
    from football.product.external_prediction_providers import parse_predictz_html
    from football.product.external_predictions import retain_predictions

    try:
        html = args.import_html_file.read_text(encoding="utf-8", errors="replace")
        rejected: Counter[str] = Counter()
        prediction_date, rows = parse_predictz_html(
            html, "https://www.predictz.com/predictions/", rejected
        )
        with psycopg.connect(args.database_url) as connection:
            pub = retain_predictions(
                connection,
                rows,
                source_code="predictz",
                collected_at=datetime.now(UTC),
                commit=True,
                date_validated=True,
            )
    except (external_sources.ParserBrokenError, OSError, psycopg.Error, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    competitions = sorted({row.competition for row in rows if row.competition})
    print(
        json.dumps(
            {
                "status": "IMPORTED",
                "source": "predictz",
                "prediction_date": prediction_date.isoformat(),
                "parsed": len(rows),
                "inserted": pub.inserted,
                "existing": pub.existing,
                "rejected": dict(rejected),
                "competitions": competitions,
            },
            sort_keys=True,
        )
    )
    return 0


def _run_club_strength_sync(args: argparse.Namespace) -> int:
    from dataclasses import asdict

    if getattr(args, "provider", "statsultra") == "opta_power_rankings":
        from football.product.opta_power_rankings_sync import sync_opta_power_rankings

        with psycopg.connect(args.database_url) as conn:
            result = sync_opta_power_rankings(conn)
        print(json.dumps(asdict(result), default=str))
        return 0 if result.overall_status == "SUCCEEDED" else 1

    from football.product.club_strength_sync import sync_statsultra_club_strength

    html: str | None = None
    if args.from_html_file is not None:
        html = Path(args.from_html_file).read_text(encoding="utf-8")
    with psycopg.connect(args.database_url) as conn:
        result = sync_statsultra_club_strength(conn, html=html)
    print(json.dumps(asdict(result), default=str))
    return 0 if result.status == "SUCCEEDED" else 1


def _load_optional_json(path: Path | None) -> dict[str, object] | None:
    if path is None:
        return None
    loaded = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return loaded


def _run_opta_power_rankings_sync(args: argparse.Namespace) -> int:
    from dataclasses import asdict

    from football.product.opta_power_rankings_sync import (
        build_opta_coverage_report,
        sync_opta_power_rankings,
    )

    scheduled_for = datetime.fromisoformat(args.scheduled_for) if args.scheduled_for else None
    with psycopg.connect(args.database_url) as conn:
        result = sync_opta_power_rankings(
            conn,
            scheduled_for=scheduled_for,
            men_clubs_payload=_load_optional_json(args.from_men_clubs_file),
            women_clubs_payload=_load_optional_json(args.from_women_clubs_file),
            men_leagues_payload=_load_optional_json(args.from_men_leagues_file),
            women_leagues_payload=_load_optional_json(args.from_women_leagues_file),
            derive_missing_leagues=not args.no_derive_leagues,
        )
        payload: dict[str, object] = {
            "overall_status": result.overall_status,
            "result": asdict(result),
        }
        if args.coverage_report:
            payload["coverage"] = build_opta_coverage_report(conn)
    print(json.dumps(payload, default=str))
    return 0 if result.overall_status == "SUCCEEDED" else 1


def _run_opta_power_rankings_audit(args: argparse.Namespace) -> int:
    from football.forecasting.opta_strength_features import audit_womens_prediction_readiness
    from football.product.opta_power_rankings_sync import (
        build_opta_coverage_report,
        compare_opta_and_statsultra,
    )

    with psycopg.connect(args.database_url) as conn:
        report = {
            "coverage": build_opta_coverage_report(conn),
            "opta_vs_statsultra": compare_opta_and_statsultra(conn),
            "womens_readiness": audit_womens_prediction_readiness(conn),
        }
    print(json.dumps(report, default=str))
    return 0


def _run_consolidate_identities(args: argparse.Namespace) -> int:
    from dataclasses import asdict

    from football.product.canonical_consolidation import run_canonical_consolidation

    with psycopg.connect(args.database_url) as conn:
        summaries = run_canonical_consolidation(
            conn,
            batch_size=args.batch_size,
            dry_run=args.dry_run,
        )
    print(json.dumps({k: asdict(v) for k, v in summaries.items()}, default=str))
    return 0


def _run_club_strength_evaluate(args: argparse.Namespace) -> int:
    from football.forecasting.club_strength_evaluation import (
        evaluate_current_season_club_strength,
    )
    from football.product.domain import MODEL_ARTIFACT_PATH

    season_start = datetime.fromisoformat(args.season_start)
    with psycopg.connect(args.database_url) as conn:
        report = evaluate_current_season_club_strength(
            conn,
            season_start=season_start,
            artifact_path=MODEL_ARTIFACT_PATH,
            provider_code=args.provider,
            min_eval_matches=args.min_eval_matches,
        )
    print(json.dumps(report, default=str))
    return 0


def _run_consolidate_identities(args: argparse.Namespace) -> int:
    from dataclasses import asdict

    from football.product.canonical_consolidation import run_canonical_consolidation

    with psycopg.connect(args.database_url) as conn:
        summaries = run_canonical_consolidation(
            conn,
            batch_size=args.batch_size,
            dry_run=args.dry_run,
        )
    print(json.dumps({k: asdict(v) for k, v in summaries.items()}, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
