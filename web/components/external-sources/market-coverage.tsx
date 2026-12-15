import Link from "next/link";
import { SectionFailure } from "@/components/resolution/section-state";
import { adminGet } from "@/lib/admin-server";

export interface ProviderMarketCoverage {
  source_code: string;
  total: number;
  recognized: number;
  resolved: number;
  unsupported: number;
  awaiting_data: number;
  recognition_rate: number;
  resolution_rate: number;
  distinct_market_count: number;
}

export interface UnknownAliasEntry {
  source_code: string;
  raw_label: string;
  occurrences: number;
  sample_prediction_ids: string[];
}

export interface MarketCoverageReport {
  total_predictions: number;
  recognized_count: number;
  resolved_count: number;
  unsupported_count: number;
  unknown_alias_count: number;
  recognition_rate: number;
  resolution_rate: number;
  settlement_error_rate?: number;
  providers: ProviderMarketCoverage[];
  unknown_aliases: UnknownAliasEntry[];
  blockers: Record<string, number>;
  recovery_progress: Array<{ basis: string; count: number }>;
}

function pct(value: number) {
  return `${(value * 100).toFixed(1)}%`;
}

export function MarketCoverageView({ report }: { report: MarketCoverageReport }) {
  const blockerEntries = Object.entries(report.blockers).sort((a, b) => b[1] - a[1]);
  return (
    <div className="grid gap-4">
      <section className="grid grid-cols-2 gap-3 sm:grid-cols-6" aria-label="Market coverage summary">
        <div className="mf-panel p-3"><div className="mf-muted text-xs">Recognition rate</div><div className="text-lg font-semibold">{pct(report.recognition_rate)}</div></div>
        <div className="mf-panel p-3"><div className="mf-muted text-xs">Resolution rate</div><div className="text-lg font-semibold">{pct(report.resolution_rate)}</div></div>
        <div className="mf-panel p-3"><div className="mf-muted text-xs">Unsupported markets</div><div className="text-lg font-semibold">{report.unsupported_count}</div></div>
        <div className="mf-panel p-3"><div className="mf-muted text-xs">Unknown aliases</div><div className="text-lg font-semibold">{report.unknown_alias_count}</div></div>
        <div className="mf-panel p-3"><div className="mf-muted text-xs">Settlement error rate</div><div className="text-lg font-semibold">{pct(report.settlement_error_rate ?? 0)}</div></div>
        <div className="mf-panel p-3"><div className="mf-muted text-xs">Total predictions</div><div className="text-lg font-semibold">{report.total_predictions}</div></div>
      </section>

      <section className="mf-panel p-4">
        <h2 className="mb-2 text-base font-semibold">Provider Market Coverage</h2>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-mf-highest text-xs mf-muted">
                <th className="py-2 pr-3">Provider</th>
                <th className="py-2 pr-3">Total</th>
                <th className="py-2 pr-3">Recognized</th>
                <th className="py-2 pr-3">Resolved</th>
                <th className="py-2 pr-3">Awaiting data</th>
                <th className="py-2 pr-3">Unsupported</th>
                <th className="py-2 pr-3">Recognition %</th>
                <th className="py-2">Distinct markets</th>
              </tr>
            </thead>
            <tbody>
              {report.providers.map((p) => (
                <tr key={p.source_code} className="border-b border-mf-high">
                  <td className="py-2 pr-3 font-medium">{p.source_code}</td>
                  <td className="py-2 pr-3">{p.total}</td>
                  <td className="py-2 pr-3">{p.recognized}</td>
                  <td className="py-2 pr-3">{p.resolved}</td>
                  <td className="py-2 pr-3">{p.awaiting_data}</td>
                  <td className="py-2 pr-3">{p.unsupported}</td>
                  <td className="py-2 pr-3">{pct(p.recognition_rate)}</td>
                  <td className="py-2">{p.distinct_market_count}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="mf-panel p-4">
        <h2 className="mb-2 text-base font-semibold">Unknown Provider Aliases</h2>
        {report.unknown_aliases.length === 0 ? (
          <p className="mf-muted text-sm">No unmapped provider aliases detected.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-mf-highest text-xs mf-muted">
                  <th className="py-2 pr-3">Provider</th>
                  <th className="py-2 pr-3">Original label</th>
                  <th className="py-2 pr-3">Occurrences</th>
                  <th className="py-2">Investigate</th>
                </tr>
              </thead>
              <tbody>
                {report.unknown_aliases.map((item) => (
                  <tr key={`${item.source_code}:${item.raw_label}`} className="border-b border-mf-high">
                    <td className="py-2 pr-3">{item.source_code}</td>
                    <td className="py-2 pr-3 font-mono">{item.raw_label}</td>
                    <td className="py-2 pr-3">{item.occurrences}</td>
                    <td className="py-2">
                      <Link
                        prefetch={false}
                        className="underline"
                        href={`/predictions?market=UNMAPPED&source=${encodeURIComponent(item.source_code)}&q=${encodeURIComponent(item.raw_label)}`}
                      >
                        Inspect predictions
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {blockerEntries.length > 0 && (
        <section className="mf-panel p-4">
          <h2 className="mb-2 text-base font-semibold">Pending Settlement Blockers</h2>
          <ul className="grid gap-1 text-sm">
            {blockerEntries.map(([blocker, count]) => (
              <li key={blocker} className="flex justify-between">
                <span className="font-mono">{blocker}</span>
                <span>{count}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
      {report.recovery_progress.length > 0 && (
        <section className="mf-panel p-4">
          <h2 className="mb-2 text-base font-semibold">Historical Recovery Progress</h2>
          <ul className="grid gap-1 text-sm">
            {report.recovery_progress.map((item) => (
              <li key={item.basis} className="flex justify-between">
                <span className="font-mono">{item.basis}</span>
                <span>{item.count}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

export async function MarketCoverage({ source }: { source: string }) {
  const query = source ? `?source=${encodeURIComponent(source)}` : "";
  const result = await adminGet<MarketCoverageReport>(
    `/v1/admin/external-sources/market-coverage${query}`,
    (value) => value as MarketCoverageReport,
  );
  if (!result.ok) {
    return <SectionFailure what="market coverage" failure={result.error} />;
  }
  return <MarketCoverageView report={result.data} />;
}
