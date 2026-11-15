import { Suspense } from "react";
import { SectionLoading } from "@/components/resolution/section-state";
import { RivalryDetail } from "@/components/rivalries/rivalry-detail";
import { RivalryFilters, RivalryRegistry } from "@/components/rivalries/rivalry-registry";
import { RunRivalryMaintenance } from "@/components/rivalries/run-maintenance";

export const dynamic = "force-dynamic";
export const metadata = { title: "Derbies & Rivalries | MatchForge" };

const STATUSES = new Set(["VERIFIED", "CANDIDATE", "REJECTED", "DISABLED"]);

export default async function Page({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const query = await searchParams;
  const status = typeof query.status === "string" && STATUSES.has(query.status) ? query.status : "";
  const search = typeof query.q === "string" ? query.q.slice(0, 120) : "";
  const page = typeof query.page === "string" && /^\d{1,5}$/.test(query.page) ? query.page : "1";
  const rivalry = typeof query.rivalry === "string" && /^[a-z0-9][a-z0-9-]{0,159}$/.test(query.rivalry) ? query.rivalry : "";
  return <div className="page sync-admin resolution-center space-y-4">
    <header className="page-heading"><div>
      <h1>Derbies &amp; Rivalries</h1>
      <p className="mf-muted">Display-only labels for fixtures. They never change forecasts. Candidates stay hidden from users until verified with a linked reference.</p>
    </div></header>
    <RunRivalryMaintenance />
    {rivalry && <Suspense fallback={<SectionLoading label="Loading rivalry…" />}><RivalryDetail id={rivalry} /></Suspense>}
    <RivalryFilters status={status} search={search} />
    <Suspense fallback={<SectionLoading label="Loading rivalry registry…" />}><RivalryRegistry status={status} search={search} page={page} /></Suspense>
  </div>;
}
