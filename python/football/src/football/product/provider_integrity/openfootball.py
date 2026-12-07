"""OpenFootball assessment: population, raw re-reads, independent values and runs.

``FULL`` assesses every current OpenFootball match mapping. ``VERIFICATION``
re-derives the records a ``FULL`` run flagged from retained raw bytes (the OpenFootball
mirror at its imported revision and Football-Data.co.uk CSVs); other records stay
``NOT_ASSESSED``. ``TRIAL`` reads an upstream revision from a mirror that was never
imported and runs the checks that need no product data. Product data is read in one
REPEATABLE READ, READ ONLY transaction; only assessment rows are written.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from jsonschema.exceptions import ValidationError
from psycopg import Connection
from psycopg.pq import TransactionStatus

from football.product import openfootball
from football.product.football_data_uk import parse_csv_resource
from football.product.historical_manifest import verify_manifest
from football.product.provider_integrity import engine
from football.product.provider_integrity.checks import (
    DATABASE,
    DUPLICATE_CHECKS,
    FULL,
    OFFICIAL,
    OTHER_FIXTURE,
    RAW,
    SAME_FIXTURE,
    TRIAL,
    VERIFICATION,
    Context,
    IndependentValue,
    RawEntry,
    Record,
    run_checks,
    season_span,
)
from football.product.provider_integrity.policies import Policy
from football.storage.raw import ImmutableFileStore

PROVIDER = openfootball.PROVIDER_CODE
FOOTBALL_DATA_UK = "football_data_uk"
_FINAL = {"FINISHED", "AWARDED"}
_RAW_ERRORS = (OSError, ValueError, KeyError, TypeError, ValidationError)


@dataclass(frozen=True, slots=True)
class Retained:
    payload: bytes | None
    path: Path | None
    status: str


class RetainedBytes:
    """Reads a provider resource from its byte-verified manifest, once per resource."""

    def __init__(self, data_root: Path) -> None:
        self.data_root = data_root
        self.files = ImmutableFileStore(data_root)
        self._cache: dict[tuple[str, str], Retained] = {}
        self._rows: dict[tuple[str, str], dict[str, Any]] = {}

    def read(
        self,
        provider: str,
        manifest_path: str | None,
        source_identity: str | None,
        registered_revision: str | None,
        provider_path: str,
    ) -> Retained:
        if not manifest_path or not source_identity or not registered_revision:
            return Retained(None, None, "NOT_RETAINED")
        key = (manifest_path, provider_path)
        if key not in self._cache:
            self._cache[key] = self._read(
                provider, manifest_path, source_identity, registered_revision, provider_path
            )
        return self._cache[key]

    def football_data_uk_row(
        self, manifest: str | None, identity: str | None, registered: str | None, native: str
    ) -> Any:
        """The Football-Data.co.uk row behind a native ID, re-parsed from retained bytes.

        Archive members are not re-read.
        """
        provider_path = native.split("#", 1)[0]
        if "!" in provider_path:
            return None
        key = (manifest or "", provider_path)
        if key not in self._rows:
            bytes_ = self.read(FOOTBALL_DATA_UK, manifest, identity, registered, provider_path)
            try:
                matches = (
                    parse_csv_resource(bytes_.payload, source_path=provider_path, season=None)
                    if bytes_.payload is not None
                    else []
                )
            except _RAW_ERRORS:
                matches = []
            self._rows[key] = {match.provider_match_id: match for match in matches}
        return self._rows[key].get(native)

    def _read(
        self, provider: str, manifest_path: str, identity: str, registered: str, provider_path: str
    ) -> Retained:
        if not registered.startswith("manifest-v1:"):
            return Retained(None, None, "NOT_RETAINED")
        revision = registered.removeprefix("manifest-v1:").rsplit(":", 1)[0]
        try:
            manifest, _ = verify_manifest(
                self.data_root, manifest_path, provider, identity, revision, verify_resources=False
            )
        except _RAW_ERRORS:
            return Retained(None, None, "MANIFEST_UNREADABLE")
        entry = next(
            (r for r in manifest["resources"] if r["provider_path"] == provider_path), None
        )
        if entry is None:
            return Retained(None, None, "NOT_IN_MANIFEST")
        path = self.files.path_for(entry["raw_path"])
        try:
            payload = path.read_bytes()
        except OSError:
            return Retained(None, None, "NOT_RETAINED")
        if (
            len(payload) != entry["size_bytes"]
            or hashlib.sha256(payload).hexdigest() != entry["sha256"]
        ):
            return Retained(None, None, "CHECKSUM_MISMATCH")
        return Retained(payload, path, "RETAINED")


def raw_entries(path: Path, source_path: str, revision: str) -> dict[int, RawEntry]:
    """Every entry of one football.json file, with the current parser's reading."""
    payload: dict[str, Any] = dict(json.loads(path.read_text(encoding="utf-8-sig")))
    season = source_path.split("/", 1)[0]
    entry = openfootball.OpenFootballCatalogEntry(
        provider=PROVIDER,
        source_revision=revision,
        season=season,
        source_file=path,
        competition_name=str(payload.get("name") or path.stem),
        match_count=0,
        completed_match_count=0,
    )
    parsed = {match.provider_match_id: match for match in openfootball.parse_competition(entry)}
    ids = openfootball.match_ids(source_path, payload.get("matches", []))
    entries: dict[int, RawEntry] = {}
    for index, raw in enumerate(payload.get("matches", []), start=1):
        if not isinstance(raw, dict):
            continue
        try:
            day = datetime.strptime(str(raw.get("date")), "%Y-%m-%d").date()
        except ValueError:
            continue
        score: dict[str, Any] = raw["score"] if isinstance(raw.get("score"), dict) else {}
        full_time = score.get("ft")
        goals: list[int] | None = (
            full_time
            if isinstance(full_time, list)
            and len(full_time) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in full_time)
            else None
        )
        native_id = ids.get(index, f"{source_path}#{index}")
        match = parsed.get(native_id)
        entries[index] = RawEntry(
            index=index,
            day=day,
            time=str(raw["time"]) if raw.get("time") is not None else None,
            home=_team_name(raw.get("team1")),
            away=_team_name(raw.get("team2")),
            home_goals=goals[0] if goals else None,
            away_goals=goals[1] if goals else None,
            round=str(raw["round"]) if raw.get("round") is not None else None,
            score_keys=tuple(sorted(str(key) for key in score)),
            parsed_kickoff=match.kickoff_at if match else None,
            parsed_precision=match.kickoff_precision if match else None,
            native_id=native_id,
        )
    return entries


def _team_name(value: object) -> str:
    if isinstance(value, dict):
        value = value.get("name") or value.get("title")
    return value.strip() if isinstance(value, str) else ""


def _by_native_id(entries: dict[int, RawEntry]) -> dict[str, RawEntry]:
    """Raw entries by position-based (``path#7``, before parser v4) and stable IDs."""
    found = {
        f"{entry.native_id.split('#', 1)[0]}#{index}": entry for index, entry in entries.items()
    }
    found.update((entry.native_id, entry) for entry in entries.values())
    return found


# -- product data -----------------------------------------------------------------------

_LATEST = """LEFT JOIN LATERAL (
        SELECT d.home_team_id, d.away_team_id, d.eligible
          FROM football.product_match_history_decisions d
         WHERE d.fixture_id = {fixture}
         ORDER BY d.decided_at DESC, d.decision_id DESC LIMIT 1) latest ON true"""

_RECORDS = f"""
WITH provider AS (SELECT id FROM football.providers WHERE code = %(provider)s),
current_mappings AS (
    SELECT m.match_id, m.provider_match_id, m.source_snapshot_id
      FROM football.match_provider_mappings m
     WHERE m.provider_id = (SELECT id FROM provider) AND m.valid_to IS NULL),
targets AS (
    SELECT m.provider_match_id, count(DISTINCT m.match_id) AS fixtures
      FROM football.match_provider_mappings m
     WHERE m.provider_id = (SELECT id FROM provider)
     GROUP BY m.provider_match_id HAVING count(DISTINCT m.match_id) > 1)
SELECT c.match_id, c.provider_match_id, h.source_provider_code = %(provider)s,
       h.kickoff_at, h.source_kickoff_precision, h.home_goals, h.away_goals,
       h.home_team_id, h.away_team_id,
       coalesce(latest.home_team_id, h.home_team_id), coalesce(latest.away_team_id, h.away_team_id),
       coalesce(latest.eligible, false), r.resolution_status, r.representative_fixture_id,
       s.id, s.manifest_path, s.source_identity, s.source_revision, s.git_sha,
       res.parser_version, coalesce(t.fixtures, 1)
  FROM current_mappings c
  LEFT JOIN football.product_team_match_history h ON h.fixture_id = c.match_id
  {_LATEST.format(fixture="c.match_id")}
  LEFT JOIN football.fixture_identity_resolutions r
         ON r.member_fixture_id = c.match_id AND r.active
  JOIN football.source_snapshots s ON s.id = CASE
         WHEN h.source_provider_code = %(provider)s THEN h.source_snapshot_id
         ELSE c.source_snapshot_id END
  LEFT JOIN football.source_resources res
         ON res.source_snapshot_id = s.id
        AND res.provider_path = split_part(c.provider_match_id, '#', 1)
  LEFT JOIN targets t ON t.provider_match_id = c.provider_match_id
 ORDER BY c.provider_match_id
"""

_HISTORY = f"""
SELECT h.fixture_id, h.source_provider_code,
       coalesce(latest.home_team_id, h.home_team_id), coalesce(latest.away_team_id, h.away_team_id),
       h.kickoff_at, h.source_kickoff_precision, h.home_goals, h.away_goals
  FROM football.product_team_match_history h
  {_LATEST.format(fixture="h.fixture_id")}
 WHERE h.source_provider_code <> %s
"""

_OBSERVATIONS = """
SELECT DISTINCT ON (o.provider_code, o.provider_match_id)
       o.canonical_fixture_id, o.provider_code, o.provider_match_id, o.kickoff_at,
       o.home_score, o.away_score, o.canonical_status
  FROM football.product_provider_fixture_observations o
 WHERE o.canonical_fixture_id = ANY(%s) AND o.provider_code <> %s
 ORDER BY o.provider_code, o.provider_match_id, o.observed_at DESC, o.observation_id DESC
"""

_CONFLICTS = """
SELECT canonical_match_id, conflict_id, existing_provider_code, existing_home_goals,
       existing_away_goals, incoming_provider_code, incoming_home_goals, incoming_away_goals
  FROM football.product_source_result_conflicts WHERE canonical_match_id = ANY(%s)
"""

_OFFICIAL = """
SELECT fixture_id, decision_id, publisher_code, official_home, official_away, score_basis
  FROM football.official_result_decisions
 WHERE fixture_id = ANY(%s) AND outcome = ANY(%s) AND official_home IS NOT NULL
"""

_RAW_MAPPINGS = """
SELECT m.match_id, m.provider_match_id, s.manifest_path, s.source_identity, s.source_revision
  FROM football.match_provider_mappings m
  JOIN football.providers p ON p.id = m.provider_id AND p.code = %s
  JOIN football.source_snapshots s ON s.id = m.source_snapshot_id
 WHERE m.valid_to IS NULL AND m.match_id = ANY(%s)
"""

_TEAM_TARGETS = """
SELECT DISTINCT target FROM (
    SELECT unnest(ARRAY[
        m.team_id,
        football.product_team_identity_at(m.id, statement_timestamp()),
        football.product_team_merge_at(
            coalesce(football.product_team_identity_at(m.id, statement_timestamp()), m.team_id),
            statement_timestamp())]) AS target
      FROM football.team_provider_mappings m
      JOIN football.providers p ON p.id = m.provider_id AND p.code = %s
     WHERE m.valid_to IS NULL) targets
 WHERE target IS NOT NULL
"""

_EFFECTIVE_TEAM = """LEFT JOIN LATERAL (
        SELECT coalesce(
                   football.product_team_merge_at(
                       coalesce(football.product_team_identity_at(m.id, statement_timestamp()),
                                m.team_id), statement_timestamp()),
                   football.product_team_identity_at(m.id, statement_timestamp()),
                   m.team_id) AS team
          FROM football.team_provider_mappings m
          JOIN football.providers p ON p.id = m.provider_id AND p.code = c.provider_code
         WHERE m.provider_team_id = c.incoming_facts ->> '{side}_provider_team_id'
           AND m.valid_to IS NULL
         ORDER BY m.valid_from DESC NULLS LAST LIMIT 1) {side} ON true"""

_INGESTION_CONFLICTS = f"""
SELECT c.existing_fixture_ids, c.provider_code, c.provider_match_id, c.incoming_facts,
       s.manifest_path, s.source_identity, s.source_revision, home.team, away.team
  FROM football.fixture_identity_ingestion_conflicts c
  JOIN football.source_snapshots s ON s.id = c.source_snapshot_id
  {_EFFECTIVE_TEAM.format(side="home")}
  {_EFFECTIVE_TEAM.format(side="away")}
 WHERE c.existing_fixture_ids && %s::uuid[] AND c.provider_code <> %s
"""

_OPERATIONAL = """
SELECT count(r.id) FILTER (WHERE r.parse_status = 'failed'), max(s.acquired_at)
  FROM football.source_snapshots s
  JOIN football.providers p ON p.id = s.provider_id AND p.code = %s
  LEFT JOIN football.source_resources r ON r.source_snapshot_id = s.id
"""


@dataclass(slots=True)
class Population:
    records: list[Record]
    watermark: datetime
    operational: engine.Operational
    revisions: list[str]


def load_population(
    connection: Connection[Any], policy: Policy, data_root: Path, provider: str = PROVIDER
) -> Population:
    """Every current mapping with raw and independent values, read in one snapshot.

    At top level the read runs in its own REPEATABLE READ, READ ONLY transaction;
    inside a caller's transaction it reads that transaction's snapshot.
    """
    top = connection.info.transaction_status == TransactionStatus.IDLE
    with connection.transaction():
        if top:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        return _load(connection, policy, data_root, provider)


def _load(
    connection: Connection[Any], policy: Policy, data_root: Path, provider: str
) -> Population:
    row = connection.execute("SELECT transaction_timestamp()").fetchone()
    assert row is not None
    watermark: datetime = row[0]
    rows = connection.execute(_RECORDS, {"provider": provider}).fetchall()
    retained = RetainedBytes(data_root)
    records: list[Record] = []
    revisions: set[str] = set()
    parsed: dict[tuple[str, str], dict[str, RawEntry]] = {}
    for (
        fixture_id,
        native_id,
        own,
        kickoff,
        precision,
        home_goals,
        away_goals,
        home_raw,
        away_raw,
        home,
        away,
        eligible,
        resolution,
        representative,
        snapshot_id,
        manifest,
        identity,
        registered,
        git_sha,
        parser,
        targets,
    ) in rows:
        source_path = native_id.split("#", 1)[0]
        record = Record(
            provider=provider,
            subject_kind="MATCH_MAPPING",
            subject_id=str(fixture_id),
            native_id=native_id,
            source_path=source_path,
            fixture_id=fixture_id,
            snapshot_id=snapshot_id,
            source_revision=git_sha,
            kickoff_at=kickoff if own else None,
            precision=precision if own else None,
            home_goals=home_goals if own else None,
            away_goals=away_goals if own else None,
            home_team=home,
            away_team=away,
            eligible=eligible,
            recorded_parser=parser,
            resolution_status=resolution,
            representative_fixture_id=representative,
            native_id_targets=int(targets),
            stored_teams=(home_raw, away_raw) if own else None,
        )
        if git_sha:
            revisions.add(git_sha)
        bytes_ = retained.read(provider, manifest, identity, registered, source_path)
        record.raw_status = bytes_.status
        if bytes_.path is not None:
            key = (manifest, source_path)
            if key not in parsed:
                try:
                    parsed[key] = _by_native_id(
                        raw_entries(bytes_.path, source_path, git_sha or "")
                    )
                except _RAW_ERRORS:
                    parsed[key] = {}
            record.raw = parsed[key].get(native_id)
            if record.raw is None:
                record.raw_status = "ENTRY_MISSING"
        records.append(record)
    _attach_history(connection, records, policy, provider)
    fixtures = [record.fixture_id for record in records if record.fixture_id is not None]
    _attach_observations(connection, records, fixtures, provider)
    _attach_conflicts(connection, records, fixtures, provider)
    _attach_official(connection, records, fixtures, policy)
    _attach_football_data_uk(connection, records, retained)
    _attach_ingestion_conflicts(connection, records, retained, provider)
    _attach_team_identity(connection, records, provider)
    failed, latest = connection.execute(_OPERATIONAL, (provider,)).fetchone() or (0, None)
    return Population(
        records, watermark, engine.Operational(int(failed or 0), latest), sorted(revisions)
    )


def _by_fixture(records: list[Record]) -> dict[UUID, list[Record]]:
    grouped: dict[UUID, list[Record]] = defaultdict(list)
    for record in records:
        if record.fixture_id is not None:
            grouped[record.fixture_id].append(record)
    return grouped


def _attach_history(
    connection: Connection[Any], records: list[Record], policy: Policy, provider: str
) -> None:
    """Other providers' history rows: same events, reversed pairings and date-shift candidates."""
    pairs: dict[tuple[UUID, UUID], list[tuple[Any, ...]]] = defaultdict(list)
    for row in connection.execute(_HISTORY, (provider,)):
        pairs[(row[2], row[3])].append(row)
    pair_counts: dict[tuple[str, Any, Any], int] = defaultdict(int)
    for record in records:
        pair_counts[(record.source_path, record.home_team, record.away_team)] += 1
    tolerance = policy.date_tolerance_days
    for record in records:
        day = record.value_day()
        if day is None or record.home_team is None or record.away_team is None:
            continue
        record.pair_count_in_file = pair_counts[
            (record.source_path, record.home_team, record.away_team)
        ]
        span = season_span(record.season, policy.season_margin_days)
        for reversed_, key in (
            (False, (record.home_team, record.away_team)),
            (True, (record.away_team, record.home_team)),
        ):
            for fixture, other, _h, _a, kickoff, precision, home_goals, away_goals in pairs.get(
                key, ()
            ):
                gap = abs((kickoff.date() - day).days)
                value = IndependentValue(
                    provider=other,
                    reference=str(fixture),
                    relation=SAME_FIXTURE if fixture == record.fixture_id else OTHER_FIXTURE,
                    derivation=DATABASE,
                    kickoff_at=kickoff,
                    precision=precision or "EXACT",
                    home_goals=away_goals if reversed_ else home_goals,
                    away_goals=home_goals if reversed_ else away_goals,
                    reversed=reversed_,
                )
                if gap <= tolerance:
                    record.independent.append(value)
                elif (
                    not reversed_
                    and gap <= policy.max_shift_days
                    and span is not None
                    and span[0] <= kickoff.date() <= span[1]
                ):
                    record.shift_candidates.append(value)


def _attach_observations(
    connection: Connection[Any], records: list[Record], fixtures: list[UUID], provider: str
) -> None:
    grouped = _by_fixture(records)
    for fixture, other, native, kickoff, home, away, status in connection.execute(
        _OBSERVATIONS, (fixtures, provider)
    ):
        if status not in _FINAL or home is None:
            continue
        for record in grouped.get(fixture, ()):
            record.independent.append(
                IndependentValue(
                    provider=other,
                    reference=native,
                    relation=SAME_FIXTURE,
                    derivation=DATABASE,
                    kickoff_at=kickoff,
                    precision="EXACT",
                    home_goals=home,
                    away_goals=away,
                    basis="AWARDED" if status == "AWARDED" else None,
                )
            )


def _attach_conflicts(
    connection: Connection[Any], records: list[Record], fixtures: list[UUID], provider: str
) -> None:
    """Refused incoming results on the fixture; they carry a score but no kickoff."""
    grouped = _by_fixture(records)
    for fixture, conflict, *sides in connection.execute(_CONFLICTS, (fixtures,)):
        for other, home, away in (sides[0:3], sides[3:6]):
            if other == provider:
                continue
            for record in grouped.get(fixture, ()):
                if record.kickoff_at is None:
                    continue
                record.independent.append(
                    IndependentValue(
                        provider=other,
                        reference=f"conflict:{conflict}",
                        relation=SAME_FIXTURE,
                        derivation=DATABASE,
                        kickoff_at=record.kickoff_at,
                        precision="UNKNOWN",
                        home_goals=home,
                        away_goals=away,
                    )
                )


def _attach_official(
    connection: Connection[Any], records: list[Record], fixtures: list[UUID], policy: Policy
) -> None:
    grouped = _by_fixture(records)
    for fixture, decision, publisher, home, away, basis in connection.execute(
        _OFFICIAL, (fixtures, sorted(policy.official_outcomes))
    ):
        for record in grouped.get(fixture, ()):
            if record.value_day() is None:
                continue
            kickoff = record.kickoff_at or datetime.combine(record.value_day(), datetime.min.time())  # type: ignore[arg-type]
            record.independent.append(
                IndependentValue(
                    provider=f"official_{publisher}",
                    reference=f"official:{decision}",
                    relation=OFFICIAL,
                    derivation=RAW,
                    kickoff_at=kickoff,
                    precision="UNKNOWN",
                    home_goals=home,
                    away_goals=away,
                    basis=None if basis in {"REGULATION_90", "UNKNOWN"} else basis,
                )
            )


def _attach_football_data_uk(
    connection: Connection[Any], records: list[Record], retained: RetainedBytes
) -> None:
    """Football-Data.co.uk rows re-read from retained CSV bytes, on the fixture or its twins.

    A mapping on a fixture was admitted for that fixture's oriented teams, so its row
    has the fixture's orientation. Date-shift candidates are re-read the same way.
    """
    targets: dict[UUID, list[tuple[Record, bool, bool]]] = defaultdict(list)
    for record in records:
        if record.fixture_id is not None:
            targets[record.fixture_id].append((record, False, False))
        for shift, values in ((False, record.independent), (True, record.shift_candidates)):
            for value in values:
                if value.provider == FOOTBALL_DATA_UK and value.relation == OTHER_FIXTURE:
                    targets[UUID(value.reference)].append((record, value.reversed, shift))
    for fixture, native, match in _football_data_uk_rows(connection, retained, list(targets)):
        for record, reversed_, shift in targets[fixture]:
            value = IndependentValue(
                provider=FOOTBALL_DATA_UK,
                reference=native,
                relation=SAME_FIXTURE if fixture == record.fixture_id else OTHER_FIXTURE,
                derivation=RAW,
                kickoff_at=match.kickoff_at,
                precision=match.kickoff_precision,
                home_goals=match.away_goals if reversed_ else match.home_goals,
                away_goals=match.home_goals if reversed_ else match.away_goals,
                reversed=reversed_,
            )
            (record.shift_candidates if shift else record.independent).append(value)


def _football_data_uk_rows(
    connection: Connection[Any], retained: RetainedBytes, fixtures: list[UUID]
) -> list[tuple[UUID, str, Any]]:
    """(fixture, native ID, parsed row) for current mappings whose CSV bytes are retained."""
    if not fixtures:
        return []
    found = []
    for fixture, native, manifest, identity, registered in connection.execute(
        _RAW_MAPPINGS, (FOOTBALL_DATA_UK, fixtures)
    ):
        match = retained.football_data_uk_row(manifest, identity, registered, native)
        if match is not None:
            found.append((fixture, native, match))
    return found


def _attach_ingestion_conflicts(
    connection: Connection[Any], records: list[Record], retained: RetainedBytes, provider: str
) -> None:
    """Records another provider offered for this fixture and identity admission refused.

    Orientation comes from the incoming provider's team mappings (accepted identity),
    never from names; a record whose teams do not resolve to this pairing is skipped.
    Football-Data.co.uk records are also re-derived from their retained CSV bytes.
    """
    grouped = _by_fixture(records)
    fixtures = list(grouped)
    if not fixtures:
        return
    for (
        existing,
        other,
        native,
        facts,
        manifest,
        identity,
        registered,
        home,
        away,
    ) in connection.execute(_INGESTION_CONFLICTS, (fixtures, provider)):
        if not isinstance(facts.get("home_goals"), int) or not isinstance(
            facts.get("away_goals"), int
        ):
            continue
        raw = (
            retained.football_data_uk_row(manifest, identity, registered, native)
            if other == FOOTBALL_DATA_UK
            else None
        )
        for fixture in existing:
            for record in grouped.get(fixture, ()):
                if {home, away} != {record.home_team, record.away_team} or home == away:
                    continue
                reversed_ = home != record.home_team
                kickoff = datetime.fromisoformat(facts["kickoff_at"])
                values = [(DATABASE, kickoff, "UNKNOWN", facts["home_goals"], facts["away_goals"])]
                if raw is not None:
                    values.append(
                        (RAW, raw.kickoff_at, raw.kickoff_precision, raw.home_goals, raw.away_goals)
                    )
                for derivation, at, precision, home_goals, away_goals in values:
                    record.independent.append(
                        IndependentValue(
                            provider=other,
                            reference=native,
                            relation=SAME_FIXTURE,
                            derivation=derivation,
                            kickoff_at=at,
                            precision=precision,
                            home_goals=away_goals if reversed_ else home_goals,
                            away_goals=home_goals if reversed_ else away_goals,
                            reversed=reversed_,
                        )
                    )


def _attach_team_identity(
    connection: Connection[Any], records: list[Record], provider: str
) -> None:
    targets = {row[0] for row in connection.execute(_TEAM_TARGETS, (provider,))}
    if not targets:
        return
    for record in records:
        teams = record.stored_teams
        if teams is None:
            continue
        record.orphaned_team_sides = tuple(
            side
            for side, team in zip(("home", "away"), teams, strict=True)
            if team is not None and team not in targets
        )


# -- runs -------------------------------------------------------------------------------


def latest_full(connection: Connection[Any], provider: str = PROVIDER) -> UUID | None:
    row = connection.execute(
        """SELECT assessment_id FROM football.provider_integrity_assessments
            WHERE provider_code = %s AND kind = 'FULL' AND status = 'COMPLETED'
            ORDER BY finished_at DESC LIMIT 1""",
        (provider,),
    ).fetchone()
    return None if row is None else UUID(str(row[0]))


def flagged_subjects(connection: Connection[Any], basis: UUID) -> dict[str, dict[str, int]]:
    """Subjects with an open non-duplicate finding in the basis run, by check and status."""
    flagged: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for subject, check, status in connection.execute(
        """SELECT subject_id, check_code, status FROM football.provider_integrity_findings
            WHERE assessment_id = %s AND status IN ('CONFIRMED', 'SUSPECTED', 'DISPUTED')
              AND NOT (check_code = ANY(%s))""",
        (basis, sorted(DUPLICATE_CHECKS)),
    ):
        flagged[subject][f"{check}:{status}"] += 1
    return flagged


def assess(
    connection: Connection[Any],
    *,
    kind: str,
    policy: Policy,
    data_root: Path,
    actor: str,
    basis: UUID | None = None,
    provider: str = PROVIDER,
    stop: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Run a FULL or VERIFICATION assessment of OpenFootball and persist it.

    The checks judge the whole population at once (duplicates, kickoff patterns per
    file), so a run cannot be split. ``stop`` (a release waiting to cut over) ends it
    between loading and checking or before it completes; the run is recorded as
    failed with AssessmentCancelled and the next run starts again.
    """

    def cancel_if_asked() -> None:
        if stop is not None and stop():
            raise AssessmentCancelled("cancelled for a release cutover")

    if kind not in {FULL, VERIFICATION}:
        raise ValueError("OpenFootball database assessments are FULL or VERIFICATION")
    flagged: dict[str, dict[str, int]] | None = None
    if kind == VERIFICATION:
        with connection.transaction():
            basis = basis or latest_full(connection, provider)
            if basis is None:
                raise LookupError("a VERIFICATION run needs a completed FULL assessment")
            flagged = flagged_subjects(connection, basis)
    definition = {
        "provider": provider,
        "subject": "current match_provider_mappings (valid_to IS NULL)",
        "assessed": "all"
        if flagged is None
        else "subjects with an open non-duplicate finding in the basis run",
        "data_root_raw": "byte-verified historical manifests",
    }

    def body() -> dict[str, Any]:
        cancel_if_asked()
        population = load_population(connection, policy, data_root, provider)
        cancel_if_asked()
        context = Context(policy, kind, population.watermark, openfootball.PARSER_VERSION)
        records = population.records
        assessed = (
            {r.subject_id for r in records}
            if flagged is None
            else set(flagged) & {r.subject_id for r in records}
        )
        findings = run_checks(records, context)
        cancel_if_asked()
        summary: dict[str, Any] = {
            "kickoff_patterns": kickoff_patterns(records, findings),
            "revisions": population.revisions,
        }
        if flagged is not None:
            summary["reconciliation"] = reconcile(flagged, findings, assessed)
        return {
            "records": records,
            "findings": findings,
            "assessed": assessed,
            "watermark": population.watermark,
            "operational": population.operational,
            "source_revision": population.revisions[0] if len(population.revisions) == 1 else None,
            "summary": summary,
        }

    return _persisted(
        connection,
        policy,
        body,
        provider=provider,
        kind=kind,
        actor=actor,
        population_definition=definition,
        basis=basis,
    )


class AssessmentCancelled(Exception):
    """A release waited; nothing but the failed run record was written."""


def _persisted(
    connection: Connection[Any],
    policy: Policy,
    body: Callable[[], dict[str, Any]],
    **start: Any,
) -> dict[str, Any]:
    """Start a run, compute it, then complete it; a failure is recorded on the run."""
    with connection.transaction():
        assessment_id = engine.start(connection, policy=policy, **start)
    try:
        computed = body()
        with connection.transaction():
            return engine.complete(connection, assessment_id, policy=policy, **computed)
    except Exception as error:
        with connection.transaction():
            engine.fail(connection, assessment_id, f"{type(error).__name__}: {error}")
        raise


def kickoff_patterns(records: list[Record], findings: dict[str, Any]) -> list[dict[str, Any]]:
    """Modal kickoff offset per file among KICKOFF_OFFSET findings, as the audit reported."""
    offsets: dict[str, list[int]] = defaultdict(list)
    by_id = {record.subject_id: record for record in records}
    for subject, items in findings.items():
        for finding in items:
            if finding.check == "KICKOFF_OFFSET" and finding.status != "REFUTED":
                offsets[by_id[subject].source_path].extend(
                    finding.evidence["offsets_minutes"].values()
                )
    patterns = []
    for source_path, values in sorted(offsets.items()):
        mode = max(set(values), key=values.count)
        patterns.append(
            {
                "file": source_path,
                "n": len(values),
                "modal_offset_minutes": mode,
                "share_at_mode": round(values.count(mode) / len(values), 3),
            }
        )
    return patterns


def reconcile(
    flagged: dict[str, dict[str, int]], findings: dict[str, Any], assessed: set[str]
) -> dict[str, dict[str, int]]:
    """Per check: how the basis run's open findings fared when re-derived."""
    table: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for subject, checks in flagged.items():
        current = {f.check: f.status for f in findings.get(subject, ()) if not f.duplicate}
        for key in checks:
            check = key.split(":", 1)[0]
            outcome = (
                current.get(check, "NOT_REPRODUCED") if subject in assessed else "NOT_IN_POPULATION"
            )
            table[check]["basis"] += 1
            table[check][outcome] += 1
    return {check: dict(counts) for check, counts in sorted(table.items())}


def mirror_revision(mirror: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(mirror), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()


def trial_records(mirror: Path, revision: str) -> list[Record]:
    """Scored entries of a mirror at one revision, as an import would admit them."""
    records: list[Record] = []
    for item in openfootball.discover_catalog(mirror, revision):
        source_path = f"{item.season}/{item.source_file.name}"
        for entry in raw_entries(item.source_file, source_path, revision).values():
            if (
                entry.score() is None
                or not entry.home
                or not entry.away
                or entry.home == entry.away
            ):
                continue
            native = entry.native_id
            records.append(
                Record(
                    provider=PROVIDER,
                    subject_kind="PROVIDER_RECORD",
                    subject_id=native,
                    native_id=native,
                    source_path=source_path,
                    source_revision=revision,
                    precision=entry.parsed_precision,
                    raw=entry,
                    raw_status="MIRROR",
                )
            )
    return records


def trial(
    connection: Connection[Any],
    *,
    mirror: Path,
    policy: Policy,
    actor: str,
    revision: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """TRIAL: assess an upstream revision that was never imported; no product data is read."""
    found = mirror_revision(mirror)
    if revision is not None and revision != found:
        raise ValueError(f"mirror is at {found}, not the requested revision {revision}")
    records = trial_records(mirror, found)
    definition = {
        "provider": PROVIDER,
        "subject": "scored entries of the mirror",
        "revision": found,
    }
    watermark = now or datetime.now(UTC)

    def body() -> dict[str, Any]:
        return {
            "records": records,
            "findings": run_checks(
                records, Context(policy, TRIAL, watermark, openfootball.PARSER_VERSION)
            ),
            "assessed": {r.subject_id for r in records},
            "watermark": watermark,
            "operational": engine.Operational(),
            "summary": {"revision": found},
        }

    return _persisted(
        connection,
        policy,
        body,
        provider=PROVIDER,
        kind=TRIAL,
        actor=actor,
        population_definition=definition,
        source_revision=found,
    )
