import { Suspense, type ReactNode } from "react";
import { OverviewPanel } from "@/components/resolution/overview-panel";
import { ReleaseOperationsPanel } from "@/components/resolution/release-operations-panel";
import { SectionLoading } from "@/components/resolution/section-state";

// Keep the overview in the shared layout so filters and case navigation reuse
// the snapshot. An explicit refresh or a fresh visit can fetch it again.
export default function Layout({ children }: { children: ReactNode }) {
  return <div className="page sync-admin resolution-center">
    <header className="page-heading">
      <div><small>Local operations</small><h1>Resolution Center</h1>
        <p>Find what is wrong, why, and the safest fix. Corrections run through their owning workflows and stay pending until verified.</p></div>
    </header>
    <Suspense fallback={<SectionLoading label="Counting open cases…" />}><OverviewPanel /></Suspense>
    <Suspense fallback={<SectionLoading label="Loading release operations…" />}><ReleaseOperationsPanel /></Suspense>
    {children}
  </div>;
}
