"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "@/lib/api";
import type { SettlementPreview, SettlementScope, SyncRun } from "@/lib/contracts";
import { countLabel, formatTime, SETTLEMENT_BLOCKER_LABELS } from "@/lib/sync-labels";

// Manual external prediction settlement: choose a prediction-date range and an
// optional source, review stored counts, then settle with one action. The job
// runs the same backend evaluator as automatic settlement; this panel only
// reports what the backend recorded.

type Props = {
  run?: SyncRun;
  disabledReason?: string;
  onSettle: (scope: SettlementScope) => Promise<void>;
  revision: number;
  /** Reports the all-dates counts so the dashboard can list waiting predictions. */
  onPreview?: (preview: SettlementPreview) => void;
  /** Server-rendered all-dates counts; the first load is skipped when present. */
  initialPreview?: SettlementPreview;
};

export function SettlementPanel({ run, disabledReason, onSettle, revision, onPreview, initialPreview }: Props) {
  const [scope, setScope] = useState<SettlementScope>({});
  const [preview, setPreview] = useState<SettlementPreview | null>(initialPreview ?? null);
  const serverRendered = useRef(initialPreview !== undefined);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const invalidRange = Boolean(scope.from_date && scope.date && scope.from_date > scope.date);
  const scopeKey = JSON.stringify(scope);
  const reported = useRef(onPreview);
  useEffect(() => { reported.current = onPreview; });

  const load = useCallback(async (signal: AbortSignal) => {
    try {
      const requested = JSON.parse(scopeKey) as SettlementScope;
      const next = await api.settlementPreview(requested, signal);
      setPreview(next); setError(null);
      if (!requested.from_date && !requested.date && !requested.source) reported.current?.(next);
    } catch (cause) {
      if (signal.aborted) return;
      setPreview(null);
      setError(cause instanceof ApiError ? cause.message : "Settlement counts are unavailable.");
    }
  }, [scopeKey]);
  // Counts reload when the scope changes or a settlement run reports progress.
  useEffect(() => {
    if (invalidRange) return;
    if (serverRendered.current && initialPreview) {
      serverRendered.current = false;
      reported.current?.(initialPreview);
      return;
    }
    const controller = new AbortController();
    queueMicrotask(() => { void load(controller.signal); });
    return () => controller.abort();
  }, [load, invalidRange, revision, initialPreview]);

  const active = run && (run.status === "QUEUED" || run.status === "RUNNING");
  const settle = async () => {
    setStarting(true);
    try { await onSettle(scope); } finally { setStarting(false); }
  };
  const blocked = preview ? Object.entries(preview.blocked).sort(([, left], [, right]) => right - left) : [];
  return <section className="coverage-panel" aria-labelledby="settlement-title">
    <header><div><small>External predictions</small><h2 id="settlement-title">Settle predictions</h2></div></header>
    <div className="sync-controls flex-wrap">
      <label>From<input type="date" value={scope.from_date ?? ""} max={scope.date || undefined} onChange={(event) => setScope({ ...scope, from_date: event.target.value || undefined })} /></label>
      <label>To<input type="date" value={scope.date ?? ""} min={scope.from_date || undefined} onChange={(event) => setScope({ ...scope, date: event.target.value || undefined })} /></label>
      <label>Source code<input value={scope.source ?? ""} placeholder="All sources" pattern="[a-z][a-z0-9_]*" onChange={(event) => setScope({ ...scope, source: event.target.value.trim() || undefined })} /></label>
      <button type="button" className="min-h-9 bg-[var(--primary)] px-4 font-extrabold text-[#003824] disabled:opacity-40"
        disabled={Boolean(disabledReason) || invalidRange || starting || active}
        aria-describedby={disabledReason ? "settlement-blocked" : undefined} onClick={() => void settle()}>
        {starting ? "Starting…" : active ? "Settling…" : "Settle Predictions"}
      </button>
    </div>
    {disabledReason && <p id="settlement-blocked" className="px-3 pb-2 text-sm">{disabledReason}</p>}
    {invalidRange && <p role="alert" className="px-3 pb-2 text-sm">The start date must not be after the end date.</p>}
    {error && <p role="alert" className="px-3 pb-2 text-sm">{error}</p>}
    {preview && <dl className="grid-cols-2!" aria-label="Settlement counts for the selected scope">
      <Metric term="Predictions in scope" value={countLabel(preview.total)} />
      <Metric term="Ready to settle now" value={countLabel(preview.eligible)} />
      <Metric term="Settled" value={countLabel(preview.settled + preview.voided)} />
      <Metric term="Still pending" value={countLabel(preview.pending)} />
    </dl>}
    {blocked.length > 0 && <details className="px-3 py-2"><summary>Why predictions are pending</summary>
      <ul className="mt-2 grid gap-1 text-sm">{blocked.map(([reason, count]) => <li key={reason}>{SETTLEMENT_BLOCKER_LABELS[reason] ?? reason}: {count.toLocaleString("en-GB")}</li>)}</ul>
    </details>}
    {run && <SettlementProgress run={run} />}
  </section>;
}

function SettlementProgress({ run }: { run: SyncRun }) {
  const settlement = run.summary.settlement && typeof run.summary.settlement === "object" ? run.summary.settlement as Record<string, unknown> : {};
  const counts = settlement.counts && typeof settlement.counts === "object" ? settlement.counts as Record<string, number> : {};
  const examined = typeof settlement.examined === "number" ? settlement.examined : null;
  const total = typeof settlement.total === "number" ? settlement.total : null;
  const changed = (counts.NEWLY_SETTLED ?? 0) + (counts.NEWLY_VOIDED ?? 0);
  const state = run.status === "QUEUED" || run.status === "RUNNING" ? "Settling"
    : run.status === "SUCCEEDED" ? "Settlement completed" : run.status === "CANCELLED" ? "Settlement stopped" : "Settlement finished with errors";
  return <p className="px-3 pb-3 text-sm" role="status" aria-live="polite">
    {state}{examined !== null && total !== null ? ` · ${examined.toLocaleString("en-GB")} of ${total.toLocaleString("en-GB")} checked` : ""}
    {run.status === "SUCCEEDED" ? ` · ${changed.toLocaleString("en-GB")} newly settled` : ""}
    {run.finished_at ? ` · ${formatTime(run.finished_at)}` : ""}
    {run.error_message ? ` · ${run.error_message}` : ""}
  </p>;
}

function Metric({ term, value }: { term: string; value: string }) { return <div><dt>{term}</dt><dd>{value}</dd></div>; }
