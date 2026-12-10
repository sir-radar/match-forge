"use client";

import { useEffect, useState } from "react";
import { useSyncAdminState } from "@/hooks/use-sync-admin";
import { api, ApiError } from "@/lib/api";
import type { SettlementPreview, SettlementScope, SyncRun } from "@/lib/contracts";
import { countLabel, formatTime, SETTLEMENT_BLOCKER_LABELS } from "@/lib/sync-labels";

// Manual external prediction settlement: choose a prediction-date range and an
// optional source, review stored counts, then settle with one action. The job
// runs the same backend evaluator as automatic settlement; this panel only
// reports what the backend recorded.

export function ExternalSettlementControl({ day, source }: { day: string; source: string }) {
  const [open, setOpen] = useState(false);
  return <details className="mx-4 my-3 scroll-mt-16 rounded border border-mf-bright" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer px-3 py-2 font-semibold focus-visible:outline-2 focus-visible:outline-mf-secondary">Settle predictions</summary>
    {open && <SettlementOperation day={day} source={source} />}
  </details>;
}

function SettlementOperation({ day, source }: { day: string; source: string }) {
  const state = useSyncAdminState(day, undefined, false);
  const run = state.runs.find((item) => item.sync_type === "EXTERNAL_PREDICTION_SETTLEMENT" && item.parameters.pending_only !== true);
  if (state.accessDenied) return <p className="p-3" role="status">Settlement controls require local administrative access.</p>;
  if (state.loading) return <p className="p-3" role="status">Checking settlement status…</p>;
  if (state.error) return <div className="p-3" role="alert">{state.error} <button type="button" onClick={() => void state.reload()}>Retry status</button></div>;
  return <SettlementPanel day={day} source={source} run={run}
    disabledReason={state.blockedReason("EXTERNAL_PREDICTION_SETTLEMENT")}
    errorMessage={state.actionErrors.EXTERNAL_PREDICTION_SETTLEMENT} onSettle={state.settle} />;
}

type Props = {
  day: string;
  source: string;
  run?: SyncRun;
  disabledReason?: string;
  errorMessage?: string;
  onSettle: (scope: SettlementScope) => Promise<void>;
};

function SettlementPanel({ day, source, run, disabledReason, errorMessage, onSettle }: Props) {
  const [fullHistory, setFullHistory] = useState(false);
  const [selected, setScope] = useState<SettlementScope>({ from_date: day, date: day, source: source || undefined });
  const [loaded, setLoaded] = useState<{ key: string; preview?: SettlementPreview; error?: string }>();
  const [starting, setStarting] = useState(false);
  const [retry, setRetry] = useState(0);
  const scope = fullHistory ? { source: selected.source } : selected;
  const invalidRange = !fullHistory && (!selected.from_date || !selected.date || selected.from_date > selected.date);
  const scopeKey = JSON.stringify(scope);
  const previewKey = scopeKey + (run?.finished_at ?? "");
  const preview = loaded?.key === previewKey ? loaded.preview : undefined;
  const error = loaded?.key === previewKey ? loaded.error : undefined;
  useEffect(() => {
    if (invalidRange) return;
    const controller = new AbortController();
    void api.settlementPreview(JSON.parse(scopeKey) as SettlementScope, controller.signal).then((next) => {
      if (!controller.signal.aborted) setLoaded({ key: previewKey, preview: next });
    }).catch((cause: unknown) => {
      if (!controller.signal.aborted) setLoaded({ key: previewKey, error: cause instanceof ApiError ? cause.message : "Settlement counts are unavailable." });
    });
    return () => controller.abort();
  }, [scopeKey, previewKey, invalidRange, retry]);

  const active = run && (run.status === "QUEUED" || run.status === "RUNNING");
  const settle = async () => {
    setStarting(true);
    try { await onSettle(scope); } finally { setStarting(false); }
  };
  const blocked = preview ? Object.entries(preview.blocked).sort(([, left], [, right]) => right - left) : [];
  return <section className="coverage-panel" aria-labelledby="settlement-title">
    <h2 id="settlement-title" className="sr-only">External prediction settlement</h2>
    <div className="sync-controls flex-wrap">
      <label>Scope<select value={fullHistory ? "full" : "range"} onChange={(event) => setFullHistory(event.target.value === "full")}>
        <option value="range">Selected date range</option><option value="full">Full history</option>
      </select></label>
      {!fullHistory && <>
        <label>From<input type="date" value={selected.from_date ?? ""} max={selected.date || undefined} onChange={(event) => setScope({ ...selected, from_date: event.target.value || undefined })} /></label>
        <label>To<input type="date" value={selected.date ?? ""} min={selected.from_date || undefined} onChange={(event) => setScope({ ...selected, date: event.target.value || undefined })} /></label>
      </>}
      <label>Source code<input value={selected.source ?? ""} placeholder="All sources" onChange={(event) => setScope({ ...selected, source: event.target.value.trim() || undefined })} /></label>
      <button type="button" className="min-h-9 bg-mf-primary px-4 font-extrabold text-mf-on-primary disabled:opacity-40"
        disabled={Boolean(disabledReason) || invalidRange || !preview || starting || active}
        aria-describedby={disabledReason ? "settlement-blocked" : undefined} onClick={() => void settle()}>
        {starting ? "Starting…" : active ? "Settling…" : "Settle Predictions"}
      </button>
    </div>
    {disabledReason && <p id="settlement-blocked" className="px-3 pb-2 text-sm">{disabledReason}</p>}
    {invalidRange && <p role="alert" className="px-3 pb-2 text-sm">Enter a start date and an end date on or after it.</p>}
    {!invalidRange && !preview && !error && <p className="px-3 pb-2 text-sm" role="status">Loading settlement counts…</p>}
    {error && <p role="alert" className="px-3 pb-2 text-sm">{error} <button type="button" onClick={() => setRetry((value) => value + 1)}>Retry counts</button></p>}
    {errorMessage && <p role="alert" className="px-3 pb-2 text-sm">{errorMessage}</p>}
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
  const unchanged = (counts.ALREADY_SETTLED ?? 0) + (counts.ALREADY_VOIDED ?? 0);
  const corrected = counts.CORRECTED ?? 0;
  const failed = counts.FAILED ?? 0;
  const unresolved = examined === null ? 0 : examined - changed - unchanged - corrected - failed;
  const state = run.status === "QUEUED" || run.status === "RUNNING" ? "Settling"
    : run.status === "SUCCEEDED" ? "Settlement completed" : run.status === "CANCELLED" ? "Settlement stopped" : "Settlement finished with errors";
  return <p className="px-3 pb-3 text-sm" role="status" aria-live="polite">
    {state}{examined !== null && total !== null ? ` · ${examined.toLocaleString("en-GB")} of ${total.toLocaleString("en-GB")} checked` : ""}
    {typeof run.summary.current_phase === "string" && examined === null ? ` · ${run.summary.current_phase}` : ""}
    {examined !== null ? ` · ${countLabel(changed)} newly settled · ${countLabel(unchanged)} unchanged · ${countLabel(corrected)} corrected · ${countLabel(unresolved)} unresolved · ${countLabel(failed)} failed` : ""}
    {run.finished_at ? ` · ${formatTime(run.finished_at)}` : ""}
    {run.error_message ? ` · ${run.error_message}` : ""}
  </p>;
}

function Metric({ term, value }: { term: string; value: string }) { return <div><dt>{term}</dt><dd>{value}</dd></div>; }
