import { cookies } from "next/headers";
import { Suspense } from "react";
import { OwnerSessionProvider, OwnerSessionStatus } from "@/components/external-sources/owner-actions";
import { SectionLoading } from "@/components/resolution/section-state";
import { RivalryDetail } from "@/components/rivalries/rivalry-detail";
import { AutomationStatus, LinkQueue, ReviewQueue, RIVALRY_VIEWS, RivalryTabs, VerifiedList, type RivalryView } from "@/components/rivalries/rivalry-queues";
import { OWNER_SESSION_COOKIE, ownerSessionExpiry } from "@/lib/owner-session";

export const dynamic = "force-dynamic";
export const metadata = { title: "Derbies & Rivalries | MatchForge" };

export default async function Page({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const query = await searchParams;
  const view: RivalryView = RIVALRY_VIEWS.find((item) => item.view === query.view)?.view ?? "review";
  const search = typeof query.q === "string" ? query.q.slice(0, 120) : "";
  const page = typeof query.page === "string" && /^\d{1,5}$/.test(query.page) ? query.page : "1";
  const rivalry = typeof query.rivalry === "string" && /^[a-z0-9][a-z0-9-]{0,159}$/.test(query.rivalry) ? query.rivalry : "";
  const expiry = ownerSessionExpiry((await cookies()).get(OWNER_SESSION_COOKIE)?.value);
  return <OwnerSessionProvider initialExpiry={expiry}>
    <div className="page sync-admin resolution-center space-y-4">
      <header className="page-heading"><div>
        <h1>Derbies &amp; Rivalries</h1>
        <p className="mf-muted">Labels on fixtures for context only. They never change forecasts.</p>
        <OwnerSessionStatus />
      </div></header>
      <Suspense fallback={<SectionLoading label="Loading sections…" />}><RivalryTabs current={view} /></Suspense>
      {rivalry && <Suspense key={rivalry} fallback={<SectionLoading label="Loading rivalry…" />}><RivalryDetail id={rivalry} /></Suspense>}
      <Suspense key={`${view}:${page}:${search}`} fallback={<SectionLoading label="Loading…" />}>
        {view === "review" ? <ReviewQueue page={page} search={search} />
          : view === "links" ? <LinkQueue page={page} />
          : view === "verified" ? <VerifiedList page={page} search={search} />
          : <AutomationStatus />}
      </Suspense>
    </div>
  </OwnerSessionProvider>;
}
