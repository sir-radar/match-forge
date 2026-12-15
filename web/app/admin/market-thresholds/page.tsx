import { cookies } from "next/headers";
import { OwnerSessionProvider, OwnerSessionStatus } from "@/components/external-sources/owner-actions";
import { SectionFailure } from "@/components/resolution/section-state";
import { MarketThresholdsConsole } from "@/components/admin/market-thresholds-console";
import { adminGet } from "@/lib/admin-server";
import { parseMarketThresholdsView } from "@/lib/contracts";
import { OWNER_SESSION_COOKIE, ownerSessionExpiry } from "@/lib/owner-session";

export const dynamic = "force-dynamic";
export const metadata = { title: "Market Threshold Management | MatchForge" };

export default async function MarketThresholdsPage() {
  const result = await adminGet("/v1/admin/market-thresholds", parseMarketThresholdsView);
  const expiry = ownerSessionExpiry((await cookies()).get(OWNER_SESSION_COOKIE)?.value);

  return (
    <OwnerSessionProvider initialExpiry={expiry}>
      <div className="page sync-admin resolution-center space-y-4">
        <header className="page-heading">
          <div>
            <h1>Market Threshold Management</h1>
            <p className="mf-muted">
              Configure qualification thresholds for High-Probability Markets discovery without code
              changes or deployments.
            </p>
            <OwnerSessionStatus />
          </div>
        </header>
        {result.ok ? (
          <MarketThresholdsConsole
            key={`${result.data.global.version}-${result.data.history[0]?.event_id ?? "none"}`}
            initialData={result.data}
          />
        ) : (
          <SectionFailure failure={result.error} what="market thresholds" />
        )}
      </div>
    </OwnerSessionProvider>
  );
}
