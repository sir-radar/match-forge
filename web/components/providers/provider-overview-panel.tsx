"use client";

import Link from "next/link";
import type { ProviderCoverageResponse } from "@/lib/contracts";
import type { ProviderIncidentItem, ProviderOverviewItem } from "@/lib/provider-integrity";
import { EmptyMessage } from "@/components/resolution/section-state";
import { ProviderSubnav } from "@/components/providers/provider-subnav";
import { countLabel } from "@/lib/sync-labels";

const SEVERITY_RANK: Record<string, number> = { CRITICAL: 0, HIGH: 1, MEDIUM: 2, LOW: 3 };

function highestSeverity(alerts: ProviderIncidentItem[]): string {
  if (alerts.length === 0) return "NONE";
  return alerts.reduce((best, item) =>
    (SEVERITY_RANK[item.severity] ?? 9) < (SEVERITY_RANK[best] ?? 9) ? item.severity : best,
  alerts[0].severity);
}

export function ProviderOverviewPanel({
  providers,
  alerts,
  initialCoverage,
}: {
  providers: ProviderOverviewItem[];
  alerts?: ProviderIncidentItem[];
  initialCoverage?: ProviderCoverageResponse;
}) {
  const alertList = alerts ?? [];
  const criticalCount = alertList.filter((a) => a.severity === "CRITICAL").length;
  const summary = initialCoverage?.overview.all_providers;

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

      <section aria-label="Integrity alerts" className="my-3 grid grid-cols-1 gap-3 sm:grid-cols-3">
        <div className="rounded-sm border p-3 text-sm">
          <div className="mf-muted text-xs">Open Alerts</div>
          <div className="text-lg font-semibold">{alertList.length}</div>
        </div>
        <div className="rounded-sm border p-3 text-sm">
          <div className="mf-muted text-xs">Critical Alerts</div>
          <div className="text-lg font-semibold">{criticalCount}</div>
        </div>
        <div className="rounded-sm border p-3 text-sm">
          <div className="mf-muted text-xs">Highest Severity</div>
          <div className="text-lg font-semibold font-mono">{highestSeverity(alertList)}</div>
        </div>
      </section>

      {summary ? (
        <section aria-labelledby="providers-coverage-summary-heading" className="my-4 rounded-sm border p-4">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 id="providers-coverage-summary-heading" className="text-base font-semibold">Coverage Summary</h2>
              <p className="mf-muted text-xs">
                {initialCoverage.scope.from_date} to {initialCoverage.scope.to_date} ({initialCoverage.scope.timezone})
              </p>
            </div>
            <Link className="rounded-sm border px-2.5 py-1.5 text-xs font-medium hover:bg-[var(--high)]" href="/admin/providers/coverage">
              View detailed coverage &amp; operations
            </Link>
          </div>
          <dl className="grid grid-cols-2 gap-3 text-xs sm:grid-cols-5">
            <div>
              <dt className="mf-muted">Reference Canonical</dt>
              <dd className="mt-0.5 text-base font-semibold">{countLabel(summary.reference_canonical_count)}</dd>
            </div>
            <div>
              <dt className="mf-muted">Any Provider Mapped</dt>
              <dd className="mt-0.5 text-base font-semibold">
                {countLabel(summary.any_provider_mapped_count)}
                {summary.reference_coverage_pct != null ? ` (${summary.reference_coverage_pct.toFixed(1)}%)` : ""}
              </dd>
            </div>
            <div>
              <dt className="mf-muted">Unmapped Canonical</dt>
              <dd className="mt-0.5 text-base font-semibold">{countLabel(summary.unmapped_canonical_count)}</dd>
            </div>
            <div>
              <dt className="mf-muted">Open Gaps</dt>
              <dd className="mt-0.5 text-base font-semibold">{countLabel(summary.open_gaps_count)}</dd>
            </div>
            <div>
              <dt className="mf-muted">Verified Recovered</dt>
              <dd className="mt-0.5 text-base font-semibold">{countLabel(summary.recovered_count)}</dd>
            </div>
          </dl>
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
    </div>
  );
}
