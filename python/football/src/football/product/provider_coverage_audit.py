"""Provider-independent coverage audit, gap classification, and recurring diagnostics."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from football.product.provider_admission import provider_permission

_SYNTHETIC_PROVIDER_PATTERN = "^provider_(sprint2_)?[0-9a-f]{32}$"
_RECURRING_DIAGNOSTIC_THRESHOLD = 3


@dataclass(frozen=True)
class CoverageAuditScope:
    """Common audit scope shared across all providers and UI/CLI callers."""

    provider: str = "all"
    from_date: date | None = None
    to_date: date | None = None
    timezone: str = "UTC"
    country: str | None = None
    competition: str | None = None
    season: str | None = None
    stage: str | None = None
    status: str | None = None

    def normalized_dates(self) -> tuple[date, date]:
        today = datetime.now(UTC).date()
        start = self.from_date or (today - timedelta(days=7))
        end = self.to_date or today
        if end < start:
            start, end = end, start
        return start, end

    def filters_dict(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in {
                "country": self.country,
                "competition": self.competition,
                "season": self.season,
                "stage": self.stage,
                "status": self.status,
            }.items()
            if value
        }


def _registered_providers(connection: Connection[Any], provider: str) -> list[dict[str, str]]:
    if provider != "all":
        rows = connection.execute(
            "SELECT code, name, source_type FROM football.providers WHERE code = %s",
            (provider,),
        ).fetchall()
    else:
        rows = connection.execute(
            """SELECT code, name, source_type
               FROM football.providers
               WHERE code !~ %s
               ORDER BY (code = 'soccerway') DESC, code""",
            (_SYNTHETIC_PROVIDER_PATTERN,),
        ).fetchall()
    return [{"code": str(r[0]), "name": str(r[1]), "source_type": str(r[2])} for r in rows]


def _status_sql_filter(status: str | None) -> str:
    if status == "live":
        return "AND f.status IN ('LIVE', 'HALF_TIME', 'INTERRUPTED')"
    if status == "today":
        return "AND (f.kickoff_at AT TIME ZONE %(tz)s)::date = (now() AT TIME ZONE %(tz)s)::date"
    if status == "upcoming":
        return "AND f.kickoff_at > now() AND f.status IN ('SCHEDULED', 'POSTPONED')"
    if status == "finished":
        return "AND f.status = 'FINISHED'"
    if status == "historical":
        return "AND f.kickoff_at < now() - interval '7 days'"
    return ""


def _source_count_for_provider(
    connection: Connection[Any], provider_code: str, start: date, end: date
) -> tuple[int | None, int]:
    sync_type_map = {
        "soccerway": "SOCCERWAY_FIXTURES",
        "fotmob": "FOTMOB_SYNC",
        "pitchapi": "PITCHAPI_SYNC",
        "btfscores": "BTFSCORES_SYNC",
    }
    sync_type = sync_type_map.get(provider_code)
    if sync_type is None:
        return None, 0
    row = connection.execute(
        """SELECT COALESCE(summary->'fixture_acquisition'->'days', summary->'days'),
                  COALESCE(
                      (summary->'fixture_acquisition'->'summary'->>'failed')::integer,
                      (summary->>'failed')::integer,
                      0
                  )
           FROM football.product_sync_runs
           WHERE sync_type = %s AND status = 'SUCCEEDED'
           ORDER BY finished_at DESC
           LIMIT 1""",
        (sync_type,),
    ).fetchone()
    if row is None or not isinstance(row[0], dict):
        return None, 0
    days_map: dict[str, Any] = row[0]
    run_failures = int(row[1] or 0)
    total = 0
    day = start
    while day <= end:
        info = days_map.get(day.isoformat())
        if not isinstance(info, dict):
            return None, run_failures
        if not info.get("enumeration_complete") or int(info.get("failed") or 0) > 0:
            return None, int(info.get("failed") or run_failures)
        fetched = info.get("fetched")
        if not isinstance(fetched, int):
            return None, run_failures
        total += fetched
        day += timedelta(days=1)
    return total, run_failures


def _provider_metrics(
    connection: Connection[Any],
    provider_info: dict[str, str],
    scope: CoverageAuditScope,
    start: date,
    end: date,
) -> dict[str, Any]:
    code = provider_info["code"]
    fetch_perm = provider_permission(connection, code, "FETCH")
    canon_perm = provider_permission(connection, code, "CANONICAL")
    country_filter = (
        "AND (%(country)s::text IS NULL"
        " OR COALESCE(c.country, c.geographic_scope, '') ILIKE %(country)s)"
    )
    comp_filter = (
        "AND (%(competition)s::text IS NULL OR c.name ILIKE '%%' || %(competition)s || '%%')"
    )
    params: dict[str, Any] = {
        "provider": code,
        "start": start,
        "end": end,
        "tz": scope.timezone,
        "country": scope.country,
        "competition": scope.competition,
        "season": scope.season,
    }
    status_clause = _status_sql_filter(scope.status)
    ref_row = connection.execute(
        f"""SELECT count(DISTINCT f.fixture_id),
                   count(DISTINCT f.fixture_id) FILTER (WHERE m.match_id IS NOT NULL),
                   count(DISTINCT f.competition_id),
                   count(DISTINCT f.competition_id) FILTER (WHERE cm.competition_id IS NOT NULL)
            FROM football.product_effective_fixtures f
            JOIN football.product_competitions c ON c.competition_id = f.competition_id
            LEFT JOIN football.providers p ON p.code = %(provider)s
            LEFT JOIN football.match_provider_mappings m
              ON m.match_id = f.fixture_id AND m.provider_id = p.id AND m.valid_to IS NULL
            LEFT JOIN football.competition_provider_mappings cm
              ON cm.competition_id = f.competition_id
             AND cm.provider_id = p.id
             AND cm.valid_to IS NULL
            WHERE (f.kickoff_at AT TIME ZONE %(tz)s)::date BETWEEN %(start)s AND %(end)s
              {country_filter}
              {comp_filter}
              {status_clause}""",
        params,
    ).fetchone()
    ref_total = int(ref_row[0] or 0) if ref_row else 0
    canon_mapped = int(ref_row[1] or 0) if ref_row else 0
    comp_total = int(ref_row[2] or 0) if ref_row else 0
    comp_mapped = int(ref_row[3] or 0) if ref_row else 0

    obs_row = connection.execute(
        """SELECT count(DISTINCT o.provider_match_id),
                  count(DISTINCT o.provider_match_id) FILTER (
                      WHERE d.disposition IN ('AUTO_ACCEPTED', 'MANUAL_ACCEPTED')
                  ),
                  count(DISTINCT o.provider_match_id) FILTER (
                      WHERE d.disposition = 'REVIEW_REQUIRED'
                  ),
                  count(DISTINCT o.provider_match_id) FILTER (
                      WHERE d.disposition = 'CONTRADICTORY'
                  )
           FROM football.product_provider_fixture_observations o
           LEFT JOIN football.native_latest_mapping_decisions d
             ON d.provider_code = o.provider_code AND d.provider_match_id = o.provider_match_id
           WHERE o.provider_code = %(provider)s
             AND (o.kickoff_at AT TIME ZONE %(tz)s)::date BETWEEN %(start)s AND %(end)s
             AND (%(competition)s::text IS NULL
                  OR COALESCE(o.provider_competition_name, '')
                     ILIKE '%%' || %(competition)s || '%%')""",
        params,
    ).fetchone()
    acquired = int(obs_row[0] or 0) if obs_row else 0
    mapped = int(obs_row[1] or 0) if obs_row else 0
    held = int(obs_row[2] or 0) if obs_row else 0
    incorrect = int(obs_row[3] or 0) if obs_row else 0

    source_count, request_failures = _source_count_for_provider(connection, code, start, end)
    canonical_missing = max(0, ref_total - canon_mapped)
    acquisition_pct = (
        round(acquired * 100.0 / source_count, 2)
        if source_count is not None and source_count > 0
        else None
    )
    mapping_pct = round(mapped * 100.0 / acquired, 2) if acquired > 0 else None
    reference_coverage_pct = round(canon_mapped * 100.0 / ref_total, 2) if ref_total > 0 else None

    is_permitted = fetch_perm.allows("STAGING_ONLY") and canon_perm.allows("FULL")
    blocked_count = (held + canonical_missing) if not is_permitted else 0
    recoverable_gaps = (held + incorrect + canonical_missing) if is_permitted else 0

    return {
        "provider": code,
        "name": provider_info["name"],
        "source_type": provider_info["source_type"],
        "fetch_permission": fetch_perm.level,
        "canonical_permission": canon_perm.level,
        "permitted": is_permitted,
        "source_count": source_count,
        "acquired_count": acquired,
        "mapped_count": mapped,
        "held_count": held,
        "incorrect_mapping_count": incorrect,
        "reference_canonical_count": ref_total,
        "canonical_mapped_count": canon_mapped,
        "canonical_missing_count": canonical_missing,
        "competition_total": comp_total,
        "competition_mapped": comp_mapped,
        "recoverable_gaps": recoverable_gaps,
        "blocked_count": blocked_count,
        "request_failures": request_failures,
        "acquisition_pct": acquisition_pct,
        "mapping_pct": mapping_pct,
        "mapping_denominator": "acquired_count" if acquired > 0 else None,
        "reference_coverage_pct": reference_coverage_pct,
        "reference_denominator": "reference_canonical_count" if ref_total > 0 else None,
    }


def _collect_provider_gaps(
    connection: Connection[Any],
    provider_code: str,
    permitted: bool,
    scope: CoverageAuditScope,
    start: date,
    end: date,
) -> list[dict[str, Any]]:
    gaps: list[dict[str, Any]] = []
    params: dict[str, Any] = {
        "provider": provider_code,
        "start": start,
        "end": end,
        "tz": scope.timezone,
        "country": scope.country,
        "competition": scope.competition,
    }

    # 1. Acquired observations that are unmapped / held / contradictory
    obs_rows = connection.execute(
        """SELECT DISTINCT ON (o.provider_match_id)
                  o.provider_match_id,
                  (o.kickoff_at AT TIME ZONE %(tz)s)::date AS matchday,
                  o.provider_competition_id,
                  o.provider_competition_name,
                  o.canonical_status,
                  d.disposition,
                  d.reason,
                  o.provider_home_team_name,
                  o.provider_away_team_name
           FROM football.product_provider_fixture_observations o
           LEFT JOIN football.native_latest_mapping_decisions d
             ON d.provider_code = o.provider_code AND d.provider_match_id = o.provider_match_id
           WHERE o.provider_code = %(provider)s
             AND o.canonical_fixture_id IS NULL
             AND (o.kickoff_at AT TIME ZONE %(tz)s)::date BETWEEN %(start)s AND %(end)s
             AND (%(competition)s::text IS NULL
                  OR COALESCE(o.provider_competition_name, '')
                     ILIKE '%%' || %(competition)s || '%%')
           ORDER BY o.provider_match_id, o.observed_at DESC, o.observation_id DESC""",
        params,
    ).fetchall()
    for row in obs_rows:
        native_id, matchday, comp_id, comp_name, f_status, disp, reason, home_name, away_name = row
        is_conflict = disp == "CONTRADICTORY"
        gap_type = "INCORRECT_MAPPING" if is_conflict else "HELD_RECONCILIATION"
        status = (
            "BLOCKED"
            if not permitted
            else ("AWAITING_EVIDENCE" if disp == "REVIEW_REQUIRED" else "QUEUED")
        )
        gaps.append(
            {
                "gap_key": f"{provider_code}:FIXTURE:{gap_type}:{native_id}",
                "entity_kind": "FIXTURE",
                "gap_type": gap_type,
                "matchday": matchday,
                "country": None,
                "competition_name": comp_name,
                "fixture_status": f_status,
                "canonical_fixture_id": None,
                "canonical_competition_id": None,
                "provider_match_id": str(native_id),
                "provider_competition_id": str(comp_id) if comp_id else None,
                "status": status,
                "failure_reason": str(reason or "acquired observation unmapped"),
                "next_action": (
                    "PROVIDER_PERMISSION_RESTRICTED"
                    if not permitted
                    else ("REVIEW_CONFLICT" if is_conflict else "REPLAY_WITH_NEW_EVIDENCE")
                ),
                "evidence": {
                    "disposition": disp,
                    "home_team": home_name,
                    "away_team": away_name,
                },
                "retry_eligible": permitted and not is_conflict,
            }
        )

    # 2. Canonical fixtures missing mapping to this provider
    status_clause = _status_sql_filter(scope.status)
    sw_join = (
        "LEFT JOIN football.product_soccerway_fixture_discovery sw ON sw.fixture_id = f.fixture_id"
        if provider_code == "soccerway"
        else ""
    )
    sw_select = (
        ", sw.reason AS sw_reason, sw.next_attempt_at AS sw_next"
        if provider_code == "soccerway"
        else ", NULL::text AS sw_reason, NULL::timestamptz AS sw_next"
    )
    missing_rows = connection.execute(
        f"""SELECT f.fixture_id,
                   (f.kickoff_at AT TIME ZONE %(tz)s)::date AS matchday,
                   COALESCE(c.country, c.geographic_scope),
                   c.name,
                   f.competition_id,
                   f.status
                   {sw_select}
            FROM football.product_effective_fixtures f
            JOIN football.product_competitions c ON c.competition_id = f.competition_id
            LEFT JOIN football.providers p ON p.code = %(provider)s
            LEFT JOIN football.match_provider_mappings m
              ON m.match_id = f.fixture_id AND m.provider_id = p.id AND m.valid_to IS NULL
            {sw_join}
            WHERE m.match_id IS NULL
              AND (f.kickoff_at AT TIME ZONE %(tz)s)::date BETWEEN %(start)s AND %(end)s
              AND (%(country)s::text IS NULL
                   OR COALESCE(c.country, c.geographic_scope, '') ILIKE %(country)s)
              AND (%(competition)s::text IS NULL
                   OR c.name ILIKE '%%' || %(competition)s || '%%')
              {status_clause}""",
        params,
    ).fetchall()
    for row in missing_rows:
        fid, matchday, country, comp_name, cid, f_status, sw_reason, sw_next = row
        reason_text = str(sw_reason or "NO_PROVIDER_MAPPING")
        if not permitted:
            g_status = "BLOCKED"
        elif sw_reason == "NO_VERIFIED_CANDIDATE":
            g_status = "AWAITING_EVIDENCE"
        elif sw_reason == "LISTING_UNAVAILABLE":
            g_status = "COVERAGE_UNKNOWN"
        else:
            g_status = "QUEUED"
        gaps.append(
            {
                "gap_key": f"{provider_code}:FIXTURE:CANONICAL_MISSING_PROVIDER:{fid}",
                "entity_kind": "FIXTURE",
                "gap_type": "CANONICAL_MISSING_PROVIDER",
                "matchday": matchday,
                "country": country,
                "competition_name": comp_name,
                "fixture_status": f_status,
                "canonical_fixture_id": fid,
                "canonical_competition_id": cid,
                "provider_match_id": None,
                "provider_competition_id": None,
                "status": g_status,
                "failure_reason": reason_text,
                "next_action": (
                    "PROVIDER_PERMISSION_RESTRICTED"
                    if not permitted
                    else (
                        "ALTERNATE_ROUTE_DISCOVERY"
                        if provider_code == "soccerway"
                        else "BACKFILL_OR_RECONCILE"
                    )
                ),
                "evidence": {"discovery_reason": sw_reason} if sw_reason else {},
                "retry_eligible": permitted,
                "next_attempt_at": sw_next,
            }
        )

    # 3. Competition alignment gaps
    comp_rows = connection.execute(
        """SELECT provider_competition_id, provider_competition_name,
                  candidate_competition_id, status, reason, evidence
           FROM football.product_provider_competition_alignments
           WHERE provider_code = %(provider)s
             AND status IN ('UNRESOLVED', 'CONFLICTING')
             AND (%(competition)s::text IS NULL
                  OR COALESCE(provider_competition_name, '')
                     ILIKE '%%' || %(competition)s || '%%')""",
        params,
    ).fetchall()
    for row in comp_rows:
        p_comp_id, p_comp_name, cand_cid, align_status, align_reason, align_ev = row
        gap_type = "INCORRECT_MAPPING" if align_status == "CONFLICTING" else "MISSING_COMPETITION"
        gaps.append(
            {
                "gap_key": f"{provider_code}:COMPETITION:{gap_type}:{p_comp_id}",
                "entity_kind": "COMPETITION",
                "gap_type": gap_type,
                "matchday": None,
                "country": None,
                "competition_name": p_comp_name,
                "fixture_status": None,
                "canonical_fixture_id": None,
                "canonical_competition_id": cand_cid,
                "provider_match_id": None,
                "provider_competition_id": str(p_comp_id),
                "status": "BLOCKED" if not permitted else "AWAITING_EVIDENCE",
                "failure_reason": str(align_reason),
                "next_action": "CORROBORATE_COMPETITION_IDENTITY",
                "evidence": align_ev if isinstance(align_ev, dict) else {},
                "retry_eligible": permitted,
            }
        )
    return gaps


def _persist_gaps_and_diagnostics(
    connection: Connection[Any],
    audit_id: UUID,
    provider_code: str,
    start: date,
    end: date,
    gaps: list[dict[str, Any]],
) -> dict[str, int]:
    seen_keys = [g["gap_key"] for g in gaps]
    for gap in gaps:
        connection.execute(
            """INSERT INTO football.product_provider_coverage_gaps (
                   provider_code, gap_key, entity_kind, gap_type, matchday, country,
                   competition_name, fixture_status, canonical_fixture_id,
                   canonical_competition_id, provider_match_id, provider_competition_id,
                   status, failure_reason, next_action, evidence, retry_eligible,
                   next_attempt_at, last_audit_id
               ) VALUES (
                   %(provider)s, %(gap_key)s, %(entity_kind)s, %(gap_type)s, %(matchday)s,
                   %(country)s, %(competition_name)s, %(fixture_status)s,
                   %(canonical_fixture_id)s, %(canonical_competition_id)s,
                   %(provider_match_id)s, %(provider_competition_id)s,
                   %(status)s, %(failure_reason)s, %(next_action)s, %(evidence)s,
                   %(retry_eligible)s, %(next_attempt_at)s, %(audit_id)s
               )
               ON CONFLICT (gap_key) DO UPDATE SET
                   matchday = COALESCE(
                       EXCLUDED.matchday, football.product_provider_coverage_gaps.matchday
                   ),
                   country = COALESCE(
                       EXCLUDED.country, football.product_provider_coverage_gaps.country
                   ),
                   competition_name = COALESCE(
                       EXCLUDED.competition_name,
                       football.product_provider_coverage_gaps.competition_name
                   ),
                   fixture_status = COALESCE(
                       EXCLUDED.fixture_status,
                       football.product_provider_coverage_gaps.fixture_status
                   ),
                   canonical_fixture_id = COALESCE(
                       EXCLUDED.canonical_fixture_id,
                       football.product_provider_coverage_gaps.canonical_fixture_id
                   ),
                   canonical_competition_id = COALESCE(
                       EXCLUDED.canonical_competition_id,
                       football.product_provider_coverage_gaps.canonical_competition_id
                   ),
                   status = EXCLUDED.status,
                   failure_reason = EXCLUDED.failure_reason,
                   next_action = EXCLUDED.next_action,
                   evidence = football.product_provider_coverage_gaps.evidence || EXCLUDED.evidence,
                   retry_eligible = EXCLUDED.retry_eligible,
                   next_attempt_at = COALESCE(
                       EXCLUDED.next_attempt_at,
                       football.product_provider_coverage_gaps.next_attempt_at
                   ),
                   last_seen_at = clock_timestamp(),
                   resolved_at = NULL,
                   last_audit_id = EXCLUDED.last_audit_id""",
            {
                "provider": provider_code,
                "gap_key": gap["gap_key"],
                "entity_kind": gap["entity_kind"],
                "gap_type": gap["gap_type"],
                "matchday": gap.get("matchday"),
                "country": gap.get("country"),
                "competition_name": gap.get("competition_name"),
                "fixture_status": gap.get("fixture_status"),
                "canonical_fixture_id": gap.get("canonical_fixture_id"),
                "canonical_competition_id": gap.get("canonical_competition_id"),
                "provider_match_id": gap.get("provider_match_id"),
                "provider_competition_id": gap.get("provider_competition_id"),
                "status": gap["status"],
                "failure_reason": gap["failure_reason"],
                "next_action": gap["next_action"],
                "evidence": Jsonb(gap.get("evidence") or {}),
                "retry_eligible": bool(gap.get("retry_eligible", True)),
                "next_attempt_at": gap.get("next_attempt_at"),
                "audit_id": audit_id,
            },
        )

    # Mark previously open in-scope fixture gaps whose gap_key is now absent as RECOVERED.
    recovered_row = connection.execute(
        """WITH updated AS (
               UPDATE football.product_provider_coverage_gaps
               SET status = 'RECOVERED',
                   resolved_at = clock_timestamp(),
                   last_seen_at = clock_timestamp(),
                   last_audit_id = %s
               WHERE provider_code = %s
                 AND entity_kind = 'FIXTURE'
                 AND matchday BETWEEN %s AND %s
                 AND resolved_at IS NULL
                 AND NOT (gap_key = ANY(%s))
               RETURNING 1
           )
           SELECT count(*) FROM updated""",
        (audit_id, provider_code, start, end, seen_keys),
    ).fetchone()
    recovered_count = int(recovered_row[0] or 0) if recovered_row else 0

    # Group recurring failure patterns into ENGINEERING_DIAGNOSTIC knowledge entries.
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for gap in gaps:
        key = (gap["gap_type"], gap["failure_reason"])
        grouped.setdefault(key, []).append(gap)
    diagnostics_created = 0
    for (gap_type, failure_reason), items in grouped.items():
        if len(items) < _RECURRING_DIAGNOSTIC_THRESHOLD:
            continue
        scope_key = f"diag:{gap_type}:{failure_reason[:120]}"
        sample_keys = [item["gap_key"] for item in items[:5]]
        connection.execute(
            """INSERT INTO football.product_provider_discovery_knowledge (
                   provider_code, kind, scope_key, scope_kind, payload, evidence, status
               ) VALUES (%s, 'ENGINEERING_DIAGNOSTIC', %s, 'PROVIDER', %s, %s, 'ACTIVE')
               ON CONFLICT (provider_code, kind, scope_key) DO UPDATE SET
                   payload = EXCLUDED.payload,
                   evidence = EXCLUDED.evidence,
                   status = 'ACTIVE',
                   updated_at = clock_timestamp()""",
            (
                provider_code,
                scope_key,
                Jsonb(
                    {
                        "gap_type": gap_type,
                        "failure_reason": failure_reason,
                        "affected_count": len(items),
                        "suggested_next_action": items[0]["next_action"],
                    }
                ),
                Jsonb({"sample_gap_keys": sample_keys, "audit_id": str(audit_id)}),
            ),
        )
        diagnostics_created += 1
    return {"recovered": recovered_count, "diagnostics": diagnostics_created}


def run_coverage_audit(
    connection: Connection[Any],
    scope: CoverageAuditScope,
    *,
    persist: bool = True,
    sync_run_id: UUID | None = None,
) -> dict[str, Any]:
    """Run a provider-independent coverage audit over the requested scope."""
    started = time.monotonic()
    start, end = scope.normalized_dates()
    providers = _registered_providers(connection, scope.provider)
    if scope.provider != "all" and not providers:
        raise ValueError(f"unknown provider: {scope.provider}")

    audit_id: UUID | None = None
    if persist:
        row = connection.execute(
            """INSERT INTO football.product_provider_coverage_audits (
                   provider_code, scope_from, scope_to, timezone, filters, status, sync_run_id
               ) VALUES (%s, %s, %s, %s, %s, 'RUNNING', %s)
               RETURNING audit_id""",
            (
                scope.provider,
                start,
                end,
                scope.timezone,
                Jsonb(scope.filters_dict()),
                sync_run_id,
            ),
        ).fetchone()
        audit_id = row[0] if row else None
        connection.commit()

    provider_summaries: list[dict[str, Any]] = []
    total_recovered = 0
    total_diagnostics = 0
    total_gaps = 0

    for p_info in providers:
        metrics = _provider_metrics(connection, p_info, scope, start, end)
        gaps = _collect_provider_gaps(
            connection, p_info["code"], bool(metrics["permitted"]), scope, start, end
        )
        total_gaps += len(gaps)
        if persist and audit_id is not None:
            res = _persist_gaps_and_diagnostics(
                connection, audit_id, p_info["code"], start, end, gaps
            )
            metrics["recovered_count"] = res["recovered"]
            metrics["diagnostics_count"] = res["diagnostics"]
            total_recovered += res["recovered"]
            total_diagnostics += res["diagnostics"]
        else:
            metrics["recovered_count"] = 0
            metrics["diagnostics_count"] = 0
        provider_summaries.append(metrics)

    # Deduplicated All-Providers canonical summary (never sums provider fixture counts).
    all_ref_row = connection.execute(
        f"""SELECT count(DISTINCT f.fixture_id),
                   count(DISTINCT f.fixture_id) FILTER (WHERE EXISTS (
                       SELECT 1 FROM football.match_provider_mappings m
                       WHERE m.match_id = f.fixture_id AND m.valid_to IS NULL
                   ))
            FROM football.product_effective_fixtures f
            JOIN football.product_competitions c ON c.competition_id = f.competition_id
            WHERE (f.kickoff_at AT TIME ZONE %(tz)s)::date BETWEEN %(start)s AND %(end)s
              AND (%(country)s::text IS NULL
                   OR COALESCE(c.country, c.geographic_scope, '') ILIKE %(country)s)
              AND (%(competition)s::text IS NULL
                   OR c.name ILIKE '%%' || %(competition)s || '%%')
              {_status_sql_filter(scope.status)}""",
        {
            "start": start,
            "end": end,
            "tz": scope.timezone,
            "country": scope.country,
            "competition": scope.competition,
        },
    ).fetchone()
    all_ref = int(all_ref_row[0] or 0) if all_ref_row else 0
    all_mapped = int(all_ref_row[1] or 0) if all_ref_row else 0

    duration = round(time.monotonic() - started, 3)
    result = {
        "audit_id": str(audit_id) if audit_id else None,
        "provider": scope.provider,
        "scope_from": start.isoformat(),
        "scope_to": end.isoformat(),
        "timezone": scope.timezone,
        "filters": scope.filters_dict(),
        "duration_seconds": duration,
        "all_providers": {
            "reference_canonical_count": all_ref,
            "any_provider_mapped_count": all_mapped,
            "unmapped_canonical_count": max(0, all_ref - all_mapped),
            "reference_coverage_pct": (
                round(all_mapped * 100.0 / all_ref, 2) if all_ref > 0 else None
            ),
            "providers_audited": len(provider_summaries),
            "total_gaps_detected": total_gaps,
            "total_recovered": total_recovered,
            "total_diagnostics": total_diagnostics,
        },
        "providers": provider_summaries,
    }
    if persist and audit_id is not None:
        connection.execute(
            """UPDATE football.product_provider_coverage_audits
               SET status = 'SUCCEEDED',
                   metrics = %s,
                   finished_at = clock_timestamp(),
                   duration_seconds = %s
               WHERE audit_id = %s""",
            (Jsonb(result["all_providers"]), duration, audit_id),
        )
        connection.commit()
    else:
        connection.commit()
    return result
