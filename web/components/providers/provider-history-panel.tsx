"use client";

import type { SyncRunHistory, SyncRunsResponse } from "@/lib/contracts";
import { useSyncAdminState } from "@/hooks/use-sync-admin";
import { LiveUpdateStatus } from "@/components/live-update-status";
import { ProviderSubnav } from "@/components/providers/provider-subnav";
import { SyncAuditLog } from "@/components/sync-audit-log";
import { COVERAGE_HISTORY_TYPES, runLabel, STATUS_LABELS } from "@/lib/sync-labels";

type Props = {
  initialDate: string;
  initialStatus?: SyncRunsResponse;
  initialHistory?: SyncRunHistory;
};

const COVERAGE_TYPE_SET = new Set<string>(COVERAGE_HISTORY_TYPES);

export function ProviderHistoryPanel({ initialDate, initialStatus, initialHistory }: Props) {
  const sync = useSyncAdminState(initialDate, initialStatus, false);
  const activeCoverageRuns = sync.active.filter((run) => COVERAGE_TYPE_SET.has(run.sync_type));
  const revision = sync.runs.length + sync.active.length;

  return (
    <div className="page sync-admin">
      <header className="page-heading">
        <div>
          <h1>Provider Integrity History</h1>
          <p className="mf-muted text-sm">
            Audit history of provider coverage audits, gap repairs, and integrity operations.
            Per-provider governance decision history is on each provider&apos;s detail page.
          </p>
          <LiveUpdateStatus
            available={Boolean(initialStatus?.checkpoint)}
            onRefresh={() => { void sync.reload(); }}
          />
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
