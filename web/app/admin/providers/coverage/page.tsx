import type { ProviderCoverageTabId } from "@/components/providers/provider-coverage-center";
import { ProviderCoveragePanel } from "@/components/providers/provider-coverage-panel";
import { ProviderSubnav } from "@/components/providers/provider-subnav";
import { SectionFailure } from "@/components/resolution/section-state";
import { adminGet } from "@/lib/admin-server";
import { parseProviderCoverage, parseSyncRuns } from "@/lib/contracts";
import { defaultProviderCoverageFromDate, displayDay } from "@/lib/display-date";

export const dynamic = "force-dynamic";
export const metadata = { title: "Provider Coverage · MatchForge" };

function param(value: string | string[] | undefined): string | undefined {
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

function validTab(value: string | undefined): ProviderCoverageTabId {
  if (value === "gaps" || value === "activity" || value === "improvements") return value;
  return "overview";
}

function validPage(value: string | undefined): number {
  const parsed = value ? Number.parseInt(value, 10) : 1;
  return Number.isFinite(parsed) && parsed >= 1 ? parsed : 1;
}

export default async function Page({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const params = await searchParams;
  const initialDate = displayDay();
  const toDate = param(params.to_date) ?? initialDate;
  const fromDate = param(params.from_date) ?? defaultProviderCoverageFromDate(toDate);
  const sort = param(params.sort) ?? "last_seen_desc";
  const page = validPage(param(params.page));
  const gapType = param(params.gap_type);
  const gapStatus = param(params.status);
  const competition = param(params.competition);
  const country = param(params.country);

  const query = new URLSearchParams({
    provider: param(params.provider) ?? "all",
    from_date: fromDate,
    to_date: toDate,
    sort,
    page: String(page),
    page_size: "25",
  });
  if (gapType) query.set("gap_type", gapType);
  if (gapStatus) query.set("status", gapStatus);
  if (competition) query.set("competition", competition);
  if (country) query.set("country", country);

  const [coverage, status] = await Promise.all([
    adminGet(`/v1/admin/provider-coverage?${query}`, parseProviderCoverage),
    adminGet("/v1/admin/sync-runs", parseSyncRuns),
  ]);

  if (!coverage.ok) {
    return (
      <div className="page sync-admin">
        <header className="page-heading">
          <div>
            <h1>Provider Coverage</h1>
            <p className="mf-muted text-sm">Cross-provider coverage audits, gap reconciliation, and matchday coverage.</p>
          </div>
        </header>
        <ProviderSubnav />
        <SectionFailure failure={coverage.error} what="Provider Coverage" />
      </div>
    );
  }

  return (
    <ProviderCoveragePanel
      initialDate={initialDate}
      initialData={coverage.data}
      initialStatus={status.ok ? status.data : undefined}
      initialTab={validTab(param(params.tab))}
      initialFilters={{ gapType, status: gapStatus, competition, country, sort, page }}
    />
  );
}
