import Link from "next/link";
import { Suspense } from "react";
import { AdminDuplicateWorkbench } from "@/components/resolution/admin-duplicate-workbench";
import { CasesSection } from "@/components/resolution/cases-section";
import { DeletionManifests } from "@/components/resolution/deletion-manifests";
import { SectionLoading } from "@/components/resolution/section-state";
import { TABS, hrefFor, readQuery } from "@/lib/resolution-url";

export const dynamic = "force-dynamic";
export const metadata = { title: "Resolution Center | MatchForge" };

// Server-rendered: the overview and the selected tab stream independently, so
// a slow source never blocks the rest of the page. Client islands handle only
// filters, case review, approvals and selection.
export default async function Page({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const query = readQuery(await searchParams);
  return <>
    <nav aria-label="Resolution sections" className="resolution-nav">
      {TABS.map((tab) => <Link prefetch={false} key={tab.key} href={hrefFor({ tab: tab.key })} aria-current={tab.key === query.tab ? "page" : undefined}>{tab.label}</Link>)}
    </nav>
    <AdminDuplicateWorkbench />
    <DeletionManifests />
    <Suspense fallback={<SectionLoading label="Loading cases…" />}><CasesSection query={query} /></Suspense>
  </>;
}
