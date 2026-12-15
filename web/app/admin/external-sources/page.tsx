import Link from "next/link";
import { cookies } from "next/headers";
import { Suspense } from "react";
import { CollectionActivity } from "@/components/external-sources/collection-activity";
import { MarketCoverage } from "@/components/external-sources/market-coverage";
import { SourceAudit } from "@/components/external-sources/source-audit";
import { AddExternalSource } from "@/components/external-sources/manage-source";
import { OwnerSessionProvider, OwnerSessionStatus } from "@/components/external-sources/owner-actions";
import { ManagedSource } from "@/components/external-sources/source-management";
import { PerformanceFilters, readPerformanceScope, SourcePerformance } from "@/components/external-sources/source-performance";
import { SourceRegistry } from "@/components/external-sources/source-registry";
import { SectionLoading } from "@/components/resolution/section-state";
import { displayDay } from "@/lib/display-date";
import { OWNER_SESSION_COOKIE, ownerSessionExpiry } from "@/lib/owner-session";

export const dynamic = "force-dynamic";
export const metadata = { title: "External Prediction Sources | MatchForge" };

const SECTIONS = [
  { view: "", label: "Source management" },
  { view: "audit", label: "Access and adapter audit" },
  { view: "performance", label: "Prediction performance" },
  { view: "coverage", label: "Market coverage" },
  { view: "activity", label: "Collection activity" },
] as const;

export default async function Page({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const query = await searchParams;
  const day = typeof query.date === "string" && /^\d{4}-\d{2}-\d{2}$/.test(query.date) ? query.date : displayDay();
  const search = typeof query.q === "string" ? query.q : "";
  const page = typeof query.page === "string" ? query.page : "1";
  const source = typeof query.source === "string" && /^[a-z][a-z0-9_]{0,62}$/.test(query.source) ? query.source : "";
  const view = typeof query.view === "string" && SECTIONS.some((section) => section.view === query.view) ? query.view : "";
  const scope = readPerformanceScope(query, day);
  const run = typeof query.run === "string" && /^[0-9a-f-]{36}$/.test(query.run) ? query.run : undefined;
  const asOf = typeof query.as_of === "string" && !Number.isNaN(Date.parse(query.as_of)) ? query.as_of : undefined;
  const manage = typeof query.manage === "string" && /^[a-z][a-z0-9_]{0,62}$/.test(query.manage) ? query.manage : "";
  const expiry = ownerSessionExpiry((await cookies()).get(OWNER_SESSION_COOKIE)?.value);
  // Moving between sections keeps the prediction day and the selected source.
  const sectionHref = (target: string) => `?${new URLSearchParams({ ...(target ? { view: target } : {}), date: day, ...(source ? { source } : {}) })}`;
  return <OwnerSessionProvider initialExpiry={expiry}>
    <div className="page sync-admin resolution-center">
      <header className="page-heading"><div><h1>External Prediction Sources</h1><OwnerSessionStatus /></div></header>
      <nav className="resolution-nav" aria-label="External source sections">
        {SECTIONS.map((section) => <Link prefetch={false} key={section.view} href={sectionHref(section.view)} aria-current={view === section.view ? "page" : undefined}>{section.label}</Link>)}
      </nav>
      {view === "audit" ? <Suspense key={`${day}:${source}`} fallback={<SectionLoading label="Loading source audit…" />}>
        <SourceAudit day={day} source={source} />
      </Suspense> : view === "performance" ? <>
        <PerformanceFilters day={day} scope={scope} />
        <Suspense key={JSON.stringify(scope)} fallback={<SectionLoading label="Loading prediction performance…" />}><SourcePerformance scope={scope} day={day} /></Suspense>
      </> : view === "coverage" ? <Suspense key={source} fallback={<SectionLoading label="Loading market coverage…" />}>
        <MarketCoverage source={source} />
      </Suspense> : view === "activity" ? <Suspense key={`${source}:${page}:${asOf ?? ""}`} fallback={<SectionLoading label="Loading collection activity…" />}>
        <CollectionActivity day={day} source={source} page={page} asOf={asOf} />
      </Suspense> : <>
        <AddExternalSource day={day} />
        {manage && <Suspense fallback={<SectionLoading label="Loading source details…" />}>
          <ManagedSource code={manage} day={day} run={run} />
        </Suspense>}
        <Suspense fallback={<SectionLoading label="Loading source registry…" />}>
          <SourceRegistry day={day} search={search} page={page} />
        </Suspense>
      </>}
    </div>
  </OwnerSessionProvider>;
}
