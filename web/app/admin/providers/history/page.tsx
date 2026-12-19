import { ProviderHistoryPanel } from "@/components/providers/provider-history-panel";
import { adminGet } from "@/lib/admin-server";
import { parseSyncRunHistory, parseSyncRuns } from "@/lib/contracts";
import { displayDay } from "@/lib/display-date";
import { COVERAGE_HISTORY_TYPES } from "@/lib/sync-labels";

export const dynamic = "force-dynamic";
export const metadata = { title: "Provider History · MatchForge" };

export default async function Page() {
  const initialDate = displayDay();
  const [status, history] = await Promise.all([
    adminGet("/v1/admin/sync-runs?include_coverage=false", parseSyncRuns),
    adminGet(`/v1/admin/sync-runs/history?page_size=25&type=${COVERAGE_HISTORY_TYPES.join(",")}`, parseSyncRunHistory),
  ]);
  return (
    <ProviderHistoryPanel
      initialDate={initialDate}
      initialStatus={status.ok ? status.data : undefined}
      initialHistory={history.ok ? history.data : undefined}
    />
  );
}
