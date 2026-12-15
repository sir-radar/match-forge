"use client";

import type { FixtureHighProbabilityMarkets } from "@/lib/contracts";
import { EmptyState, ResourceError, ResourceLoading } from "@/components/resource-state";

type Props = {
  data: FixtureHighProbabilityMarkets | null;
  loading: boolean;
  error: string | null;
  retry: () => void;
};

function formatStamp(value: string) {
  return new Intl.DateTimeFormat("en-GB", {
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(value));
}

function thresholdSourceLabel(source: string) {
  if (source === "MARKET_OVERRIDE") return "Market override";
  if (source === "GLOBAL_DEFAULT") return "Global default";
  return "Fallback default";
}

export function HighProbabilityMarketsPanel({ data, loading, error, retry }: Props) {
  if (loading && !data) return <ResourceLoading label="Loading qualifying markets" />;
  if (error && !data) return <ResourceError message={error} retry={retry} />;
  if (!data || data.markets.length === 0) {
    return (
      <EmptyState
        title="No qualifying markets"
        detail="No eligible production model predictions currently meet the configured market thresholds."
      />
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded bg-mf-low px-3 py-2 text-xs text-mf-muted">
        <span>
          <strong className="text-mf-ink">{data.qualifying_count}</strong>{" "}
          distinct qualifying {data.qualifying_count === 1 ? "market" : "markets"} ·{" "}
          {data.markets.length} model {data.markets.length === 1 ? "prediction" : "predictions"} ·{" "}
          Global default {data.global_default_threshold_pct.toFixed(2)}%
        </span>
        <span className="font-mono">Policy v{data.policy_version}</span>
      </div>

      <div className="space-y-2">
        {data.markets.map((entry) => (
          <article
            key={`${entry.model_id}-${entry.model_version}-${entry.market_id}-${entry.selection_key}`}
            className="rounded border border-mf-high bg-mf-container p-3"
          >
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium text-mf-ink">{entry.market_name}</span>
                  <span className="rounded bg-mf-high px-1.5 py-0.5 font-mono text-[11px] text-mf-muted">
                    {entry.category}
                  </span>
                </div>
                <p className="mt-0.5 text-sm text-mf-secondary">{entry.selection_label}</p>
              </div>
              <div className="text-right font-mono">
                <div className="text-lg font-semibold text-mf-primary">
                  {entry.probability_pct.toFixed(2)}%
                </div>
                <div className="text-xs text-mf-muted">
                  Threshold {entry.threshold_pct.toFixed(2)}% ({thresholdSourceLabel(entry.threshold_source)})
                </div>
              </div>
            </div>

            <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 border-t border-mf-high pt-2 text-xs text-mf-muted sm:grid-cols-4">
              <div>
                <dt className="text-[11px] uppercase tracking-wide">Model</dt>
                <dd className="font-mono text-mf-ink">{entry.model_id}</dd>
              </div>
              <div>
                <dt className="text-[11px] uppercase tracking-wide">Version</dt>
                <dd className="font-mono text-mf-ink">{entry.model_version}</dd>
              </div>
              <div>
                <dt className="text-[11px] uppercase tracking-wide">Predicted</dt>
                <dd className="font-mono text-mf-ink">
                  {formatStamp(entry.predicted_at)} · {entry.freshness}
                </dd>
              </div>
              <div>
                <dt className="text-[11px] uppercase tracking-wide">Bookmaker odds</dt>
                <dd className="font-mono text-mf-ink">
                  {entry.bookmaker_odds
                    ? `${entry.bookmaker_odds.decimal_odds.toFixed(2)} (${entry.bookmaker_odds.bookmaker})`
                    : "Unavailable"}
                </dd>
              </div>
            </dl>
          </article>
        ))}
      </div>

      <p className="text-xs text-mf-muted">
        Model probabilities reflect calibrated outcome likelihoods against configured qualification
        thresholds, not betting value, edge, or profitability.
      </p>
    </div>
  );
}
