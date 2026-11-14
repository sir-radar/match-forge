import { DataSyncAdmin } from "@/components/data-sync-admin";
import { adminGet } from "@/lib/admin-server";
import { parseSyncRuns } from "@/lib/contracts";
import { displayDay } from "@/lib/display-date";

export const dynamic = "force-dynamic";
export const metadata = { title: "Data Sync · MatchForge" };

// Runs, coverage and provider settings render on the server. If that read
// fails, the island loads on mount and shows its own retryable error.
export default async function Page() {
  const status = await adminGet("/v1/admin/sync-runs", parseSyncRuns);
  return <DataSyncAdmin initialDate={displayDay()} initial={status.ok ? status.data : undefined} />;
}
