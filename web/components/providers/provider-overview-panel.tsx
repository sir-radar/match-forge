"use client";

import Link from "next/link";
import type { ProviderCoverageResponse } from "@/lib/contracts";
import type { ProviderOverviewItem } from "@/lib/provider-integrity";
import { ProviderCoverageCenter } from "@/components/provider-coverage/provider-coverage-center";
import { EmptyMessage } from "@/components/resolution/section-state";
import { ProviderSubnav } from "@/components/providers/provider-subnav";

type AlertSummary = {
  open_incidents?: number;
  open_findings?: number;
  open_remediation_cases?: number;
};

export function ProviderOverviewPanel({
  providers,
  alerts,
  initialDate,
  initialCoverage,
}: {
  providers: ProviderOverviewItem[];
  alerts?: AlertSummary;
  initialDate?: string;
  initialCoverage?: ProviderCoverageResponse;
}) {
  return (
    <div className="page sync-admin">
      <header className="page-heading">
        <div>
          <h1>Provider Integrity Center</h1>
          <p className="mf-muted text-sm">
            Provider permissions, incident containment, assessment coverage, conflicts, and governed remediation across all registered providers.
          </p>
        </div>
      </header>

      <ProviderSubnav />

      {alerts ? (
        <section aria-label="Integrity alerts" className="my-3 grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div className="rounded-sm border p-3 text-sm">
            <div className="mf-muted text-xs">Open Incidents</div>
            <div className="text-lg font-semibold">{alerts.open_incidents ?? 0}</div>
          </div>
          <div className="rounded-sm border p-3 text-sm">
            <div className="mf-muted text-xs">Open Findings</div>
            <div className="text-lg font-semibold">{alerts.open_findings ?? 0}</div>
          </div>
          <div className="rounded-sm border p-3 text-sm">
            <div className="mf-muted text-xs">Open Remediation Cases</div>
            <div className="text-lg font-semibold">{alerts.open_remediation_cases ?? 0}</div>
          </div>
        </section>
      ) : null}

      <section aria-labelledby="providers-inventory-heading" className="my-4">
        <h2 id="providers-inventory-heading" className="mb-2 text-base font-semibold">Registered Providers</h2>
        {providers.length === 0 ? (
          <EmptyMessage title="No providers registered" detail="No provider records were returned by the integrity registry." />
        ) : (
          <div className="overflow-x-auto rounded-sm border">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b bg-[var(--high)]">
                  <th className="px-3 py-2">Provider</th>
                  <th className="px-3 py-2">Type</th>
                  <th className="px-3 py-2">Fetch</th>
                  <th className="px-3 py-2">Canonical</th>
                  <th className="px-3 py-2">Model Input</th>
                  <th className="px-3 py-2">Open Incidents</th>
                  <th className="px-3 py-2">Last Assessment</th>
                  <th className="px-3 py-2">Inspect</th>
                </tr>
              </thead>
              <tbody>
                {providers.map((item) => (
                  <tr key={item.code} className="border-b last:border-b-0">
                    <td className="px-3 py-2 font-medium">
                      <Link className="underline" href={`/admin/providers/${encodeURIComponent(item.code)}`}>
                        {item.name}
                      </Link>
                      <span className="mf-muted ml-1.5 font-mono text-[11px]">{item.code}</span>
                    </td>
                    <td className="px-3 py-2">{item.source_type}</td>
                    <td className="px-3 py-2 font-mono">{item.fetch_level}</td>
                    <td className="px-3 py-2 font-mono">{item.canonical_level}</td>
                    <td className="px-3 py-2 font-mono">{item.model_input_level}</td>
                    <td className="px-3 py-2">{item.open_incidents}</td>
                    <td className="px-3 py-2">{item.latest_assessment_at ?? "Never"}</td>
                    <td className="px-3 py-2">
                      <Link className="underline" href={`/admin/providers/${encodeURIComponent(item.code)}`}>Manage</Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {initialDate && initialCoverage ? (
        <ProviderCoverageCenter initialDate={initialDate} initialData={initialCoverage} />
      ) : null}
    </div>
  );
}
