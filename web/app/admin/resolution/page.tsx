import Link from "next/link";
import { Suspense } from "react";
import { AdminNavigation } from "@/components/admin-navigation";
import { CasesSection } from "@/components/resolution/cases-section";
import { OverviewPanel } from "@/components/resolution/overview-panel";
import { SectionLoading } from "@/components/resolution/section-state";
import { TABS, hrefFor, readQuery } from "@/lib/resolution-url";

export const dynamic = "force-dynamic";
export const metadata = { title: "Resolution Center | MatchForge" };

// Server-rendered: the overview and the selected tab stream independently, so
// a slow source never blocks the rest of the page. Client islands handle only
// filters, case review, approvals and selection.
export default async function Page({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const query = readQuery(await searchParams);
  return <div className="page sync-admin resolution-center">
    <AdminNavigation />
    <header className="page-heading">
      <div><small>Local operations</small><h1>Resolution Center</h1>
        <p>Find what is wrong, why, and the safest fix. Corrections run through their owning workflows and stay pending until verified.</p></div>
    </header>
    <Suspense fallback={<SectionLoading label="Counting open cases…" />}><OverviewPanel /></Suspense>
    <nav aria-label="Resolution sections" className="resolution-nav">
      {TABS.map((tab) => <Link prefetch={false} key={tab.key} href={hrefFor({ tab: tab.key })} aria-current={tab.key === query.tab ? "page" : undefined}>{tab.label}</Link>)}
    </nav>
    <Suspense fallback={<SectionLoading label="Loading cases…" />}><CasesSection query={query} /></Suspense>
  </div>;
}
