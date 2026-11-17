import { DataSyncAdmin } from "@/components/data-sync-admin";
import { adminGet } from "@/lib/admin-server";
import { parseSettlementPreview, parseSyncRunHistory, parseSyncRuns } from "@/lib/contracts";
import { displayDay } from "@/lib/display-date";

export const dynamic = "force-dynamic";
export const metadata = { title: "Data Sync · MatchForge" };

// Status, coverage, settlement counts and the first audit-log page render on the
// server. If a read fails, its island loads on mount and shows its own retryable error.
export default async function Page() {
  const [status, history, settlement] = await Promise.all([
    adminGet("/v1/admin/sync-runs", parseSyncRuns),
    adminGet("/v1/admin/sync-runs/history?page_size=25", parseSyncRunHistory),
    adminGet("/v1/admin/external-settlement/preview", parseSettlementPreview),
  ]);
  return <DataSyncAdmin initialDate={displayDay()} initial={status.ok ? status.data : undefined} initialHistory={history.ok ? history.data : undefined}
    initialSettlement={settlement.ok ? settlement.data : undefined} />;
}
