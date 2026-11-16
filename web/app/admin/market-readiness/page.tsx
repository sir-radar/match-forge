import { MarketReadinessAdmin } from "@/components/market-readiness-admin";
import { SectionFailure } from "@/components/resolution/section-state";
import { adminGet } from "@/lib/admin-server";
import { parseMarketScopes } from "@/lib/contracts";

export const dynamic = "force-dynamic";
export const metadata = { title: "Market Readiness · MatchForge" };

// The competition and season selector renders on the server; the readiness
// report runs on demand because it executes a diagnostic per scope.
export default async function Page() {
  const scopes = await adminGet("/v1/admin/market-readiness/scopes", parseMarketScopes);
  if (!scopes.ok) return <div className="page"><SectionFailure failure={scopes.error} what="Market Readiness" /></div>;
  return <MarketReadinessAdmin initialCompetitions={scopes.data} />;
}
