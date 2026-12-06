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
   commit-time checks and rolls back. The manifest waits for the owner.
3. The owner confirms ``manifest_sha256`` in Admin (``owner_confirmations``).
4. ``execute``: per batch, re-plans each fixture and deletes it only if its plan still
   equals the confirmed one; moves mappings and observations to the survivor, removes
   the rest, records ``CONSOLIDATED_DUPLICATE_V1`` (if missing) and
   ``PROVIDER_INTEGRITY_DELETION_V1`` with the receipt, and leaves a tombstone in
   ``football.deleted_fixtures`` that stops any writer recreating the fixture.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import time
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from psycopg import Connection, sql

from football.product.domain import sha256_json
from football.product.resolution_dispositions import fixture_reconstruction, record_disposition

POLICY = "PROVIDER_INTEGRITY_DELETION_V1"
CLEANUP_RULE = "CONSOLIDATED_DUPLICATE_V1"
STANDING_AUTHORIZATION = (
    "AUTHORIZE_COMPREHENSIVE_DATA_RECONCILIATION_AND_CLEANUP_V1 (master directive sections "
    "5 and 20.11); owner authorization of 2026-12-06 for governed duplicate deletion (#883)"
)
INCIDENT = "github:sir-radar/match-forge#883"
BATCH = 200
ACTOR = "system:governed-fixture-deletion"

# References moved to the survivor: the provider's match is the survivor's match.
REPOINT = (
    ("match_provider_mappings", "match_id"),
    ("product_provider_fixture_observations", "canonical_fixture_id"),
)
# Operational rows removed with the copy, in deletion order; each is kept in the receipt.
DELETE = (
    ("product_context_report_refresh_work", "fixture_id"),
    ("product_forecast_refresh_work", "fixture_id"),
    ("product_result_recovery_state", "fixture_id"),
    # Successor rows first: removing a resolution refreshes its member's lineage.
    ("product_fixture_successors", "member_fixture_id"),
    ("fixture_identity_resolutions", "member_fixture_id"),
    # After the resolutions, whose trigger takes the identity-admission lock first.
    ("product_team_match_history", "fixture_id"),
    ("product_fixtures", "fixture_id"),
    ("matches", "id"),
)
HANDLED = set(REPOINT) | set(DELETE)
FORECASTS = {"product_forecasts", "baseline_forecasts", "product_model_forecasts"}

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


def assess(
    connection: Connection[Any], fixture_ids: Sequence[UUID] | None = None
) -> dict[str, Any]:
    """Eligible copies with their survivors, and every retained copy with its reasons."""
    hidden = connection.execute(
        _HIDDEN, {"ids": list(fixture_ids) if fixture_ids is not None else None}
    ).fetchall()
    ids = _ids(hidden)
    reasons: dict[UUID, list[str]] = defaultdict(list)
    served = {
        row[0]
        for row in connection.execute(
            "SELECT fixture_id FROM football.product_serving_fixtures "
            "WHERE fixture_id=ANY(%s::uuid[])",
            ([row[1] for row in hidden if row[1] is not None],),
        )
    }
    for fixture, survivor, *_ in hidden:
        if survivor is None or survivor not in served:
            reasons[fixture].append("NO_SERVED_SURVIVOR")
    for table, column, append_only in _references(connection):
        if (table, column) in HANDLED:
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
    _case_and_result_reasons(connection, ids, reasons)
    eligible = [
        {"fixture_id": str(row[0]), "survivor_id": str(row[1]), "resolution_version": row[2],
         "resolution_evidence_sha256": row[3]}
        for row in hidden if row[0] not in reasons
    ]  # fmt: skip
    return {
        "hidden": len(hidden),
        "eligible": sorted(eligible, key=lambda entry: entry["fixture_id"]),
        "retained": {str(fixture): sorted(set(found)) for fixture, found in reasons.items()},
    }


def _case_and_result_reasons(
    connection: Connection[Any], ids: list[UUID], reasons: dict[UUID, list[str]]
) -> None:
    """History and finals the survivor lacks, and cases not closed as consolidated."""
    # A history row goes only when the survivor holds the same result.
    for (fixture,) in connection.execute(
        """SELECT h.fixture_id FROM football.product_team_match_history h
           LEFT JOIN football.product_fixture_successors s ON s.member_fixture_id=h.fixture_id
           LEFT JOIN football.product_team_match_history t ON t.fixture_id=s.successor_fixture_id
           WHERE h.fixture_id=ANY(%s::uuid[])
             AND (t.fixture_id IS NULL OR t.home_goals<>h.home_goals
                  OR t.away_goals<>h.away_goals)""",
        (ids,),
    ):
        reasons[fixture].append("HISTORY_NOT_ON_SURVIVOR")
    # A final the copy holds must already be the survivor's.
    for (fixture,) in connection.execute(
        """SELECT m.fixture_id FROM football.product_fixtures m
           JOIN football.product_fixture_successors s ON s.member_fixture_id=m.fixture_id
           JOIN football.product_fixtures t ON t.fixture_id=s.successor_fixture_id
           WHERE m.fixture_id=ANY(%s::uuid[]) AND m.status IN ('FINISHED','AWARDED')
             AND m.home_score IS NOT NULL
             AND (t.status NOT IN ('FINISHED','AWARDED')
                  OR t.home_score IS DISTINCT FROM m.home_score
                  OR t.away_score IS DISTINCT FROM m.away_score)""",
        (ids,),
    ):
        reasons[fixture].append("RESULT_NOT_ON_SURVIVOR")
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


def backup(connection: Connection[Any], manifest: dict[str, Any], root: Path) -> dict[str, Any]:
    """Every row the manifest touches, as JSON lines, with a verified read-back."""
    target = root / "backups" / "fixture-deletion" / f"{manifest['manifest_sha256']}.jsonl.gz"
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".partial")
    counts: Counter[str] = Counter()
    with gzip.open(partial, "wt", encoding="utf-8") as stream:
        for batch in _batches(manifest["fixtures"]):
            ids = [UUID(entry["fixture_id"]) for entry in batch]
            for table, column in (*REPOINT, *DELETE):
                for key, rows in _rows(connection, table, column, ids).items():
                    for row in rows:
                        stream.write(json.dumps({"table": table, "key": str(key), "row": row},
                                                sort_keys=True, default=str) + "\n")  # fmt: skip
                        counts[table] += 1
    partial.replace(target)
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
    connection: Connection[Any], batch: Sequence[dict[str, Any]], deletion: dict[str, Any] | None
) -> dict[str, int]:
    """Delete one batch; ``deletion`` carries the confirmed evidence, or None to rehearse."""
    ids = [UUID(entry["fixture_id"]) for entry in batch]
    survivors = [UUID(entry["survivor_id"]) for entry in batch]
    receipts = {
        table: _rows(connection, table, column, ids) for table, column in (*REPOINT, *DELETE)
    }
    reasons = _record_cases(connection, batch, receipts, deletion)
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
    for table, column in DELETE:
        if table == "product_team_match_history":
            connection.execute(_INELIGIBLE_HISTORY, (list(reasons), list(reasons.values())))
        result = connection.execute(
            sql.SQL("DELETE FROM {t} WHERE {c}=ANY(%s::uuid[])").format(
                t=sql.Identifier("football", table), c=sql.Identifier(column)
            ),
            (ids,),
        )
        counts[f"delete:{table}.{column}"] = result.rowcount
    # Fire the commit-time integrity checks now, inside this batch.
    connection.execute("SET CONSTRAINTS ALL IMMEDIATE")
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


def rehearse(connection: Connection[Any], manifest: dict[str, Any]) -> dict[str, Any]:
    """Execute every batch, verify it and roll it back; counts must equal the manifest."""
    started = time.monotonic()
    counts: Counter[str] = Counter()
    for batch in _batches(manifest["fixtures"]):
        # Each batch is its own top-level transaction, so its rollback also undoes
        # SET CONSTRAINTS and nothing of it can reach a commit.
        connection.rollback()
        try:
            with connection.transaction():
                counts.update(_apply_batch(connection, batch, None))
                raise _Rehearsed
        except _Rehearsed:
            pass
    matched = {name: counts.get(name, 0) for name in manifest["tables"]} == manifest["tables"]
    receipt = {
        "manifest_sha256": manifest["manifest_sha256"],
        "fixtures": len(manifest["fixtures"]),
        "counts": dict(sorted(counts.items())),
        "counts_match_manifest": matched,
        "rolled_back": True,
        "duration_ms": round((time.monotonic() - started) * 1000),
    }
    if not matched:
        raise RuntimeError(f"rehearsal counts differ from the manifest: {receipt['counts']}")
    return receipt


def prepare(connection: Connection[Any], root: Path, limit: int | None = None) -> dict[str, Any]:
    """Build, back up and rehearse a manifest, then store it for the owner's confirmation."""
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
    if existing:
        return {"status": existing[0], "manifest_sha256": manifest["manifest_sha256"], **summary}
    saved = backup(connection, manifest, root)
    connection.commit()
    rehearsal = rehearse(connection, manifest)
    rehearsal["backup_id"] = saved["backup_id"]
    with connection.transaction():
        connection.execute(
            """UPDATE football.fixture_deletion_manifests SET status='SUPERSEDED'
               WHERE status='AWAITING_OWNER'"""
        )
        connection.execute(
            """INSERT INTO football.fixture_deletion_manifests
                   (manifest_sha256,manifest,summary,backup_id,backup_sha256,rehearsal,
                    rehearsal_receipt_sha256,status)
               VALUES (%s,%s::jsonb,%s::jsonb,%s,%s,%s::jsonb,%s,'AWAITING_OWNER')""",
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
            ),
        )
    return {"status": "AWAITING_OWNER", "manifest_sha256": manifest["manifest_sha256"],
            "backup_id": saved["backup_id"], "rehearsal": rehearsal, **summary}  # fmt: skip


def execute(connection: Connection[Any], manifest_sha256: str) -> dict[str, Any]:
    """Run a confirmed manifest batch by batch; resumable, never beyond what was confirmed."""
    row = connection.execute(
        """SELECT manifest,backup_id,rehearsal_receipt_sha256,status
           FROM football.fixture_deletion_manifests WHERE manifest_sha256=%s""",
        (manifest_sha256,),
    ).fetchone()
    if row is None:
        raise ValueError(f"unknown deletion manifest {manifest_sha256}")
    manifest, backup_id, rehearsal_sha, status = row
    if status not in {"AWAITING_OWNER", "EXECUTING"}:
        raise ValueError(f"deletion manifest {manifest_sha256} is {status}")
    confirmation = connection.execute(
        """SELECT confirmation_id FROM football.owner_confirmations
           WHERE subject_kind='DELETION_MANIFEST' AND subject_sha256=%s
           ORDER BY confirmed_at DESC LIMIT 1""",
        (manifest_sha256,),
    ).fetchone()
    if confirmation is None:
        return {"status": "AWAITING_OWNER", "manifest_sha256": manifest_sha256}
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
        "standing_authorization": STANDING_AUTHORIZATION,
        "owner_manifest_confirmation": str(confirmation[0]),
    }
    started = time.monotonic()
    counts: Counter[str] = Counter()
    done = kept = 0
    changed: list[str] = []
    for batch in _batches(manifest["fixtures"]):
        pending = connection.execute(
            "SELECT fixture_id FROM football.deleted_fixtures WHERE fixture_id=ANY(%s::uuid[])",
            ([UUID(entry["fixture_id"]) for entry in batch],),
        ).fetchall()
        gone = {str(row[0]) for row in pending}
        batch = [entry for entry in batch if entry["fixture_id"] not in gone]
        done += len(gone)
        if not batch:
            continue
        with connection.transaction():
            same, differ = _equal_plan(connection, batch)
            changed += differ
            kept += len(differ)
            if same:
                counts.update(_apply_batch(connection, same, deletion))
                done += len(same)
        connection.commit()
    execution = {
        "deleted": done,
        "kept_changed_since_confirmation": kept,
        "changed": changed[:200],
        "counts": dict(sorted(counts.items())),
        "duration_ms": round((time.monotonic() - started) * 1000),
        "owner_manifest_confirmation": str(confirmation[0]),
    }
    connection.execute(
        """UPDATE football.fixture_deletion_manifests
           SET status='EXECUTED',execution=%s::jsonb,executed_at=clock_timestamp()
           WHERE manifest_sha256=%s""",
        (json.dumps(execution), manifest_sha256),
    )
    connection.commit()
    return {"status": "EXECUTED", "manifest_sha256": manifest_sha256, **execution}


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
    connection or cursor.
    """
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
