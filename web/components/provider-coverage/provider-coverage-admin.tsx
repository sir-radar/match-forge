"use client";

import Link from "next/link";
import type { ProviderCoverageResponse, ProviderMatchdayCoverage, SoccerwayIntegritySummary, SyncRunHistory, SyncRunsResponse } from "@/lib/contracts";
import { useSyncAdminState } from "@/hooks/use-sync-admin";
import { LiveUpdateStatus } from "@/components/live-update-status";
import { ProviderCoverageCenter, type ProviderCoverageTabId } from "@/components/provider-coverage/provider-coverage-center";
import { SyncAuditLog } from "@/components/sync-audit-log";
import { countLabel, COVERAGE_HISTORY_TYPES, formatTime, PROVIDER_LABELS, runLabel, STATUS_LABELS } from "@/lib/sync-labels";

type Props = {
  initialDate: string;
  initialData: ProviderCoverageResponse;
  initialStatus?: SyncRunsResponse;
  initialHistory?: SyncRunHistory;
  initialTab?: ProviderCoverageTabId;
};

const COVERAGE_TYPE_SET = new Set<string>(COVERAGE_HISTORY_TYPES);

export function ProviderCoverageAdmin({ initialDate, initialData, initialStatus, initialHistory, initialTab }: Props) {
  const sync = useSyncAdminState(initialDate, initialStatus, true);
  const activeCoverageRuns = sync.active.filter((run) => COVERAGE_TYPE_SET.has(run.sync_type));
  const revision = sync.runs.length + sync.active.length;

  return (
    <div className="page sync-admin">
      <header className="page-heading">
        <div>
          <h1>Provider Coverage &amp; Integrity</h1>
          <p>
            Cross-provider coverage audits, gap reconciliation, matchday coverage and acquisition integrity diagnostics.
            Real-time fetch monitoring stays on <Link className="underline" href="/admin/live-sync">Live Sync</Link>; manual case review lives in{" "}
            <Link className="underline" href="/admin/resolution">Resolution Center</Link>.
          </p>
          <LiveUpdateStatus available={Boolean(initialData.checkpoint)} onRefresh={() => { void sync.reload(); }} />
        </div>
      </header>

      {activeCoverageRuns.length > 0 && (
        <section className="sync-status" role="status" aria-live="polite">
          <strong>Active operations</strong>
          {activeCoverageRuns.map((run) => (
            <span key={run.run_id}>{STATUS_LABELS[run.status]} · {runLabel(run)}</span>
          ))}
        </section>
      )}

      <ProviderCoverageCenter initialDate={initialDate} initialData={initialData} initialTab={initialTab} />
      <ProviderMatchdayCoveragePanel rows={sync.coverage?.provider_matchdays} />
      <SoccerwayIntegrityPanel integrity={sync.coverage?.soccerway_integrity} />
      <SyncAuditLog
        title="Coverage & integrity operations"
        initial={initialHistory}
        defaults={{ type: COVERAGE_HISTORY_TYPES.join(",") }}
        typeOptions={COVERAGE_HISTORY_TYPES}
        revision={revision}
        onRetry={async (run) => { await sync.retry(run); }}
        retryBlocked={(run) => sync.loading || sync.retryBlocked(run)}
      />
    </div>
  );
}

function ProviderMatchdayCoveragePanel({ rows }: { rows?: ProviderMatchdayCoverage[] }) {
  if (!rows || rows.length === 0) return null;
  return (
    <section className="coverage-panel" aria-labelledby="provider-matchday-coverage">
      <header><h2 id="provider-matchday-coverage">Provider matchday coverage</h2></header>
      <div className="overflow-x-auto px-3 pb-3">
        <table className="w-full text-left text-xs">
          <thead>
            <tr className="border-b">
              <th className="py-1.5 pr-3">Matchday</th>
              <th className="py-1.5 pr-3">Provider</th>
              <th className="py-1.5 pr-3">Source total</th>
              <th className="py-1.5 pr-3">Acquired</th>
              <th className="py-1.5 pr-3">Mapped</th>
              <th className="py-1.5 pr-3">Enriched</th>
              <th className="py-1.5 pr-3">Canonical missing</th>
              <th className="py-1.5 pr-3">Recoverable gaps</th>
              <th className="py-1.5 pr-3">Blockers</th>
              <th className="py-1.5 pr-3">Status</th>
              <th className="py-1.5">Last success</th>
            </tr>
          </thead>
          <tbody>
            {rows.slice(0, 24).map((row) => (
              <tr key={`${row.matchday}-${row.provider}`} className="border-b last:border-b-0">
                <td className="py-1.5 pr-3 font-mono">{row.matchday}</td>
                <td className="py-1.5 pr-3">{PROVIDER_LABELS[row.provider] ?? row.provider}</td>
                <td className="py-1.5 pr-3">{row.source_count === null ? "Unknown" : countLabel(row.source_count)}</td>
                <td className="py-1.5 pr-3">{countLabel(row.acquired_count)}{row.acquisition_pct !== null ? ` (${row.acquisition_pct.toFixed(0)}%)` : ""}</td>
                <td className="py-1.5 pr-3">{countLabel(row.mapped_count)}{row.mapping_pct !== null ? ` (${row.mapping_pct.toFixed(0)}%)` : ""}</td>
                <td className="py-1.5 pr-3">{countLabel(row.enriched_count ?? 0)}{row.stats_coverage_pct != null ? ` (${row.stats_coverage_pct.toFixed(0)}%)` : ""}{(row.coach_observations ?? 0) > 0 ? ` · ${countLabel(row.coach_observations ?? 0)} coaches` : ""}</td>
                <td className="py-1.5 pr-3">{countLabel(row.canonical_missing_count)}</td>
                <td className="py-1.5 pr-3">{countLabel(row.recoverable_gaps)}</td>
                <td className="py-1.5 pr-3">{row.admission_blockers.length > 0 ? row.admission_blockers.join(", ") : "None"}</td>
                <td className="py-1.5 pr-3">{row.enumeration_status} · {row.recovery_progress}</td>
                <td className="py-1.5">{formatTime(row.last_successful_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function SoccerwayIntegrityPanel({ integrity }: { integrity?: SoccerwayIntegritySummary }) {
  if (!integrity) return null;
  const holds = Object.entries(integrity.active_holds_by_reason).sort((a, b) => b[1] - a[1]);
  const discovery = Object.entries(integrity.discovery_by_reason).sort((a, b) => b[1] - a[1]);
  const enrichment = Object.entries(integrity.enrichment_by_category ?? {}).sort((a, b) => b[1] - a[1]);
  const timings = Object.entries(integrity.latest_timing_seconds ?? {});
  return (
    <section className="coverage-panel" aria-labelledby="soccerway-integrity-summary">
      <header><h2 id="soccerway-integrity-summary">Soccerway integrity</h2></header>
      <div className="grid gap-3 px-3 pb-3 text-xs md:grid-cols-4">
        <div>
          <h3 className="mb-1 font-medium">Active holds</h3>
          {holds.length === 0 ? <p>None</p> : (
            <ul className="space-y-0.5">
              {holds.slice(0, 8).map(([reason, count]) => <li key={reason}>{reason}: {countLabel(count)}</li>)}
            </ul>
          )}
        </div>
        <div>
          <h3 className="mb-1 font-medium">Discovery status</h3>
          {discovery.length === 0 ? <p>None</p> : (
            <ul className="space-y-0.5">
              {discovery.slice(0, 8).map(([reason, count]) => <li key={reason}>{reason}: {countLabel(count)}</li>)}
            </ul>
          )}
        </div>
        <div>
          <h3 className="mb-1 font-medium">Match enrichment</h3>
          {enrichment.length === 0 ? <p>None</p> : (
            <ul className="space-y-0.5">
              {enrichment.map(([kind, count]) => <li key={kind}>{kind}: {countLabel(count)}</li>)}
            </ul>
          )}
          {(integrity.coach_observations ?? 0) > 0 && (
            <p className="mt-1 text-muted-foreground">
              Coaches: {countLabel(integrity.distinct_coaches ?? 0)} ({countLabel(integrity.coach_observations ?? 0)} obs)
            </p>
          )}
          {((integrity.coach_conflicts ?? 0) > 0 || (integrity.coach_backlog_lineups ?? 0) > 0) && (
            <p className="text-muted-foreground">
              Coach gaps: {countLabel(integrity.coach_backlog_lineups ?? 0)} backlog · {countLabel(integrity.coach_conflicts ?? 0)} conflicts
            </p>
          )}
        </div>
        <div>
          <h3 className="mb-1 font-medium">Latest sync phases</h3>
          {timings.length === 0 ? <p>No timings recorded</p> : (
            <ul className="space-y-0.5">
              {timings.map(([phase, sec]) => <li key={phase}>{phase}: {sec.toFixed(2)}s</li>)}
            </ul>
          )}
          {integrity.latest_hybrid_acquisition && (
            <p className="mt-1 text-muted-foreground">
              Pathway: {String(integrity.latest_hybrid_acquisition.pathway_used ?? "DIRECT_FEED")} · Browser activations: {String(integrity.latest_hybrid_acquisition.browser_activations ?? 0)}
            </p>
          )}
          {(integrity.total_active_fixtures ?? 0) > 0 && (
            <p className="mt-1 text-muted-foreground">
              Mapped: {countLabel(integrity.mapped_fixtures ?? 0)} / {countLabel(integrity.total_active_fixtures ?? 0)} · Unbound obs: {countLabel(integrity.unbound_observed_matches ?? 0)} · Stale live: {countLabel(integrity.stale_live_fixtures ?? 0)}
            </p>
          )}
          {integrity.cohort_coverage && (
            <ul className="mt-1 space-y-0.5 text-muted-foreground">
              {Object.entries(integrity.cohort_coverage).map(([cohort, counts]) => (
                <li key={cohort}>{cohort}: {countLabel(counts.mapped)}/{countLabel(counts.total)}</li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </section>
  );
}
