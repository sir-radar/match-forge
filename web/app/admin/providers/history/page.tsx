import { ProviderSubnav } from "@/components/providers/provider-subnav";
import { SyncAuditLog } from "@/components/sync-audit-log";
import { adminGet } from "@/lib/admin-server";
import { parseSyncRunHistory } from "@/lib/contracts";
import { COVERAGE_HISTORY_TYPES } from "@/lib/sync-labels";

export const dynamic = "force-dynamic";
export const metadata = { title: "Provider History · MatchForge" };

export default async function Page() {
  const history = await adminGet(`/v1/admin/sync-runs/history?page_size=25&type=${COVERAGE_HISTORY_TYPES.join(",")}`, parseSyncRunHistory);
  return (
    <div className="page sync-admin">
      <header className="page-heading">
        <div>
          <h1>Provider Integrity History</h1>
          <p className="mf-muted text-sm">Audit history of provider coverage audits, gap repairs, and integrity operations.</p>
        </div>
      </header>
      <ProviderSubnav />
      <SyncAuditLog
        title="Coverage & integrity operations"
        initial={history.ok ? history.data : undefined}
        defaults={{ type: COVERAGE_HISTORY_TYPES.join(",") }}
        typeOptions={COVERAGE_HISTORY_TYPES}
        revision={0}
      />
    </div>
  );
}
