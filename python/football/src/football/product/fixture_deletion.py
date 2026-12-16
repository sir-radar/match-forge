"""Governed physical deletion of consolidated duplicate fixtures (#883).

A duplicate resolution hides a copy and routes it to its survivor; the copy's rows stay.
This module removes such a copy for good when nothing but its own operational rows
refers to it, and keeps every other copy with its exact retention reason
(provider-integrity-center.md, Governed deletion):

1. ``assess``: every active ``DUPLICATE_RESOLVED`` copy with a served survivor. A copy
   is eligible when each reference to it is one this module moves to the survivor
   (``REPOINT``) or removes with a receipt (``DELETE``); a team-history row only when
   the survivor holds the same result. Any other reference, append-only evidence,
   a published forecast, another record's resolution or an unknown table, keeps it.
2. ``prepare``: the manifest (fixtures, survivor and rows per table, each with its
   ``manifest_sha256``), a backup of every row it touches with a restore check, and a
   rehearsal that executes the manifest batch by batch, verifies the result, fires the
   commit-time checks and rolls back. It is READY under the owner's standing, revocable
   authorization (AUTHORIZE_AUTOMATED_GOVERNED_DUPLICATE_DELETION_V1), else it waits
   for the owner's confirmation of ``manifest_sha256`` in Admin.
3. ``execute``: the disposition validator checks the authorization at each batch's
   commit, so a revocation stops the next batch. Per batch, re-plans each fixture and
   deletes it only if its plan still equals the rehearsed one; moves mappings and
   observations to the survivor, removes the rest, records ``CONSOLIDATED_DUPLICATE_V1``
   (if missing) and ``PROVIDER_INTEGRITY_DELETION_V1`` with the receipt, and leaves a
   tombstone in ``football.deleted_fixtures`` that stops any writer recreating the
   fixture. Append-only evidence that names the copy stays whole and resolves through
   the tombstone (archival identity retention).
4. ``run_cycle``: the nightly automatic loop of 2 and 3 until no safe progress is left.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import time
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg import Connection, sql

from football.product.domain import sha256_json
from football.product.resolution_dispositions import fixture_reconstruction, record_disposition

POLICY = "PROVIDER_INTEGRITY_DELETION_V1"
CLEANUP_RULE = "CONSOLIDATED_DUPLICATE_V1"
DECISION = "AUTHORIZE_AUTOMATED_GOVERNED_DUPLICATE_DELETION_V1"
INCIDENT = "github:sir-radar/match-forge#883"
# Fixtures per transaction. Each batch holds the identity fence (and per-fixture
# locks) until it commits, so it stays small: 200 held it for 11-16 minutes on
# 7 December 2026, with R08 and score refreshes queued behind it.
BATCH = 25
DEFAULT_CYCLE_LIMIT = 500
DEFAULT_REHEARSAL_LOCK_TIMEOUT_MS = 5_000
DEFAULT_EXECUTION_LOCK_TIMEOUT_MS = 10_000
DEFAULT_BATCH_STATEMENT_TIMEOUT_MS = 15_000
MIN_BATCH_TIMEOUT_MS = 1_000
ACTOR = "system:governed-fixture-deletion"
ALLOWED_MANIFEST_TRANSITIONS: dict[str, frozenset[str]] = {
    "AWAITING_OWNER": frozenset({"READY", "EXECUTING", "SUPERSEDED"}),
    "READY": frozenset({"EXECUTING", "SUPERSEDED"}),
    "EXECUTING": frozenset({"EXECUTED", "FAILED"}),
    "SUPERSEDED": frozenset({"READY", "AWAITING_OWNER"}),
    "EXECUTED": frozenset(),
    "FAILED": frozenset(),
}

# References moved to the survivor: the provider's match is the survivor's match.
REPOINT = (
    ("match_provider_mappings", "match_id"),
    ("product_provider_fixture_observations", "canonical_fixture_id"),
    ("product_provider_resource_observations", "canonical_fixture_id"),
)
# Operational rows removed with the copy, in deletion order; each is kept in the receipt.
DELETE = (
    ("product_context_report_refresh_work", "fixture_id"),
    ("product_forecast_refresh_work", "fixture_id"),
    ("product_result_recovery_state", "fixture_id"),
    # Per-fixture discovery work state (keyed by fixture): the survivor keeps its own.
    ("product_soccerway_fixture_discovery", "fixture_id"),
    # Successor rows first: removing a resolution refreshes its member's lineage.
    ("product_fixture_successors", "member_fixture_id"),
    ("fixture_identity_resolutions", "member_fixture_id"),
    # After the resolutions, whose trigger takes the identity-admission lock first.
    ("product_team_match_history", "fixture_id"),
    ("product_fixtures", "fixture_id"),
    ("matches", "id"),
)
HANDLED = set(REPOINT) | set(DELETE)
# Removed by the resolution trigger (SECURITY DEFINER), not by a direct delete.
SUCCESSORS = ("product_fixture_successors", "member_fixture_id")
FORECASTS = {"product_forecasts", "baseline_forecasts", "product_model_forecasts"}
# Append-only evidence kept whole and resolved through the copy's tombstone
# (archival identity retention, migration 20261206150002): never a blocker.
ARCHIVED = {
    ("product_provider_mapping_decisions", "candidate_fixture_id"),
    ("fixture_statistic_observations", "fixture_id"),
    ("fixture_statistic_decisions", "fixture_id"),
    ("official_result_decisions", "fixture_id"),
    ("product_result_review_cases", "fixture_id"),
    ("product_context_snapshots", "fixture_id"),
    # Publications: kept whole, but only once the survivor carries its own forecast
    # and every external prediction is settled (checked below).
    ("product_forecasts", "fixture_id"),
    ("external_predictions", "fixture_id"),
    ("external_prediction_bindings", "fixture_id"),
    ("external_prediction_context_matches", "fixture_id"),
}
MAX_CHAIN = 8

# Every foreign key to a fixture, and whether an append-only trigger guards its table.
_REFERENCES = """
SELECT c.conrelid::regclass::text, a.attname,
       EXISTS (SELECT 1 FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
               WHERE t.tgrelid=c.conrelid AND NOT t.tgisinternal AND (t.tgtype & 16)<>0
                 AND p.proname ~ '(reject|append_only|immutable)')
FROM pg_constraint c JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=c.conkey[1]
WHERE c.contype='f'
  AND c.confrelid IN ('football.matches'::regclass,'football.product_fixtures'::regclass)
ORDER BY 1,2
"""

_HIDDEN = """
SELECT r.member_fixture_id, s.successor_fixture_id, r.resolution_version, r.evidence_sha256,
       r.representative_fixture_id
FROM football.fixture_identity_resolutions r
LEFT JOIN football.product_fixture_successors s ON s.member_fixture_id=r.member_fixture_id
WHERE r.active AND r.resolution_status='DUPLICATE_RESOLVED'
  AND r.member_fixture_id<>r.representative_fixture_id
  AND (%(ids)s::uuid[] IS NULL OR r.member_fixture_id=ANY(%(ids)s::uuid[]))
"""


def _ids(rows: Sequence[Any]) -> list[UUID]:
    return [row[0] for row in rows]


def _references(connection: Connection[Any]) -> list[tuple[str, str, bool]]:
    return [
        (table.rsplit(".", 1)[-1], column, bool(append_only))
        for table, column, append_only in connection.execute(_REFERENCES).fetchall()
    ]


def _referenced(connection: Connection[Any], table: str, column: str, ids: list[UUID]) -> set[UUID]:
    return {
        row[0]
        for row in connection.execute(
            sql.SQL("SELECT DISTINCT {c} FROM {t} WHERE {c}=ANY(%s::uuid[])").format(
                c=sql.Identifier(column), t=sql.Identifier("football", table)
            ),
            (ids,),
        )
    }


def _retention_class(table: str, append_only: bool) -> str:
    if table in FORECASTS:
        return "PUBLISHED_FORECAST"
    return "APPEND_ONLY_EVIDENCE" if append_only else "REFERENCED"


def _served(connection: Connection[Any], ids: Sequence[UUID]) -> set[UUID]:
    return {
        row[0]
        for row in connection.execute(
            "SELECT fixture_id FROM football.product_serving_fixtures "
            "WHERE fixture_id=ANY(%s::uuid[])",
            (list(ids),),
        )
    }


def _flatten(connection: Connection[Any], hidden: Sequence[Any]) -> dict[UUID, UUID | None]:
    """Each copy's final served survivor: its successor (else its representative),
    followed through successor chains and deleted copies' tombstones."""
    current = {row[0]: row[1] or row[4] for row in hidden}
    final: dict[UUID, UUID | None] = {}
    for _ in range(MAX_CHAIN):
        served = _served(connection, [t for t in current.values() if t is not None])
        pending = {}
        for fixture, target in current.items():
            if target is not None and target in served and target != fixture:
                final[fixture] = target
            else:
                pending[fixture] = target
        if not pending:
            break
        nexts = dict(
            connection.execute(
                """SELECT s.member_fixture_id, s.successor_fixture_id
                   FROM football.product_fixture_successors s
                   WHERE s.member_fixture_id=ANY(%(ids)s::uuid[])
                   UNION ALL
                   SELECT d.fixture_id, football.live_fixture_id(d.fixture_id)
                   FROM football.deleted_fixtures d WHERE d.fixture_id=ANY(%(ids)s::uuid[])""",
                {"ids": [t for t in pending.values() if t is not None]},
            ).fetchall()
        )
        current = {f: nexts.get(t) if t is not None else None for f, t in pending.items()}
        current = {f: t for f, t in current.items() if t is not None and t != f}
        final.update({f: None for f in pending if f not in current})
    final.update({f: None for f in current if f not in final})
    return final


def assess(
    connection: Connection[Any], fixture_ids: Sequence[UUID] | None = None
) -> dict[str, Any]:
    """Eligible copies with their survivors, and every retained copy with its reasons."""
    hidden = connection.execute(
        _HIDDEN, {"ids": list(fixture_ids) if fixture_ids is not None else None}
    ).fetchall()
    ids = _ids(hidden)
    reasons: dict[UUID, list[str]] = defaultdict(list)
    survivors = _flatten(connection, hidden)
    for fixture, survivor in survivors.items():
        if survivor is None:
            reasons[fixture].append("NO_SERVED_SURVIVOR")
    for table, column, append_only in _references(connection):
        if (table, column) in HANDLED or (table, column) in ARCHIVED:
            continue
        if (table, column) == ("fixture_identity_resolutions", "representative_fixture_id"):
            for (fixture,) in connection.execute(
                """SELECT DISTINCT representative_fixture_id
                   FROM football.fixture_identity_resolutions
                   WHERE representative_fixture_id=ANY(%s::uuid[])
                     AND member_fixture_id<>representative_fixture_id""",
                (ids,),
            ):
                reasons[fixture].append("REPRESENTATIVE_OF_ANOTHER_RECORD")
            continue
        if (table, column) == ("product_fixture_successors", "successor_fixture_id"):
            for fixture in _referenced(connection, table, column, ids):
                reasons[fixture].append("SUCCESSOR_OF_ANOTHER_RECORD")
            continue
        for fixture in _referenced(connection, table, column, ids):
            reasons[fixture].append(f"{_retention_class(table, append_only)}:{table}.{column}")
    pairs = {fixture: survivor for fixture, survivor in survivors.items() if survivor}
    _case_and_result_reasons(connection, ids, pairs, reasons)
    eligible = [
        {"fixture_id": str(row[0]), "survivor_id": str(pairs[row[0]]), "resolution_version": row[2],
         "resolution_evidence_sha256": row[3]}
        for row in hidden if row[0] not in reasons
    ]  # fmt: skip
    return {
        "hidden": len(hidden),
        "eligible": sorted(eligible, key=lambda entry: entry["fixture_id"]),
        "retained": {str(fixture): sorted(set(found)) for fixture, found in reasons.items()},
    }


def _case_and_result_reasons(
    connection: Connection[Any],
    ids: list[UUID],
    pairs: dict[UUID, UUID],
    reasons: dict[UUID, list[str]],
) -> None:
    """History and finals the survivor lacks, publications without a counterpart, and
    cases not closed as consolidated: complementary data a deletion must never lose."""
    params = {"members": list(pairs), "survivors": list(pairs.values())}
    # A history row goes only when the survivor holds the same result.
    for (fixture,) in connection.execute(
        """SELECT h.fixture_id FROM football.product_team_match_history h
           JOIN unnest(%(members)s::uuid[], %(survivors)s::uuid[]) p(member, survivor)
             ON p.member=h.fixture_id
           LEFT JOIN football.product_team_match_history t ON t.fixture_id=p.survivor
           WHERE t.fixture_id IS NULL OR t.home_goals<>h.home_goals
                 OR t.away_goals<>h.away_goals""",
        params,
    ):
        reasons[fixture].append("HISTORY_NOT_ON_SURVIVOR")
    # A final the copy holds must already be the survivor's.
    for (fixture,) in connection.execute(
        """SELECT m.fixture_id FROM football.product_fixtures m
           JOIN unnest(%(members)s::uuid[], %(survivors)s::uuid[]) p(member, survivor)
             ON p.member=m.fixture_id
           JOIN football.product_fixtures t ON t.fixture_id=p.survivor
           WHERE m.status IN ('FINISHED','AWARDED') AND m.home_score IS NOT NULL
             AND (t.status NOT IN ('FINISHED','AWARDED')
                  OR t.home_score IS DISTINCT FROM m.home_score
                  OR t.away_score IS DISTINCT FROM m.away_score)""",
        params,
    ):
        reasons[fixture].append("RESULT_NOT_ON_SURVIVOR")
    # Statistics are never a blocker: a copy's FINAL observations stay whole (archival
    # identity retention) and football.consolidated_fixture() maps the tombstoned copy
    # to its survivor, so the statistics reconciliation decides the survivor from them
    # now if it is qualified history, else as soon as it becomes so.
    # A published forecast is archived only when the match keeps one on its survivor.
    for (fixture,) in connection.execute(
        """SELECT DISTINCT f.fixture_id FROM football.product_forecasts f
           JOIN unnest(%(members)s::uuid[], %(survivors)s::uuid[]) p(member, survivor)
             ON p.member=f.fixture_id
           WHERE NOT EXISTS (SELECT 1 FROM football.product_forecasts t
                             WHERE t.fixture_id=p.survivor)""",
        params,
    ):
        reasons[fixture].append("FORECAST_NOT_ON_SURVIVOR")
    # An external prediction must be settled before its fixture row can go.
    for (fixture,) in connection.execute(
        """SELECT DISTINCT e.fixture_id FROM football.external_predictions e
           WHERE e.fixture_id=ANY(%(members)s::uuid[]) AND NOT EXISTS (
               SELECT 1 FROM football.external_prediction_results r
               WHERE r.prediction_id=e.prediction_id)""",
        params,
    ):
        reasons[fixture].append("UNSETTLED_EXTERNAL_PREDICTION")
    for key, disposition, rule in connection.execute(
        """SELECT d.case_key,d.disposition,d.rule FROM football.resolution_case_dispositions d
           WHERE d.case_key=ANY(%s::text[]) AND NOT EXISTS (
               SELECT 1 FROM football.resolution_case_dispositions n
               WHERE n.supersedes=d.disposition_id)""",
        ([f"fixture_record:{fixture}" for fixture in ids],),
    ):
        if rule != CLEANUP_RULE:
            reasons[UUID(key.split(":", 1)[1])].append(f"CASE_{disposition}")


def _rows(
    connection: Connection[Any], table: str, column: str, ids: list[UUID]
) -> dict[UUID, list[dict[str, Any]]]:
    rows: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
    for key, row in connection.execute(
        sql.SQL(
            "SELECT {c}, to_jsonb(t) FROM {t} t WHERE {c}=ANY(%s::uuid[]) ORDER BY 2::text"
        ).format(c=sql.Identifier(column), t=sql.Identifier("football", table)),
        (ids,),
    ):
        rows[key].append(row)
    return rows


def _plan(
    connection: Connection[Any], entries: Sequence[dict[str, Any]]
) -> dict[str, dict[str, int]]:
    """Rows per table for each fixture: what the manifest names and execution re-checks."""
    ids = [UUID(entry["fixture_id"]) for entry in entries]
    plans: dict[str, dict[str, int]] = {str(fixture): {} for fixture in ids}
    for action, tables in (("repoint", REPOINT), ("delete", DELETE)):
        for table, column in tables:
            for key, count in connection.execute(
                sql.SQL("SELECT {c},count(*) FROM {t} WHERE {c}=ANY(%s::uuid[]) GROUP BY 1").format(
                    c=sql.Identifier(column), t=sql.Identifier("football", table)
                ),
                (ids,),
            ):
                plans[str(key)][f"{action}:{table}.{column}"] = count
    return plans


def build_manifest(connection: Connection[Any], limit: int | None = None) -> dict[str, Any]:
    assessment = assess(connection)
    entries = assessment["eligible"][:limit] if limit else assessment["eligible"]
    plans = _plan(connection, entries)
    fixtures = [{**entry, "rows": plans[entry["fixture_id"]]} for entry in entries]
    tables: Counter[str] = Counter()
    for entry in fixtures:
        tables.update(entry["rows"])
    retained = Counter(reason for found in assessment["retained"].values() for reason in found)
    body = {"policy": POLICY, "fixtures": fixtures, "tables": dict(sorted(tables.items()))}
    return {
        **body,
        "manifest_sha256": sha256_json(body),
        "dependency_check_sha256": sha256_json(plans),
        "hidden": assessment["hidden"],
        "retained_records": len(assessment["retained"]),
        "retained_reasons": dict(retained.most_common()),
        "retained": assessment["retained"],
    }


def _batches(entries: Sequence[dict[str, Any]]) -> Iterator[Sequence[dict[str, Any]]]:
    for start in range(0, len(entries), BATCH):
        yield entries[start : start + BATCH]


# ------------------------------------------------------------------------ backup


def backup(
    connection: Connection[Any],
    manifest: dict[str, Any],
    root: Path,
    *,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Every row the manifest touches, as JSON lines, with a verified read-back."""
    target = root / "backups" / "fixture-deletion" / f"{manifest['manifest_sha256']}.jsonl.gz"
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".partial")
    counts: Counter[str] = Counter()
    try:
        with gzip.open(partial, "wt", encoding="utf-8") as stream:
            for batch in _batches(manifest["fixtures"]):
                if _budget_expired(deadline):
                    raise _BudgetExpired
                ids = [UUID(entry["fixture_id"]) for entry in batch]
                for table, column in (*REPOINT, *DELETE):
                    for key, rows in _rows(connection, table, column, ids).items():
                        for row in rows:
                            line = json.dumps(
                                {"table": table, "key": str(key), "row": row},
                                sort_keys=True,
                                default=str,
                            )
                            stream.write(f"{line}\n")
                            counts[table] += 1
        partial.replace(target)
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    # Restore check: the file reads back whole and holds exactly the planned rows.
    restored: Counter[str] = Counter()
    with gzip.open(target, "rt", encoding="utf-8") as stream:
        for line in stream:
            restored[json.loads(line)["table"]] += 1
    planned: Counter[str] = Counter()
    for name, count in manifest["tables"].items():
        planned[name.split(":", 1)[1].split(".", 1)[0]] += count
    if restored != counts or +restored != +planned:
        raise RuntimeError(
            f"backup does not hold the planned rows: {dict(restored)} != {dict(planned)}"
        )
    return {
        "backup_id": f"fixture-deletion/{manifest['manifest_sha256'][:16]}/{digest[:16]}",
        "backup_sha256": digest,
        "path": str(target),
        "rows": dict(sorted(counts.items())),
        "restore_verified": True,
    }


# ------------------------------------------------------------------------ execution


class _Rehearsed(Exception):
    """Raised inside a rehearsal batch to roll it back."""


class _BudgetExpired(Exception):
    """Raised when a configured deletion time budget expires inside prepare/rehearse."""


class _BatchInterrupted(Exception):
    """Raised when a rehearsal batch hits lock contention or statement timeout."""


def _deadline(budget: timedelta | None) -> float | None:
    if budget is None:
        return None
    return time.monotonic() + max(0.0, budget.total_seconds())


def _budget_expired(deadline: float | None) -> bool:
    return deadline is not None and time.monotonic() >= deadline


def _effective_timeout_ms(default_ms: int, deadline: float | None) -> int:
    if deadline is None:
        return default_ms
    remaining_ms = round((deadline - time.monotonic()) * 1000)
    return max(MIN_BATCH_TIMEOUT_MS, min(default_ms, remaining_ms))


def _apply_batch_timeouts(
    connection: Connection[Any], *, lock_timeout_ms: int, statement_timeout_ms: int
) -> None:
    connection.execute("SELECT set_config('lock_timeout', %s, true)", (f"{lock_timeout_ms}ms",))
    connection.execute(
        "SELECT set_config('statement_timeout', %s, true)", (f"{statement_timeout_ms}ms",)
    )


def _record_cases(
    connection: Connection[Any],
    batch: Sequence[dict[str, Any]],
    receipts: dict[str, dict[UUID, list[dict[str, Any]]]],
    deletion: dict[str, Any] | None,
) -> dict[UUID, str]:
    """Close each case as consolidated if it is not yet, then record its deletion.

    Returns the reason each deleted history row's ineligible decision names.
    """
    reasons: dict[UUID, str] = {}
    for entry in batch:
        fixture, survivor = UUID(entry["fixture_id"]), UUID(entry["survivor_id"])
        key = f"fixture_record:{fixture}"
        head = connection.execute(
            """SELECT d.rule FROM football.resolution_case_dispositions d
               WHERE d.case_key=%s AND NOT EXISTS (
                   SELECT 1 FROM football.resolution_case_dispositions n
                   WHERE n.supersedes=d.disposition_id)""",
            (key,),
        ).fetchone()
        if head is None:
            record_disposition(
                connection,
                case_key=key,
                rule=CLEANUP_RULE,
                actor=ACTOR,
                reason=f"Consolidated into {survivor} by duplicate resolution "
                f"{entry['resolution_version']}",
                evidence={
                    "survivor_id": str(survivor),
                    "identity_proof": {
                        "resolution_version": entry["resolution_version"],
                        "evidence_sha256": entry["resolution_evidence_sha256"],
                    },
                    "references_migrated_sha256": sha256_json(entry["rows"]),
                    "retention": {"status": "DELETION_ELIGIBLE", "policy": POLICY},
                },
                reconstruction=fixture_reconstruction(connection, fixture),
            )
        if deletion is None:
            # The rehearsal writes the tombstone too (rolled back with the batch), so
            # the evidence guards see exactly what the deletion will do.
            connection.execute(
                """INSERT INTO football.deleted_fixtures
                       (fixture_id,successor_fixture_id,case_key,manifest_sha256,disposition_id)
                   VALUES (%s,%s,%s,repeat('0',64),gen_random_uuid())""",
                (fixture, survivor, key),
            )
            reasons[fixture] = "deleted:rehearsal"
            continue
        disposition = record_disposition(
            connection,
            case_key=key,
            rule=POLICY,
            actor=ACTOR,
            reason=f"Physically removed; its identity lives on {survivor}",
            evidence={
                **deletion,
                "survivor_id": str(survivor),
                "dependency_check_sha256": sha256_json(entry["rows"]),
                "deleted_rows": {table: rows.get(fixture, []) for table, rows in receipts.items()},
            },
        )
        connection.execute(
            """INSERT INTO football.deleted_fixtures
                   (fixture_id,successor_fixture_id,case_key,manifest_sha256,disposition_id)
               VALUES (%s,%s,%s,%s,%s)""",
            (fixture, survivor, key, deletion["manifest_sha256"], disposition),
        )
        reasons[fixture] = f"deleted:{disposition}"
    return reasons


# Before a history row goes, an ineligible decision naming its deletion: earlier
# knowledge cutoffs still resolve, and current eligibility cannot keep a deleted row.
_INELIGIBLE_HISTORY = """
INSERT INTO football.product_match_history_decisions (
    fixture_id, competition_id, home_team_id, away_team_id, kickoff_at, home_goals,
    away_goals, home_xg, away_xg, source_provider_code, source_snapshot_id,
    source_kickoff_precision, eligible, reason, source_known_at)
SELECT h.fixture_id, h.competition_id, h.home_team_id, h.away_team_id, h.kickoff_at,
       h.home_goals, h.away_goals, h.home_xg, h.away_xg, h.source_provider_code,
       h.source_snapshot_id, h.source_kickoff_precision, false, p.reason, s.acquired_at
FROM football.product_team_match_history h
JOIN unnest(%s::uuid[], %s::text[]) p(fixture, reason) ON p.fixture=h.fixture_id
JOIN football.source_snapshots s ON s.id=h.source_snapshot_id
"""


def _apply_batch(
    connection: Connection[Any],
    batch: Sequence[dict[str, Any]],
    deletion: dict[str, Any] | None,
    timings: Counter[str] | None = None,
) -> dict[str, int]:
    """Delete one batch; ``deletion`` carries the confirmed evidence, or None to rehearse.

    ``timings`` collects milliseconds per step, the receipt's lock-duration evidence.
    """
    clock = [time.monotonic()]

    def lap(step: str) -> None:
        now = time.monotonic()
        if timings is not None:
            timings[step] += round((now - clock[0]) * 1000)
        clock[0] = now

    ids = [UUID(entry["fixture_id"]) for entry in batch]
    survivors = [UUID(entry["survivor_id"]) for entry in batch]
    receipts = {
        table: _rows(connection, table, column, ids) for table, column in (*REPOINT, *DELETE)
    }
    lap("receipts")
    reasons = _record_cases(connection, batch, receipts, deletion)
    lap("cases")
    counts: Counter[str] = Counter()
    for table, column in REPOINT:
        result = connection.execute(
            sql.SQL(
                "UPDATE {t} SET {c}=p.survivor "
                "FROM unnest(%s::uuid[],%s::uuid[]) p(fixture,survivor) WHERE {t}.{c}=p.fixture"
            ).format(t=sql.Identifier("football", table), c=sql.Identifier(column)),
            (ids, survivors),
        )
        counts[f"repoint:{table}.{column}"] = result.rowcount
        lap(f"repoint:{table}")
    for table, column in DELETE:
        if (table, column) == SUCCESSORS:
            # Derived lineage the worker may not write (v3 ownership matrix): deleting
            # the copy's resolution below refreshes it as the table owner.
            continue
        if table == "product_team_match_history":
            connection.execute(_INELIGIBLE_HISTORY, (list(reasons), list(reasons.values())))
        result = connection.execute(
            sql.SQL("DELETE FROM {t} WHERE {c}=ANY(%s::uuid[])").format(
                t=sql.Identifier("football", table), c=sql.Identifier(column)
            ),
            (ids,),
        )
        counts[f"delete:{table}.{column}"] = result.rowcount
        lap(f"delete:{table}")
        if table == "fixture_identity_resolutions":
            lineage = connection.execute(
                "SELECT count(*) FROM football.product_fixture_successors "
                "WHERE member_fixture_id=ANY(%s::uuid[])",
                (ids,),
            ).fetchone()
            if lineage and lineage[0]:
                raise RuntimeError(f"successor refresh left {lineage[0]} lineage rows")
            counts["delete:{}.{}".format(*SUCCESSORS)] = sum(
                len(rows) for rows in receipts["product_fixture_successors"].values()
            )
    # Fire the commit-time integrity checks now, inside this batch.
    connection.execute("SET CONSTRAINTS ALL IMMEDIATE")
    lap("deferred_checks")
    left = connection.execute(
        "SELECT count(*) FROM football.matches WHERE id=ANY(%s::uuid[])", (ids,)
    ).fetchone()
    unserved = connection.execute(
        """SELECT count(*) FROM unnest(%s::uuid[]) s(id) WHERE NOT EXISTS (
               SELECT 1 FROM football.product_serving_fixtures f WHERE f.fixture_id=s.id)""",
        (list(set(survivors)),),
    ).fetchone()
    if (left and left[0]) or (unserved and unserved[0]):
        raise RuntimeError(f"batch verification failed: {left[0] if left else 0} left, "
                           f"{unserved[0] if unserved else 0} survivors unserved")  # fmt: skip
    return dict(counts)


def _equal_plan(
    connection: Connection[Any], batch: Sequence[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Fixtures still eligible with the confirmed survivor and rows; the rest are kept."""
    ids = [UUID(entry["fixture_id"]) for entry in batch]
    fresh = {entry["fixture_id"]: entry for entry in assess(connection, ids)["eligible"]}
    plans = _plan(connection, list(fresh.values()))
    same, changed = [], []
    for entry in batch:
        now = fresh.get(entry["fixture_id"])
        if (
            now
            and now["survivor_id"] == entry["survivor_id"]
            and plans[entry["fixture_id"]] == entry["rows"]
        ):
            same.append(entry)
        else:
            changed.append(entry["fixture_id"])
    return same, changed


def rehearse(
    connection: Connection[Any],
    manifest: dict[str, Any],
    *,
    budget: timedelta | None = None,
    deadline: float | None = None,
    lock_timeout_ms: int = DEFAULT_REHEARSAL_LOCK_TIMEOUT_MS,
    statement_timeout_ms: int = DEFAULT_BATCH_STATEMENT_TIMEOUT_MS,
) -> dict[str, Any]:
    """Execute every batch, verify it and roll it back; counts must equal the manifest."""
    effective_deadline = deadline if deadline is not None else _deadline(budget)
    started = time.monotonic()
    counts: Counter[str] = Counter()
    timings: Counter[str] = Counter()
    longest = 0
    for batch in _batches(manifest["fixtures"]):
        if _budget_expired(effective_deadline):
            connection.rollback()
            raise _BudgetExpired
        batch_started = time.monotonic()
        # Each batch is its own top-level transaction, so its rollback also undoes
        # SET CONSTRAINTS and nothing of it can reach a commit.
        connection.rollback()
        try:
            with connection.transaction():
                _apply_batch_timeouts(
                    connection,
                    lock_timeout_ms=_effective_timeout_ms(lock_timeout_ms, effective_deadline),
                    statement_timeout_ms=_effective_timeout_ms(
                        statement_timeout_ms, effective_deadline
                    ),
                )
                counts.update(_apply_batch(connection, batch, None, timings))
                raise _Rehearsed
        except _Rehearsed:
            pass
        except _TRANSIENT as error:
            connection.rollback()
            raise _BatchInterrupted(type(error).__name__) from error
        longest = max(longest, round((time.monotonic() - batch_started) * 1000))
    matched = {name: counts.get(name, 0) for name in manifest["tables"]} == manifest["tables"]
    receipt = {
        "manifest_sha256": manifest["manifest_sha256"],
        "fixtures": len(manifest["fixtures"]),
        "counts": dict(sorted(counts.items())),
        "counts_match_manifest": matched,
        "rolled_back": True,
        "duration_ms": round((time.monotonic() - started) * 1000),
        "batch_size": BATCH,
        "longest_batch_ms": longest,
        "timings_ms": dict(sorted(timings.items())),
    }
    if not matched:
        raise RuntimeError(f"rehearsal counts differ from the manifest: {receipt['counts']}")
    return receipt


def prepare(
    connection: Connection[Any],
    root: Path,
    limit: int | None = None,
    *,
    budget: timedelta | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Build, back up and rehearse a manifest, then store it for the owner's confirmation."""
    effective_deadline = deadline if deadline is not None else _deadline(budget)
    if _budget_expired(effective_deadline):
        connection.rollback()
        return {"status": "BUDGET_SPENT"}
    manifest = build_manifest(connection, limit)
    summary = {
        "fixtures": len(manifest["fixtures"]),
        "tables": manifest["tables"],
        "hidden": manifest["hidden"],
        "retained_records": manifest["retained_records"],
        "retained_reasons": manifest["retained_reasons"],
        "dependency_check_sha256": manifest["dependency_check_sha256"],
    }
    if not manifest["fixtures"]:
        return {"status": "NOTHING_TO_DELETE", **summary}
    existing = connection.execute(
        "SELECT status FROM football.fixture_deletion_manifests WHERE manifest_sha256=%s",
        (manifest["manifest_sha256"],),
    ).fetchone()
    if existing and existing[0] == "SUPERSEDED":
        # The same plan again: its backup and rehearsal still describe it exactly.
        status = "READY" if standing_authorization(connection) else "AWAITING_OWNER"
        assert status in ALLOWED_MANIFEST_TRANSITIONS["SUPERSEDED"]
        with connection.transaction():
            connection.execute(
                """UPDATE football.fixture_deletion_manifests
                   SET status = CASE
                       WHEN manifest_sha256 = %(sha)s THEN %(status)s
                       ELSE 'SUPERSEDED'
                   END
                   WHERE manifest_sha256 = %(sha)s OR status IN ('READY', 'AWAITING_OWNER')""",
                {"sha": manifest["manifest_sha256"], "status": status},
            )
        return {"status": status, "manifest_sha256": manifest["manifest_sha256"], **summary}
    if existing:
        # READY, AWAITING_OWNER, EXECUTING or EXECUTED as recorded; FAILED stays
        # escalated to the owner and is never retried as it is.
        return {"status": existing[0], "manifest_sha256": manifest["manifest_sha256"], **summary}
    if _budget_expired(effective_deadline):
        connection.rollback()
        return {"status": "BUDGET_SPENT", **summary}
    try:
        saved = backup(connection, manifest, root, deadline=effective_deadline)
        connection.commit()
        if _budget_expired(effective_deadline):
            connection.rollback()
            return {"status": "BUDGET_SPENT", **summary}
        rehearsal = rehearse(connection, manifest, deadline=effective_deadline)
    except _BudgetExpired:
        connection.rollback()
        return {"status": "BUDGET_SPENT", **summary}
    except _BatchInterrupted as error:
        connection.rollback()
        return {"status": "INTERRUPTED", "error": str(error), **summary}
    rehearsal["backup_id"] = saved["backup_id"]
    status = "READY" if standing_authorization(connection) else "AWAITING_OWNER"
    with connection.transaction():
        # A stale manifest is never executed: the fresh one replaces it.
        connection.execute(
            """UPDATE football.fixture_deletion_manifests SET status='SUPERSEDED'
               WHERE status IN ('READY','AWAITING_OWNER')"""
        )
        connection.execute(
            """INSERT INTO football.fixture_deletion_manifests
                   (manifest_sha256,manifest,summary,backup_id,backup_sha256,rehearsal,
                    rehearsal_receipt_sha256,status)
               VALUES (%s,%s::jsonb,%s::jsonb,%s,%s,%s::jsonb,%s,%s)""",
            (
                manifest["manifest_sha256"],
                json.dumps(
                    {key: manifest[key] for key in ("policy", "fixtures", "tables", "retained")}
                ),
                json.dumps({**summary, "backup": saved}),
                saved["backup_id"],
                saved["backup_sha256"],
                json.dumps(rehearsal),
                sha256_json(rehearsal),
                status,
            ),
        )
    return {"status": status, "manifest_sha256": manifest["manifest_sha256"],
            "backup_id": saved["backup_id"], "rehearsal": rehearsal, **summary}  # fmt: skip


def standing_authorization(connection: Connection[Any]) -> UUID | None:
    """The owner's standing deletion authorization in force, or None once revoked."""
    row = connection.execute("SELECT football.standing_deletion_authorization()").fetchone()
    return UUID(str(row[0])) if row and row[0] else None


def _authorization(connection: Connection[Any], manifest_sha256: str) -> dict[str, str] | None:
    confirmation = connection.execute(
        """SELECT confirmation_id FROM football.owner_confirmations
           WHERE subject_kind='DELETION_MANIFEST' AND subject_sha256=%s
           ORDER BY confirmed_at DESC LIMIT 1""",
        (manifest_sha256,),
    ).fetchone()
    if confirmation is not None:
        return {"kind": "OWNER_CONFIRMATION", "id": str(confirmation[0])}
    standing = standing_authorization(connection)
    if standing is not None:
        return {"kind": "STANDING", "id": str(standing), "decision": DECISION}
    return None


_TRANSIENT = (
    psycopg.errors.LockNotAvailable,
    psycopg.errors.QueryCanceled,
    psycopg.errors.SerializationFailure,
    psycopg.errors.DeadlockDetected,
)


def execute(
    connection: Connection[Any],
    manifest_sha256: str,
    *,
    budget: timedelta | None = None,
    deadline: float | None = None,
    lock_timeout_ms: int = DEFAULT_EXECUTION_LOCK_TIMEOUT_MS,
    statement_timeout_ms: int = DEFAULT_BATCH_STATEMENT_TIMEOUT_MS,
) -> dict[str, Any]:
    """Run an authorized manifest batch by batch; resumable, never beyond the rehearsed
    plan. A revocation stops it before the next batch; a failed check marks it FAILED
    for the owner (the only escalation)."""
    effective_deadline = deadline if deadline is not None else _deadline(budget)
    row = connection.execute(
        """SELECT manifest,backup_id,rehearsal_receipt_sha256,status
           FROM football.fixture_deletion_manifests WHERE manifest_sha256=%s""",
        (manifest_sha256,),
    ).fetchone()
    if row is None:
        raise ValueError(f"unknown deletion manifest {manifest_sha256}")
    manifest, backup_id, rehearsal_sha, status = row
    if status not in {"READY", "AWAITING_OWNER", "EXECUTING"}:
        raise ValueError(f"deletion manifest {manifest_sha256} is {status}")
    authorization = _authorization(connection, manifest_sha256)
    if authorization is None:
        connection.rollback()
        return {"status": "AWAITING_OWNER", "manifest_sha256": manifest_sha256}
    if _budget_expired(effective_deadline):
        connection.rollback()
        return {"status": "BUDGET_SPENT", "manifest_sha256": manifest_sha256, "deleted": 0}
    connection.execute(
        "UPDATE football.fixture_deletion_manifests SET status='EXECUTING' "
        "WHERE manifest_sha256=%s",
        (manifest_sha256,),
    )
    connection.commit()
    deletion = {
        "manifest_sha256": manifest_sha256,
        "backup_id": backup_id,
        "rehearsal_receipt_sha256": rehearsal_sha,
        "verification_assessment_id": f"fixture-deletion-assessment:{manifest_sha256}",
        "incident_id": INCIDENT,
        "authorization": authorization,
    }
    started = time.monotonic()
    counts: Counter[str] = Counter()
    # ``done``: deleted by this run; ``earlier``: by an interrupted run it resumes.
    done = kept = earlier = longest = 0
    changed: list[str] = []
    timings: Counter[str] = Counter()
    for batch in _batches(manifest["fixtures"]):
        if _budget_expired(effective_deadline):
            connection.rollback()
            return {
                "status": "BUDGET_SPENT",
                "manifest_sha256": manifest_sha256,
                "deleted": done,
                "deleted_before_resume": earlier,
                "kept_changed_since_rehearsal": kept,
                "duration_ms": round((time.monotonic() - started) * 1000),
                "batch_size": BATCH,
                "longest_batch_ms": longest,
                "timings_ms": dict(sorted(timings.items())),
            }
        pending = connection.execute(
            "SELECT fixture_id FROM football.deleted_fixtures WHERE fixture_id=ANY(%s::uuid[])",
            ([UUID(entry["fixture_id"]) for entry in batch],),
        ).fetchall()
        gone = {str(row[0]) for row in pending}
        batch = [entry for entry in batch if entry["fixture_id"] not in gone]
        earlier += len(gone)
        if not batch:
            continue
        batch_started = time.monotonic()
        outcome = _guarded_batch(
            connection,
            manifest_sha256,
            batch,
            deletion,
            timings,
            lock_timeout_ms=_effective_timeout_ms(lock_timeout_ms, effective_deadline),
            statement_timeout_ms=_effective_timeout_ms(statement_timeout_ms, effective_deadline),
        )
        longest = max(longest, round((time.monotonic() - batch_started) * 1000))
        if isinstance(outcome, dict):
            return {**outcome, "deleted": done + outcome.get("deleted", 0)}
        same, differ, applied = outcome
        counts.update(applied)
        changed += differ
        kept += len(differ)
        done += len(same)
        connection.commit()
    execution = {
        "deleted": done,
        "deleted_before_resume": earlier,
        "kept_changed_since_rehearsal": kept,
        "changed": changed[:200],
        "counts": dict(sorted(counts.items())),
        "duration_ms": round((time.monotonic() - started) * 1000),
        "batch_size": BATCH,
        "longest_batch_ms": longest,
        "timings_ms": dict(sorted(timings.items())),
        "authorization": authorization,
    }
    connection.execute(
        """UPDATE football.fixture_deletion_manifests
           SET status='EXECUTED',execution=%s::jsonb,executed_at=clock_timestamp()
           WHERE manifest_sha256=%s""",
        (json.dumps(execution), manifest_sha256),
    )
    connection.commit()
    return {"status": "EXECUTED", "manifest_sha256": manifest_sha256, **execution}


def _guarded_batch(
    connection: Connection[Any],
    manifest_sha256: str,
    batch: Sequence[dict[str, Any]],
    deletion: dict[str, Any],
    timings: Counter[str] | None = None,
    *,
    lock_timeout_ms: int = DEFAULT_EXECUTION_LOCK_TIMEOUT_MS,
    statement_timeout_ms: int = DEFAULT_BATCH_STATEMENT_TIMEOUT_MS,
) -> tuple[list[dict[str, Any]], list[str], dict[str, int]] | dict[str, Any]:
    """One batch in one transaction: what it deleted, or why the manifest stops."""
    try:
        with connection.transaction():
            # Contention fails the batch fast instead of queueing behind other writers.
            _apply_batch_timeouts(
                connection,
                lock_timeout_ms=lock_timeout_ms,
                statement_timeout_ms=statement_timeout_ms,
            )
            same, differ = _equal_plan(connection, batch)
            applied = _apply_batch(connection, same, deletion, timings) if same else {}
    except _TRANSIENT as error:
        # Contention or a timeout: the batch rolled back whole; the manifest stays
        # EXECUTING and the next cycle resumes after the batches already deleted.
        connection.rollback()
        return {"status": "INTERRUPTED", "manifest_sha256": manifest_sha256,
                "error": type(error).__name__}  # fmt: skip
    except psycopg.Error as error:
        connection.rollback()
        if error.sqlstate == "MFP03" and "not in force" in str(error):
            # Revoked: stays EXECUTING and resumes only under a new authorization.
            return {"status": "REVOKED", "manifest_sha256": manifest_sha256}
        return _fail(connection, manifest_sha256, f"{error.sqlstate}: {error}")
    except RuntimeError as error:
        connection.rollback()
        return _fail(connection, manifest_sha256, str(error))
    return same, differ, applied


def _fail(connection: Connection[Any], manifest_sha256: str, error: str) -> dict[str, Any]:
    """A failed check stops the manifest and is escalated: its batch rolled back, the
    batches before it stay deleted with their receipts, and the owner sees FAILED."""
    connection.execute(
        """UPDATE football.fixture_deletion_manifests
           SET status='FAILED',execution=jsonb_build_object('error',%s::text)
           WHERE manifest_sha256=%s""",
        (error[:2000], manifest_sha256),
    )
    connection.commit()
    return {"status": "FAILED", "manifest_sha256": manifest_sha256, "error": error}


def _consolidate_statistics(connection: Connection[Any]) -> dict[str, object]:
    from football.product.fixture_statistic_reconciliation import reconcile

    result = reconcile(connection, limit=STATISTICS_BATCH, copies_only=True)
    connection.commit()
    return {key: result[key] for key in ("fixtures_considered", "decisions_written")}


STATISTICS_BATCH = 20_000
CYCLE_LOCK = "SELECT pg_try_advisory_lock(hashtextextended('governed-fixture-deletion', 0))"
CYCLE_UNLOCK = "SELECT pg_advisory_unlock(hashtextextended('governed-fixture-deletion', 0))"


def run_cycle(
    connection: Connection[Any],
    root: Path,
    *,
    limit: int | None = None,
    rounds: int = 5,
    budget: timedelta | None = None,
) -> dict[str, Any]:
    """The automatic cycle under one session lock, so two runners never overlap."""
    locked = connection.execute(CYCLE_LOCK).fetchone()
    connection.commit()
    if not locked or not locked[0]:
        return {"status": "ALREADY_RUNNING", "deleted": 0}
    try:
        return _cycle(connection, root, limit, rounds, budget)
    finally:
        connection.rollback()
        connection.execute(CYCLE_UNLOCK)
        connection.commit()


def _cycle(
    connection: Connection[Any],
    root: Path,
    limit: int | None,
    rounds: int,
    budget: timedelta | None,
) -> dict[str, Any]:
    """One automatic cycle: resume an interrupted manifest, then prepare and execute
    fresh manifests until nothing more is eligible, nothing was deleted (no progress),
    a manifest FAILED, the authorization is not in force, or ``rounds`` is spent.

    Each round reassesses every retained copy, so a copy whose blocker cleared since
    the last round is deleted; the last assessment's retention reasons are reported.
    """
    report: dict[str, Any] = {"rounds": [], "deleted": 0}
    deadline = _deadline(budget)
    round_limit = (
        limit if limit is not None else (DEFAULT_CYCLE_LIMIT if budget is not None else None)
    )
    interrupted = connection.execute(
        """SELECT manifest_sha256 FROM football.fixture_deletion_manifests
           WHERE status='EXECUTING' ORDER BY prepared_at"""
    ).fetchall()
    connection.commit()
    for (sha,) in interrupted:
        if _budget_expired(deadline):
            report["status"] = "BUDGET_SPENT"
            return report
        result = execute(connection, sha, deadline=deadline)
        report["rounds"].append({"resumed": result})
        report["deleted"] += result.get("deleted", 0)
        if result["status"] != "EXECUTED":
            report["status"] = result["status"]
            return report
    for _ in range(rounds):
        if _budget_expired(deadline):
            report["status"] = "BUDGET_SPENT"
            return report
        # Complementary data first: the copies' statistics are decided on survivors
        # that are qualified history; the rest follow through the tombstones.
        report.setdefault("statistics", []).append(_consolidate_statistics(connection))
        if _budget_expired(deadline):
            report["status"] = "BUDGET_SPENT"
            return report
        prepared = prepare(connection, root, round_limit, deadline=deadline)
        connection.commit()
        entry: dict[str, Any] = {
            "prepared": {k: v for k, v in prepared.items() if k != "rehearsal"}
        }
        report["rounds"].append(entry)
        report["retained_reasons"] = prepared.get("retained_reasons", {})
        if prepared["status"] != "READY":
            report["status"] = prepared["status"]
            return report
        if _budget_expired(deadline):
            report["status"] = "BUDGET_SPENT"
            return report
        result = execute(connection, prepared["manifest_sha256"], deadline=deadline)
        entry["executed"] = result
        report["deleted"] += result.get("deleted", 0)
        if result["status"] != "EXECUTED" or not result.get("deleted"):
            report["status"] = result["status"] if result["status"] != "EXECUTED" else "NO_PROGRESS"
            return report
    report["status"] = "ROUNDS_SPENT"
    return report


def pending_manifests(connection: Connection[Any]) -> list[dict[str, Any]]:
    """Manifests for Admin: what the owner confirms (tables, rows, backup, rehearsal)."""
    keys = (
        "manifest_sha256",
        "status",
        "summary",
        "backup_id",
        "rehearsal",
        "prepared_at",
        "execution",
        "confirmed",
    )
    return [
        dict(zip(keys, (*row[:5], row[5].isoformat(), *row[6:]), strict=True))
        for row in connection.execute(
            """SELECT m.manifest_sha256,m.status,m.summary,m.backup_id,m.rehearsal,m.prepared_at,
                      m.execution,EXISTS (SELECT 1 FROM football.owner_confirmations c
                          WHERE c.subject_kind='DELETION_MANIFEST'
                            AND c.subject_sha256=m.manifest_sha256)
               FROM football.fixture_deletion_manifests m
               ORDER BY m.prepared_at DESC LIMIT 20"""
        )
    ]  # fmt: skip


def deleted_fixture(executor: Any, fixture_id: UUID) -> UUID | None:
    """The survivor a governed deletion moved this fixture's identity to, or None.

    Writers call it before inserting a fixture row: a deleted copy is never recreated
    (``matches_refuse_deleted_fixture`` refuses it as a backstop). ``executor`` is a
    connection or cursor. Before the tombstone table exists nothing has been deleted.
    """
    present = executor.execute("SELECT to_regclass('football.deleted_fixtures')").fetchone()
    if present is None or present[0] is None:
        return None
    row = executor.execute(
        "SELECT football.live_fixture_id(fixture_id) FROM football.deleted_fixtures "
        "WHERE fixture_id=%s",
        (fixture_id,),
    ).fetchone()
    return UUID(str(row[0])) if row else None


def live_fixture_id(connection: Connection[Any], fixture_id: UUID) -> UUID:
    """Where a fixture's identity lives: the survivor of a deleted copy, else itself."""
    row = connection.execute("SELECT football.live_fixture_id(%s)", (fixture_id,)).fetchone()
    return UUID(str(row[0])) if row and row[0] else fixture_id
