"use client";

import type { useSyncAdminState } from "@/hooks/use-sync-admin";
import type { SyncRun } from "@/lib/contracts";

type SyncRunControlsProps = {
  sync: ReturnType<typeof useSyncAdminState>;
  run: SyncRun;
  canStop?: boolean;
  canRetry: boolean;
  label: string;
};

export function SyncRunControls({
  sync,
  run,
  canStop = true,
  canRetry,
  label,
}: SyncRunControlsProps) {
  return (
    <>
      {canStop && ["RUNNING", "QUEUED"].includes(run.status) && (
        <button
          type="button"
          disabled={sync.submitting[run.run_id] !== undefined}
          onClick={() => void sync.stop(run)}
          aria-label={`Stop ${label}`}
        >
          {sync.submitting[run.run_id] === "STOP" ? "Stopping…" : "Stop"}
        </button>
      )}
      {canRetry && (
        <button
          type="button"
          disabled={sync.loading || sync.retryBlocked(run)}
          onClick={() => void sync.retry(run)}
          aria-label={`Retry ${label}`}
        >
          {sync.submitting[run.run_id] === "RETRY" ? "Retrying…" : "Retry"}
        </button>
      )}
      {sync.actionErrors[run.run_id] && <p role="alert">{sync.actionErrors[run.run_id]}</p>}
    </>
  );
}
