"use client";

import type { GroundedInsight, UnavailableMetric } from "@/lib/contracts";

type ActionableInsightsProps = {
  insights: GroundedInsight[];
  unavailableMetrics: UnavailableMetric[];
  onSelectLeague: (competitionId: string) => void;
};

const SEVERITY_STYLE: Record<GroundedInsight["severity"], string> = {
  positive: "border-l-[var(--primary)] bg-[rgb(78_222_163/.06)]",
  warning: "border-l-[var(--warning)] bg-[rgb(244_200_90/.06)]",
  info: "border-l-[var(--secondary)] bg-[rgb(123_208_255/.06)]",
  neutral: "border-l-[var(--outline)] bg-[var(--lowest)]",
};

export function ActionableInsights({ insights, unavailableMetrics, onSelectLeague }: ActionableInsightsProps) {
  return (
    <section aria-labelledby="insights-heading" className="grid grid-cols-1 gap-3 lg:grid-cols-3">
      <div className="rounded-xs border border-[var(--high)] bg-[var(--low)] p-4 lg:col-span-2">
        <header className="border-b border-[var(--high)] pb-2.5">
          <span className="font-mono text-[10px] text-[var(--primary)] uppercase">Actionable Intelligence</span>
          <h2 id="insights-heading" className="text-base font-semibold text-[var(--ink)]">
            Grounded Findings &amp; Signals
          </h2>
        </header>

        {insights.length === 0 ? (
          <p className="mt-3 text-xs text-[var(--muted)]">
            No significant performance anomalies, sample warnings, or coverage alerts detected for this horizon.
          </p>
        ) : (
          <div className="mt-3 grid grid-cols-1 gap-2 md:grid-cols-2">
            {insights.map((insight) => (
              <article
                key={insight.id}
                className={`flex flex-col justify-between rounded-xs border border-[var(--high)] border-l-3 p-3 ${SEVERITY_STYLE[insight.severity]}`}
              >
                <div>
                  <span className="font-mono text-[9px] tracking-wider text-[var(--outline)] uppercase">
                    {insight.category}
                  </span>
                  <h3 className="mt-0.5 text-sm font-semibold text-[var(--ink)]">{insight.title}</h3>
                  <p className="mt-1 text-xs text-[var(--muted)]">{insight.detail}</p>
                </div>
                <div className="mt-2.5 flex items-end justify-between gap-2 border-t border-[var(--high)]/60 pt-2">
                  <span className="font-mono text-[9px] text-[var(--outline)]">{insight.metric_explanation}</span>
                  {insight.competition_id && (
                    <button
                      type="button"
                      onClick={() => onSelectLeague(insight.competition_id!)}
                      className="shrink-0 font-mono text-[10px] text-[var(--primary)] hover:underline"
                    >
                      Inspect →
                    </button>
                  )}
                </div>
              </article>
            ))}
          </div>
        )}

        <p className="mt-3 border-t border-[var(--high)] pt-2.5 font-mono text-[10px] text-[var(--outline)]">
          Historical performance measures past pre-kickoff forecasts against settled regulation-90 results. It does not guarantee future accuracy or betting profitability.
        </p>
      </div>

      <div className="rounded-xs border border-[var(--high)] bg-[var(--low)] p-4" role="region" aria-label="Unavailable metrics disclosure">
        <header className="border-b border-[var(--high)] pb-2.5">
          <span className="font-mono text-[10px] text-[var(--outline)] uppercase">Data Transparency</span>
          <h3 className="text-base font-semibold text-[var(--ink)]">Unavailable Metrics</h3>
        </header>
        <ul className="mt-3 space-y-2.5">
          {unavailableMetrics.map((item) => (
            <li key={item.key} className="rounded-xs border border-[var(--high)] bg-[var(--lowest)] p-2.5">
              <div className="flex items-center justify-between gap-2">
                <strong className="text-xs font-semibold text-[var(--ink)]">{item.label}</strong>
                <span className="rounded-xs bg-[var(--high)] px-1.5 py-0.5 font-mono text-[9px] text-[var(--outline)] uppercase">
                  Unavailable
                </span>
              </div>
              <p className="mt-1 text-[11px] text-[var(--muted)]">{item.reason}</p>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
