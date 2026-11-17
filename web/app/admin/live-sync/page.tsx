import { LiveSyncAdmin } from "@/components/live-sync-admin";
import { LIVE_HISTORY_TYPES } from "@/lib/sync-labels";
import { SectionFailure } from "@/components/resolution/section-state";
import { adminGet } from "@/lib/admin-server";
import { parseLiveSyncProviders, parseSyncRunHistory, parseSyncRuns } from "@/lib/contracts";
import { displayDay } from "@/lib/display-date";

export const dynamic = "force-dynamic";
export const metadata = { title: "Live Sync · MatchForge" };

// Provider status, sync state and the first page of provider operations render
// on the server; committed admin:sync events keep them current afterwards.
export default async function Page() {
  const [providers, status, history] = await Promise.all([
    adminGet("/v1/admin/live-sync/providers?window=24h", parseLiveSyncProviders),
    adminGet("/v1/admin/sync-runs?include_coverage=false", parseSyncRuns),
    adminGet(`/v1/admin/sync-runs/history?page_size=25&type=${LIVE_HISTORY_TYPES.join(",")}`, parseSyncRunHistory),
  ]);
  if (!providers.ok) return <div className="page"><SectionFailure failure={providers.error} what="Live Sync" /></div>;
  return <LiveSyncAdmin initial={providers.data} initialStatus={status.ok ? status.data : undefined}
    initialHistory={history.ok ? history.data : undefined} initialDate={displayDay()} />;
}
