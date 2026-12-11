import { ProviderCoverageAdmin } from "@/components/provider-coverage/provider-coverage-admin";
import type { ProviderCoverageTabId } from "@/components/provider-coverage/provider-coverage-center";
import { SectionFailure } from "@/components/resolution/section-state";
import { adminGet } from "@/lib/admin-server";
import { parseProviderCoverage, parseSyncRunHistory, parseSyncRuns } from "@/lib/contracts";
import { displayDay } from "@/lib/display-date";
import { COVERAGE_HISTORY_TYPES } from "@/lib/sync-labels";

export const dynamic = "force-dynamic";
export const metadata = { title: "Provider Coverage & Integrity · MatchForge" };

function defaultFromDate(toDate: string): string {
  const parsed = Date.parse(`${toDate}T00:00:00Z`);
  if (Number.isNaN(parsed)) return toDate;
  return new Date(parsed - 7 * 86_400_000).toISOString().slice(0, 10);
}

function param(value: string | string[] | undefined): string | undefined {
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

function validTab(value: string | undefined): ProviderCoverageTabId {
  if (value === "gaps" || value === "activity" || value === "improvements") return value;
  return "overview";
}

// Provider coverage, matchday integrity and coverage/integrity operation history
// render on the server; committed admin:sync events keep them current afterwards.
export default async function Page({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const params = await searchParams;
  const initialDate = displayDay();
  const toDate = param(params.to_date) ?? initialDate;
  const fromDate = param(params.from_date) ?? defaultFromDate(toDate);
  const query = new URLSearchParams({
    provider: param(params.provider) ?? "all",
    from_date: fromDate,
    to_date: toDate,
    sort: param(params.sort) ?? "last_seen_desc",
    page: param(params.page) ?? "1",
    page_size: "25",
  });
  const gapType = param(params.gap_type);
  const gapStatus = param(params.status);
  const competition = param(params.competition);
  const country = param(params.country);
  if (gapType) query.set("gap_type", gapType);
  if (gapStatus) query.set("status", gapStatus);
  if (competition) query.set("competition", competition);
  if (country) query.set("country", country);

  const [coverage, status, history] = await Promise.all([
    adminGet(`/v1/admin/provider-coverage?${query}`, parseProviderCoverage),
    adminGet("/v1/admin/sync-runs", parseSyncRuns),
    adminGet(`/v1/admin/sync-runs/history?page_size=25&type=${COVERAGE_HISTORY_TYPES.join(",")}`, parseSyncRunHistory),
  ]);

  if (!coverage.ok) {
    return (
      <div className="page">
        <SectionFailure failure={coverage.error} what="Provider Coverage & Integrity" />
      </div>
    );
  }

  return (
    <ProviderCoverageAdmin
      initialDate={initialDate}
      initialData={coverage.data}
      initialStatus={status.ok ? status.data : undefined}
      initialHistory={history.ok ? history.data : undefined}
      initialTab={validTab(param(params.tab))}
    />
  );
}
