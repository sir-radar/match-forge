import { ProviderOverviewPanel } from "@/components/providers/provider-overview-panel";
import { SectionFailure } from "@/components/resolution/section-state";
import { adminGet } from "@/lib/admin-server";
import { parseProviderCoverage } from "@/lib/contracts";
import { defaultProviderCoverageFromDate, displayDay } from "@/lib/display-date";
import type { ProviderAlertsResponse, ProvidersOverviewResponse } from "@/lib/provider-integrity";

export const dynamic = "force-dynamic";
export const metadata = { title: "Provider Integrity Center · MatchForge" };

export default async function Page() {
  const initialDate = displayDay();
  const fromDate = defaultProviderCoverageFromDate(initialDate);
  const [providers, alerts, coverage] = await Promise.all([
    adminGet("/v1/admin/providers", (v) => v as ProvidersOverviewResponse),
    adminGet("/v1/admin/provider-integrity/alerts", (v) => v as ProviderAlertsResponse),
    adminGet(`/v1/admin/provider-coverage?provider=all&from_date=${fromDate}&to_date=${initialDate}&sort=last_seen_desc&page=1&page_size=25`, parseProviderCoverage),
  ]);

  if (!providers.ok) {
    return (
      <div className="page">
        <SectionFailure failure={providers.error} what="Provider Integrity Center" />
      </div>
    );
  }

  return (
    <ProviderOverviewPanel
      providers={providers.data.providers ?? []}
      alerts={alerts.ok ? (alerts.data.alerts ?? []) : undefined}
      initialDate={initialDate}
      initialCoverage={coverage.ok ? coverage.data : undefined}
    />
  );
}
