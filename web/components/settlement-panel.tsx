"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { parseSettlementPreview, parseSyncRun, parseSyncRuns, type SettlementPreview, type SettlementScope, type SyncEligibility, type SyncRun } from "@/lib/contracts";
import { countLabel, formatTime, SETTLEMENT_BLOCKER_LABELS } from "@/lib/sync-labels";

const POLL_MS = 1000;
const MAX_POLL_MS = 10 * 60_000;
const MAX_POLL_ERRORS = 5;

function isActiveRun(run: SyncRun | undefined): boolean {
  return Boolean(run && (run.status === "QUEUED" || run.status === "RUNNING"));
}

function isManualSettlementRun(run: SyncRun): boolean {
  return run.sync_type === "EXTERNAL_PREDICTION_SETTLEMENT" && run.parameters.pending_only !== true;
}

function scopeQuery(scope: SettlementScope): string {
  const params = new URLSearchParams();
  if (scope.from_date) params.set("from_date", scope.from_date);
  if (scope.date) params.set("date", scope.date);
  if (scope.source) params.set("source", scope.source);
  return params.toString();
}

async function readErrorMessage(response: Response, fallback: string): Promise<string> {
  try {
    const payload = (await response.json()) as { error?: unknown };
    if (typeof payload.error === "string" && payload.error.trim()) return payload.error;
  } catch {
    // Keep fallback when response is not JSON.
  }
  return fallback;
}

export function ExternalSettlementControl({
  day,
  source,
  onCompleted,
}: {
  day: string;
  source: string;
  onCompleted?: () => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <details
      className="mx-4 my-3 scroll-mt-16 rounded-sm border border-mf-high bg-mf-lowest"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary className="cursor-pointer px-3 py-2 text-mf-12 font-semibold text-mf-ink focus-visible:outline-2 focus-visible:outline-mf-secondary">
        Settle predictions
      </summary>
      {open && <SettlementOperation day={day} source={source} onCompleted={onCompleted} />}
    </details>
  );
}

function SettlementOperation({
  day,
  source,
  onCompleted,
}: {
  day: string;
  source: string;
  onCompleted?: () => void;
}) {
  const [run, setRun] = useState<SyncRun | undefined>(undefined);
  const [eligibility, setEligibility] = useState<SyncEligibility | undefined>(undefined);
  const [loading, setLoading] = useState(true);
  const [accessDenied, setAccessDenied] = useState(false);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | undefined>(undefined);
  const [statusReload, setStatusReload] = useState(0);
  const onCompletedRef = useRef(onCompleted);
  useEffect(() => {
    onCompletedRef.current = onCompleted;
  }, [onCompleted]);

  useEffect(() => {
    const controller = new AbortController();
    void (async () => {
      try {
        const response = await fetch("/admin/api/sync-runs?include_coverage=false", { signal: controller.signal });
        if (response.status === 403) {
          if (!controller.signal.aborted) setAccessDenied(true);
          return;
        }
        if (!response.ok) {
          const message = await readErrorMessage(response, `Could not load settlement status (${response.status}).`);
          if (!controller.signal.aborted) setStatusError(message);
          return;
        }
        const parsed = parseSyncRuns(await response.json());
        if (controller.signal.aborted) return;
        const latest = parsed.runs.find(
          (item) => item.sync_type === "EXTERNAL_PREDICTION_SETTLEMENT" && item.parameters.pending_only !== true,
        );
        setRun(latest);
        setEligibility(parsed.eligibility);
        setStatusError(null);
        setAccessDenied(false);
      } catch (cause) {
        if (controller.signal.aborted) return;
        setStatusError(cause instanceof Error ? cause.message : "Could not reach settlement service.");
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    })();
    return () => controller.abort();
  }, [statusReload]);

  const activeRunId = isActiveRun(run) ? run?.run_id : undefined;
  useEffect(() => {
    if (!activeRunId) return;
    let cancelled = false;
    let inFlight = false;
    let consecutiveErrors = 0;
    const deadline = Date.now() + MAX_POLL_MS;
    const controller = new AbortController();

    const stopWithError = (message: string) => {
      cancelled = true;
      window.clearInterval(timer);
      setRun((current) => (current && isActiveRun(current) ? undefined : current));
      setActionError(message);
    };

    const poll = async () => {
      if (cancelled || inFlight) return;
      if (Date.now() >= deadline) {
        stopWithError("Settlement is still running in the background. Re-open this panel or retry status to check progress.");
        return;
      }
      inFlight = true;
      try {
        const response = await fetch(`/admin/api/sync-runs/${encodeURIComponent(activeRunId)}`, {
          signal: controller.signal,
        });
        if (cancelled) return;
        if (!response.ok) {
          consecutiveErrors += 1;
          if (response.status === 403) {
            setAccessDenied(true);
            stopWithError("Administrative access denied while checking settlement progress.");
            return;
          }
          if (consecutiveErrors >= MAX_POLL_ERRORS) {
            stopWithError(await readErrorMessage(response, "Lost connection while checking settlement progress."));
          }
          return;
        }
        const next = parseSyncRun(await response.json());
        if (cancelled) return;
        consecutiveErrors = 0;
        setRun(next);
        if (!isActiveRun(next)) {
          window.clearInterval(timer);
          onCompletedRef.current?.();
        }
      } catch {
        if (cancelled || controller.signal.aborted) return;
        consecutiveErrors += 1;
        if (consecutiveErrors >= MAX_POLL_ERRORS) {
          stopWithError("Could not reach settlement service while checking progress.");
        }
      } finally {
        inFlight = false;
      }
    };
    const timer = window.setInterval(() => void poll(), POLL_MS);
    return () => {
      cancelled = true;
      controller.abort();
      window.clearInterval(timer);
    };
  }, [activeRunId]);

  const startSettle = useCallback(async (scope: SettlementScope) => {
    setActionError(undefined);
    try {
      const response = await fetch("/admin/api/sync/settle-external-predictions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(scope),
      });
      if (response.status === 403) {
        setAccessDenied(true);
        return;
      }
      if (response.status === 409) {
        const body = (await response.json().catch(() => ({}))) as {
          active_run?: unknown;
          active_run_id?: string;
          error?: string;
        };
        let conflictRun: SyncRun | null = null;
        if (body.active_run && typeof body.active_run === "object") {
          try {
            conflictRun = parseSyncRun(body.active_run);
          } catch {
            conflictRun = null;
          }
        }
        const conflictId = conflictRun?.run_id ?? body.active_run_id;
        if (conflictId && (!conflictRun || isManualSettlementRun(conflictRun))) {
          const existing = await fetch(`/admin/api/sync-runs/${encodeURIComponent(conflictId)}`);
          if (existing.ok) {
            const existingRun = parseSyncRun(await existing.json());
            if (isManualSettlementRun(existingRun)) {
              setRun(existingRun);
              if (!isActiveRun(existingRun)) {
                onCompletedRef.current?.();
              }
              return;
            }
          } else if (conflictRun && isManualSettlementRun(conflictRun)) {
            setRun(conflictRun);
            return;
          }
        }
        setActionError(body.error ?? "Another settlement or external sync job is already running.");
        return;
      }
      if (!response.ok) {
        setActionError(await readErrorMessage(response, `Could not start settlement (${response.status}).`));
        return;
      }
      const created = parseSyncRun(await response.json());
      setRun(created);
      if (!isActiveRun(created)) {
        onCompletedRef.current?.();
      }
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : "Could not reach settlement service.");
    }
  }, []);

  if (accessDenied) {
    return <p className="p-3 text-mf-12 text-mf-muted" role="status">Settlement controls require local administrative access.</p>;
  }
  if (loading) {
    return <p className="p-3 text-mf-12 text-mf-muted" role="status">Checking settlement status…</p>;
  }
  if (statusError) {
    return (
      <div className="flex items-center gap-3 p-3 text-mf-12 text-mf-error" role="alert">
        <span>{statusError}</span>
        <button type="button" className="underline" onClick={() => { setLoading(true); setStatusError(null); setStatusReload((n) => n + 1); }}>Retry status</button>
      </div>
    );
  }

  const op = eligibility?.operations.EXTERNAL_PREDICTION_SETTLEMENT;
  const disabledReason = op?.eligible === false ? (op.reason ?? "Settlement is currently unavailable.") : undefined;

  return (
    <SettlementPanel
      key={`${day}|${source}`}
      day={day}
      source={source}
      run={run}
      disabledReason={disabledReason}
      errorMessage={actionError}
      onSettle={startSettle}
    />
  );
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
  const previewKey = `${scopeKey}|${run?.run_id ?? ""}|${isActiveRun(run) ? "active" : (run?.status ?? "")}|${run?.finished_at ?? ""}`;
  const preview = loaded?.key === previewKey ? loaded.preview : undefined;
  const error = loaded?.key === previewKey ? loaded.error : undefined;

  useEffect(() => {
    if (invalidRange) return;
    const controller = new AbortController();
    const qs = scopeQuery(JSON.parse(scopeKey) as SettlementScope);
    const url = qs ? `/admin/api/external-settlement/preview?${qs}` : "/admin/api/external-settlement/preview";
    void fetch(url, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(await readErrorMessage(response, "Settlement counts are unavailable."));
        }
        const next = parseSettlementPreview(await response.json());
        if (!controller.signal.aborted) setLoaded({ key: previewKey, preview: next });
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) {
          setLoaded({
            key: previewKey,
            error: cause instanceof Error ? cause.message : "Settlement counts are unavailable.",
          });
        }
      });
    return () => controller.abort();
  }, [scopeKey, previewKey, invalidRange, retry]);

  const active = isActiveRun(run);
  const settle = async () => {
    if (starting || active) return;
    setStarting(true);
    try {
      await onSettle(scope);
    } finally {
      setStarting(false);
    }
  };

  const blocked = preview ? Object.entries(preview.blocked).sort(([, left], [, right]) => right - left) : [];

  return (
    <section className="coverage-panel border-t border-mf-high" aria-labelledby="settlement-title">
      <h2 id="settlement-title" className="sr-only">External prediction settlement</h2>
      <SettlementScopeControls
        fullHistory={fullHistory}
        selected={selected}
        disabled={Boolean(disabledReason) || invalidRange || !preview || starting || active}
        starting={starting}
        active={active}
        disabledReason={disabledReason}
        onFullHistoryChange={setFullHistory}
        onScopeChange={setScope}
        onSettle={() => void settle()}
      />
      {disabledReason && <p id="settlement-blocked" className="px-3 pb-2 text-mf-11 text-mf-muted">{disabledReason}</p>}
      {invalidRange && <p role="alert" className="px-3 pb-2 text-mf-11 text-mf-error">Enter a start date and an end date on or after it.</p>}
      {!invalidRange && !preview && !error && <p className="px-3 pb-2 text-mf-11 text-mf-muted" role="status">Loading settlement counts…</p>}
      {error && (
        <p role="alert" className="px-3 pb-2 text-mf-11 text-mf-error">
          {error} <button type="button" className="underline" onClick={() => setRetry((value) => value + 1)}>Retry counts</button>
        </p>
      )}
      {errorMessage && <p role="alert" className="px-3 pb-2 text-mf-11 text-mf-error">{errorMessage}</p>}
      {preview && (
        <dl className="grid-cols-2!" aria-label="Settlement counts for the selected scope">
          <Metric term="Predictions in scope" value={countLabel(preview.total)} />
          <Metric term="Ready to settle now" value={countLabel(preview.eligible)} />
          <Metric term="Settled" value={countLabel(preview.settled + preview.voided)} />
          <Metric term="Still pending" value={countLabel(preview.pending)} />
        </dl>
      )}
      <SettlementBlockedDetails blocked={blocked} />
      {run && <SettlementProgress run={run} />}
    </section>
  );
}

function SettlementScopeControls({
  fullHistory,
  selected,
  disabled,
  starting,
  active,
  disabledReason,
  onFullHistoryChange,
  onScopeChange,
  onSettle,
}: {
  fullHistory: boolean;
  selected: SettlementScope;
  disabled: boolean;
  starting: boolean;
  active: boolean;
  disabledReason?: string;
  onFullHistoryChange: (full: boolean) => void;
  onScopeChange: (scope: SettlementScope) => void;
  onSettle: () => void;
}) {
  return (
    <div className="sync-controls flex-wrap">
      <label>
        Scope
        <select value={fullHistory ? "full" : "range"} onChange={(event) => onFullHistoryChange(event.target.value === "full")}>
          <option value="range">Selected date range</option>
          <option value="full">Full history</option>
        </select>
      </label>
      {!fullHistory && (
        <>
          <label>
            From
            <input
              type="date"
              value={selected.from_date ?? ""}
              max={selected.date || undefined}
              onChange={(event) => onScopeChange({ ...selected, from_date: event.target.value || undefined })}
            />
          </label>
          <label>
            To
            <input
              type="date"
              value={selected.date ?? ""}
              min={selected.from_date || undefined}
              onChange={(event) => onScopeChange({ ...selected, date: event.target.value || undefined })}
            />
          </label>
        </>
      )}
      <label>
        Source code
        <input
          value={selected.source ?? ""}
          placeholder="All sources"
          onChange={(event) => onScopeChange({ ...selected, source: event.target.value.trim() || undefined })}
        />
      </label>
      <button
        type="button"
        className="min-h-9 rounded-sm bg-mf-primary px-4 font-extrabold text-mf-on-primary transition-colors hover:bg-mf-primary-fixed disabled:opacity-40"
        disabled={disabled}
        aria-busy={starting || active}
        aria-describedby={disabledReason ? "settlement-blocked" : undefined}
        onClick={onSettle}
      >
        {starting ? "Starting…" : active ? "Settling…" : "Settle Predictions"}
      </button>
    </div>
  );
}

function SettlementBlockedDetails({ blocked }: { blocked: Array<[string, number]> }) {
  if (blocked.length === 0) return null;
  return (
    <details className="px-3 py-2 text-mf-11 text-mf-muted">
      <summary className="cursor-pointer font-semibold text-mf-ink">Why predictions are pending ({blocked.length})</summary>
      <ul className="mt-2 grid gap-1 text-mf-11">
        {blocked.map(([reason, count]) => (
          <li key={reason}>{SETTLEMENT_BLOCKER_LABELS[reason] ?? reason}: {count.toLocaleString("en-GB")}</li>
        ))}
      </ul>
    </details>
  );
}

const SETTLEMENT_STATE_LABELS: Record<SyncRun["status"], string> = {
  QUEUED: "Settling",
  RUNNING: "Settling",
  SUCCEEDED: "Settlement completed",
  CANCELLED: "Settlement stopped",
  FAILED: "Settlement finished with errors",
};

function parseSettlementStats(run: SyncRun) {
  const settlement = run.summary.settlement && typeof run.summary.settlement === "object"
    ? (run.summary.settlement as Record<string, unknown>)
    : {};
  const counts = settlement.counts && typeof settlement.counts === "object"
    ? (settlement.counts as Record<string, number>)
    : {};
  const examined = typeof settlement.examined === "number" ? settlement.examined : null;
  const total = typeof settlement.total === "number" ? settlement.total : null;
  const changed = (counts.NEWLY_SETTLED ?? 0) + (counts.NEWLY_VOIDED ?? 0);
  const unchanged = (counts.ALREADY_SETTLED ?? 0) + (counts.ALREADY_VOIDED ?? 0);
  const corrected = counts.CORRECTED ?? 0;
  const failed = counts.FAILED ?? 0;
  const unresolved = examined === null ? 0 : Math.max(0, examined - changed - unchanged - corrected - failed);
  return { examined, total, changed, unchanged, corrected, failed, unresolved };
}

function SettlementProgress({ run }: { run: SyncRun }) {
  const { examined, total, changed, unchanged, corrected, failed, unresolved } = parseSettlementStats(run);
  const state = SETTLEMENT_STATE_LABELS[run.status];
  const toneClass = run.status === "FAILED" || failed > 0 ? "text-mf-error" : run.status === "SUCCEEDED" ? "text-mf-primary" : "text-mf-ink";
  return (
    <p className={`px-3 pb-3 text-mf-11 ${toneClass}`} role="status" aria-live="polite">
      {state}
      {examined !== null && total !== null ? ` · ${examined.toLocaleString("en-GB")} of ${total.toLocaleString("en-GB")} checked` : ""}
      {typeof run.summary.current_phase === "string" && examined === null ? ` · ${run.summary.current_phase}` : ""}
      {examined !== null
        ? ` · ${countLabel(changed)} newly settled · ${countLabel(unchanged)} unchanged · ${countLabel(corrected)} corrected · ${countLabel(unresolved)} unresolved · ${countLabel(failed)} failed`
        : ""}
      {run.finished_at ? ` · ${formatTime(run.finished_at)}` : ""}
      {run.error_message ? ` · ${run.error_message}` : ""}
    </p>
  );
}

function Metric({ term, value }: { term: string; value: string }) {
  return (
    <div>
      <dt>{term}</dt>
      <dd>{value}</dd>
    </div>
  );
}
