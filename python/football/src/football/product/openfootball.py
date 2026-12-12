"""Bulk OpenFootball football.json discovery, parsing, caching, and import."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from datetime import timezone as dt_timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import Connection

from football.product.historical_backfill import (
    BackfillSummary,
    HistoricalBackfillStore,
    HistoricalMatch,
    KickoffPrecision,
    date_only_timestamp,
)
from football.product.historical_manifest import publish_manifest
from football.product.identity_admission import admit_provider_mappings
from football.product.provider_admission import require_provider_permission
from football.storage.transactions import require_idle_connection

PROVIDER_CODE = "openfootball"
REPOSITORY_URL = "https://github.com/openfootball/football.json.git"
PARSER_VERSION = "openfootball-product-v5"
LOGGER = logging.getLogger(__name__)
_GIT_NETWORK_TIMEOUT_SECONDS = 300.0
_GIT_LOCAL_TIMEOUT_SECONDS = 30.0
# "HH:MM UTC+N" (or UTC-N, UTC+H:MM), as the "-full" files state their kickoffs.
_UTC_OFFSET_TIME = re.compile(r"(\d{1,2}):(\d{2})\s*UTC([+-])(\d{1,2})(?::(\d{2}))?")
_SEASON = re.compile(r"^(?:19|20)\d{2}(?:[-_]\d{2,4})?$")
_COUNTRIES = {
    "at": "Austria",
    "be": "Belgium",
    "br": "Brazil",
    "ch": "Switzerland",
    "cz": "Czech Republic",
    "de": "Germany",
    "dk": "Denmark",
    "en": "England",
    "es": "Spain",
    "fr": "France",
    "gr": "Greece",
    "ie": "Ireland",
    "it": "Italy",
    "jp": "Japan",
    "mx": "Mexico",
    "nl": "Netherlands",
    "no": "Norway",
    "pl": "Poland",
    "pt": "Portugal",
    "ro": "Romania",
    "ru": "Russia",
    "sco": "Scotland",
    "se": "Sweden",
    "tr": "Turkey",
    "us": "USA",
}
_TIMEZONES = {
    "Austria": "Europe/Vienna",
    "Belgium": "Europe/Brussels",
    "Brazil": "America/Sao_Paulo",
    "Switzerland": "Europe/Zurich",
    "Czech Republic": "Europe/Prague",
    "Germany": "Europe/Berlin",
    "Denmark": "Europe/Copenhagen",
    "England": "Europe/London",
    "Spain": "Europe/Madrid",
    "France": "Europe/Paris",
    "Greece": "Europe/Athens",
    "Ireland": "Europe/Dublin",
    "Italy": "Europe/Rome",
    "Japan": "Asia/Tokyo",
    "Mexico": "America/Mexico_City",
    "Netherlands": "Europe/Amsterdam",
    "Norway": "Europe/Oslo",
    "Poland": "Europe/Warsaw",
    "Portugal": "Europe/Lisbon",
    "Romania": "Europe/Bucharest",
    "Russia": "Europe/Moscow",
    "Scotland": "Europe/London",
    "Sweden": "Europe/Stockholm",
    "Turkey": "Europe/Istanbul",
    "USA": "America/New_York",
}
# Kickoff clock by file prefix. The country label above stays as it is, because team
# and competition identities derive from it; only the clock is added. A prefix whose
# clock is unknown or spans several zones (au, mls, copa: Australia, MLS and the Copa
# Libertadores) keeps its date only, so a local time is never read as UTC.
_CLOCKS = {code: _TIMEZONES[country] for code, country in _COUNTRIES.items()} | {
    "ar": "America/Argentina/Buenos_Aires",
    "cn": "Asia/Shanghai",
    "co": "America/Bogota",
    "dz": "Africa/Algiers",
    "eg": "Africa/Cairo",
    "hu": "Europe/Budapest",
    "ma": "Africa/Casablanca",
    # The UEFA catalogue uses CET/CEST across host countries.
    "uefa": "Europe/Berlin",
}
# Files whose local times upstream states one hour early
# (UPSTREAM_2025_26_LOCAL_MINUS_ONE_HOUR_TIMES in config/provider-integrity/policy-v1.json).
# Their dates are right, so a kickoff read from them keeps its date only.
SHIFTED_TIME_FILES = frozenset(
    f"2025-26/{competition}.json"
    for competition in (
        "at.1", "be.1", "de.2", "en.3", "en.4", "es.2", "fr.2", "gr.1", "it.2", "sco.1", "tr.1",
    )
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class OpenFootballCatalogEntry:
    provider: str
    source_revision: str
    season: str
    source_file: Path
    competition_name: str
    match_count: int
    completed_match_count: int


def update_mirror(mirror: Path, repository: str = REPOSITORY_URL) -> str:
    mirror.parent.mkdir(parents=True, exist_ok=True)
    if (mirror / ".git").exists():
        try:
            subprocess.run(
                ["git", "-C", str(mirror), "fetch", "--depth=1", "origin", "master"],
                check=True,
                capture_output=True,
                timeout=_GIT_NETWORK_TIMEOUT_SECONDS,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            revision = _local_revision(mirror)
            LOGGER.warning("OpenFootball refresh failed; using cached revision %s", revision)
            return revision
        subprocess.run(
            ["git", "-C", str(mirror), "checkout", "--detach", "FETCH_HEAD"],
            check=True,
            capture_output=True,
            timeout=_GIT_LOCAL_TIMEOUT_SECONDS,
        )
    else:
        subprocess.run(
            ["git", "clone", "--depth=1", repository, str(mirror)],
            check=True,
            capture_output=True,
            timeout=_GIT_NETWORK_TIMEOUT_SECONDS,
        )
    return _local_revision(mirror)


def discover_catalog(root: Path, source_revision: str) -> list[OpenFootballCatalogEntry]:
    catalog: list[OpenFootballCatalogEntry] = []
    if not root.is_dir():
        raise ValueError(f"OpenFootball mirror does not exist: {root}")
    for season_dir in sorted(path for path in root.iterdir() if path.is_dir()):
        if not _SEASON.fullmatch(season_dir.name):
            continue
        for source_file in sorted(season_dir.glob("*.json")):
            # A "-full" file repeats its base file's matches with other team spellings
            # (UPSTREAM_FULL_FILES_DUPLICATE_BASE_FILES); importing both duplicates them.
            base = source_file.with_name(source_file.name.removesuffix("-full.json") + ".json")
            if source_file.name.endswith("-full.json") and base.is_file():
                continue
            try:
                payload = json.loads(source_file.read_text(encoding="utf-8-sig"))
            except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                continue
            if not isinstance(payload, dict) or not isinstance(payload.get("matches"), list):
                continue
            matches = payload["matches"]
            completed = sum(_completed(match) for match in matches if isinstance(match, dict))
            catalog.append(
                OpenFootballCatalogEntry(
                    provider=PROVIDER_CODE,
                    source_revision=source_revision,
                    season=season_dir.name,
                    source_file=source_file,
                    competition_name=str(payload.get("name") or source_file.stem),
                    match_count=len(matches),
                    completed_match_count=completed,
                )
            )
    return catalog


def parse_competition(entry: OpenFootballCatalogEntry) -> list[HistoricalMatch]:
    payload = json.loads(entry.source_file.read_text(encoding="utf-8-sig"))
    competition_id = entry.source_file.stem
    country = _COUNTRIES.get(competition_id.split(".", 1)[0], "World")
    division = _division(competition_id)
    source_path = f"{entry.season}/{entry.source_file.name}"
    ids = match_ids(source_path, payload["matches"])
    parsed: list[HistoricalMatch] = []
    for index, raw in enumerate(payload["matches"], start=1):
        if not isinstance(raw, dict):
            continue
        score = raw.get("score")
        full_time = score.get("ft") if isinstance(score, dict) else None
        if (
            not isinstance(full_time, list)
            or len(full_time) != 2
            or any(
                isinstance(value, bool) or not isinstance(value, int) or value < 0
                for value in full_time
            )
        ):
            continue
        home = _team_name(raw.get("team1"))
        away = _team_name(raw.get("team2"))
        if not home or not away or home == away:
            continue
        kickoff, precision = _kickoff(raw, competition_id, entry.season)
        parsed.append(
            HistoricalMatch(
                provider_match_id=ids[index],
                provider_competition_id=competition_id,
                competition_name=entry.competition_name,
                country=country,
                division=division,
                season=entry.season,
                home_team_id=home,
                home_team_name=home,
                away_team_id=away,
                away_team_name=away,
                kickoff_at=kickoff,
                kickoff_precision=precision,
                home_goals=full_time[0],
                away_goals=full_time[1],
                source_path=source_path,
                previous_provider_match_ids=(f"{source_path}#{index}",),
            )
        )
    return parsed


def match_ids(source_path: str, entries: Iterable[object]) -> dict[int, str]:
    """Provider match IDs by 1-based entry index: oriented teams and meeting number.

    Position-based IDs moved whenever upstream inserted or reordered an entry. A
    meeting number counts this pairing's earlier entries in the file, so another
    match's insertion, a re-dated entry or a corrected score keeps the ID.
    """
    ids: dict[int, str] = {}
    meetings: Counter[tuple[str, str]] = Counter()
    for index, raw in enumerate(entries, start=1):
        if not isinstance(raw, dict):
            continue
        pair = (_team_name(raw.get("team1")), _team_name(raw.get("team2")))
        if not all(pair):
            continue
        meetings[pair] += 1
        ids[index] = f"{source_path}#{pair[0]}|{pair[1]}|{meetings[pair]}"
    return ids


def run_backfill(
    connection: Connection[Any],
    *,
    mirror: Path,
    data_root: Path,
    season: str | None = None,
    competition: str | None = None,
    country: str | None = None,
    update: bool = True,
) -> dict[str, object]:
    require_idle_connection(connection, "OpenFootball backfill")
    # Refuse before fetching anything; the database triggers enforce the same decision.
    require_provider_permission(connection, PROVIDER_CODE)
    connection.commit()
    revision = update_mirror(mirror) if update else _local_revision(mirror)
    catalog = discover_catalog(mirror, revision)
    selected = [
        item
        for item in catalog
        if (season is None or item.season == season)
        and (competition is None or competition.casefold() in item.competition_name.casefold())
        and (
            country is None
            or _COUNTRIES.get(item.source_file.stem.split(".", 1)[0], "World").casefold()
            == country.casefold()
        )
    ]
    summary = BackfillSummary(
        provider=PROVIDER_CODE,
        source_revision=revision,
        resources_discovered=len(catalog),
        seasons=len({item.season for item in selected}),
        competitions=len({item.source_file.stem for item in selected}),
    )
    observed_at = datetime.now(UTC)
    store = HistoricalBackfillStore(
        connection,
        PROVIDER_CODE,
        "OpenFootball",
        PARSER_VERSION,
        data_root=data_root,
    )
    for item in selected:
        # A decision taken during the run stops it before the next file.
        require_provider_permission(connection, PROVIDER_CODE, scope={"source_revision": revision})
        payload = item.source_file.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        provider_path = f"{item.season}/{item.source_file.name}"
        manifest_path = publish_manifest(
            data_root,
            provider=PROVIDER_CODE,
            source_identity=REPOSITORY_URL,
            source_revision=revision,
            acquired_at=observed_at,
            resources=[(provider_path, f"{PROVIDER_CODE}/{revision}/{provider_path}", payload)],
        )
        if store.resource_already_imported(provider_path, digest):
            summary.resources_cached += 1
            connection.commit()
            continue
        matches = parse_competition(item)
        snapshot = store.ensure_snapshot(
            source_identity=REPOSITORY_URL,
            source_revision=revision,
            acquired_at=observed_at,
            manifest_path=manifest_path,
            repository=REPOSITORY_URL,
            git_sha=revision,
        )
        resource_id = store.record_resource(
            snapshot_id=snapshot,
            provider_path=provider_path,
            payload=payload,
            media_type="application/json",
            acquired_at=observed_at,
            import_pending=True,
        )
        summary.resources_changed += 1
        connection.commit()
        summary.matches_parsed += len(matches)
        for match in matches:
            result = store.import_match(match, snapshot, observed_at)
            _count_result(summary, result)
            connection.commit()
        store.complete_resource_import(resource_id)
        connection.commit()
    summary.competition_mappings_created = store.competition_mappings_created
    summary.team_mappings_created = store.team_mappings_created
    admit_provider_mappings(connection, data_root, PROVIDER_CODE, commit_each=True)
    connection.commit()
    return summary.to_dict()


def _kickoff(
    raw: dict[str, object], competition_id: str, season: str | None
) -> tuple[datetime, KickoffPrecision]:
    day = datetime.strptime(str(raw["date"]), "%Y-%m-%d")
    raw_time = raw.get("time")
    offset = _UTC_OFFSET_TIME.fullmatch(raw_time.strip()) if isinstance(raw_time, str) else None
    if offset is not None:
        hour, minute, sign, offset_hours, offset_minutes = offset.groups()
        stated = timedelta(hours=int(offset_hours), minutes=int(offset_minutes or 0))
        local = day.replace(
            hour=int(hour),
            minute=int(minute),
            tzinfo=dt_timezone(stated if sign == "+" else -stated),
        )
        return local.astimezone(UTC), "EXACT"
    timezone = _CLOCKS.get(competition_id.split(".", 1)[0])
    if (
        timezone is not None
        and f"{season}/{competition_id}.json" not in SHIFTED_TIME_FILES
        and isinstance(raw_time, str)
        and re.fullmatch(r"\d{1,2}:\d{2}", raw_time)
    ):
        hour, minute = (int(part) for part in raw_time.split(":"))
        local = day.replace(hour=hour, minute=minute, tzinfo=ZoneInfo(timezone))
        return local.astimezone(UTC), "EXACT"
    return date_only_timestamp(day.replace(tzinfo=UTC)), "DATE_ONLY"


def _team_name(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        candidate = value.get("name") or value.get("title")
        return candidate.strip() if isinstance(candidate, str) else ""
    return ""


def _completed(match: dict[str, object]) -> bool:
    score = match.get("score")
    full_time = score.get("ft") if isinstance(score, dict) else None
    return (
        isinstance(full_time, list)
        and len(full_time) == 2
        and all(
            isinstance(value, int) and not isinstance(value, bool) and value >= 0
            for value in full_time
        )
    )


def _division(provider_competition_id: str) -> int | None:
    suffix = provider_competition_id.rsplit(".", 1)[-1]
    return int(suffix) if suffix.isdigit() and int(suffix) > 0 else None


def _local_revision(mirror: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(mirror), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        timeout=_GIT_LOCAL_TIMEOUT_SECONDS,
    )
    revision = result.stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("OpenFootball mirror returned an invalid source revision")
    return revision


def _count_result(summary: BackfillSummary, result: str) -> None:
    if result == "inserted":
        summary.matches_inserted += 1
    elif result == "existing":
        summary.matches_existing += 1
    elif result == "conflict":
        summary.result_conflicts += 1
    elif result == "identity_conflict":
        summary.identity_conflicts += 1
    elif result == "kickoff_revision":
        summary.kickoff_revisions += 1
    else:
        summary.mapping_failures += 1
