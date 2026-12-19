"use client";

import Link from "next/link";
import type { ProviderCoverageResponse, ProviderMatchdayCoverage, SyncRunsResponse } from "@/lib/contracts";
import { useSyncAdminState } from "@/hooks/use-sync-admin";
import { LiveUpdateStatus } from "@/components/live-update-status";
import {
  ProviderCoverageCenter,
  type ProviderCoverageInitialFilters,
  type ProviderCoverageTabId,
} from "@/components/providers/provider-coverage-center";
import { ProviderSubnav } from "@/components/providers/provider-subnav";
import { countLabel, COVERAGE_HISTORY_TYPES, formatTime, PROVIDER_LABELS, runLabel, STATUS_LABELS } from "@/lib/sync-labels";

type Props = {
  initialDate: string;
  initialData: ProviderCoverageResponse;
  initialStatus?: SyncRunsResponse;
  initialTab?: ProviderCoverageTabId;
  initialFilters?: ProviderCoverageInitialFilters;
};

const COVERAGE_TYPE_SET = new Set<string>(COVERAGE_HISTORY_TYPES);

export function ProviderCoveragePanel({
  initialDate,
  initialData,
  initialStatus,
  initialTab,
  initialFilters,
}: Props) {
  const sync = useSyncAdminState(initialDate, initialStatus, true);
  const activeCoverageRuns = sync.active.filter((run) => COVERAGE_TYPE_SET.has(run.sync_type));

  return (
    <div className="page sync-admin">
      <header className="page-heading">
        <div>
          <h1>Provider Coverage</h1>
          <p className="mf-muted text-sm">
            Cross-provider coverage audits, gap reconciliation, and matchday coverage. Real-time fetch monitoring stays on{" "}
            <Link className="underline" href="/admin/live-sync">Live Sync</Link>, manual case review lives in{" "}
            <Link className="underline" href="/admin/resolution">Resolution Center</Link>, and full operation history lives on{" "}
            <Link className="underline" href="/admin/providers/history">History</Link>.
          </p>
          <LiveUpdateStatus available={Boolean(initialData.checkpoint)} onRefresh={() => { void sync.reload(); }} />
        </div>
      </header>

      <ProviderSubnav />

      {activeCoverageRuns.length > 0 && (
        <section className="sync-status" role="status" aria-live="polite">
          <strong>Active operations</strong>
          {activeCoverageRuns.map((run) => (
            <span key={run.run_id}>{STATUS_LABELS[run.status]} · {runLabel(run)}</span>
          ))}
        </section>
      )}

      <ProviderCoverageCenter
        initialDate={initialDate}
        initialData={initialData}
        initialTab={initialTab}
        initialFilters={initialFilters}
      />

      <ProviderMatchdayCoveragePanel rows={sync.coverage?.provider_matchdays} />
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
