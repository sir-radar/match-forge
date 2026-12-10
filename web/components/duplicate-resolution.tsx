"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Icon } from "@/components/icon";
import { CLEAN_SUCCESS_EXPIRE_MS, OperationFeedbackNotice, type FeedbackTone } from "@/components/operation-feedback";
import { useDuplicateSelection } from "@/components/fixture-duplicates";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import { explainReason } from "@/lib/fixture-duplicates";
import {
  type DuplicateResolution, duplicateResolution, duplicateResolutionFinished,
  duplicateResolutionMessage, startDuplicateResolution,
} from "@/lib/duplicate-resolution";

const POLL_MS = 1000;
const WATCH_MS = 10 * 60_000;
// The run of each day survives navigation and reloads, so a return rejoins it.
const STORAGE_KEY = "mf-duplicate-resolution";

type WatchState =
  | { kind: "starting" }
  | { kind: "watching"; run: DuplicateResolution }
  | { kind: "finished"; run: DuplicateResolution }
  | { kind: "watch_timeout"; run: DuplicateResolution }
  | { kind: "error"; message: string; seq: number };

type Watch = { date: string; state: WatchState };

export type DuplicateResolutionControl = {
  date: string;
  running: boolean;
  message: string;
  feedbackKey: string | null;
  tone: FeedbackTone;
  autoExpireMs?: number;
  watch: Watch | null;
  start: () => void;
};

function stored(date: string): string | null {
  try { return (JSON.parse(window.sessionStorage.getItem(STORAGE_KEY) ?? "{}") as Record<string, string>)[date] ?? null; } catch { return null; }
}

function remember(date: string, runId: string) {
  try {
    const runs = JSON.parse(window.sessionStorage.getItem(STORAGE_KEY) ?? "{}") as Record<string, string>;
    window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify({ ...runs, [date]: runId }));
  } catch { /* Storage is optional. */ }
}

function forget(date: string) {
  try {
    const runs = JSON.parse(window.sessionStorage.getItem(STORAGE_KEY) ?? "{}") as Record<string, string>;
    delete runs[date];
    window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(runs));
  } catch { /* Storage is optional. */ }
}

// Resolves every safely identifiable duplicate of the selected matchday in one click
// using the authenticated Admin session. Corrected fixtures arrive through the
// fixture-day events; when the run ends the page reloads the day.
export function useDuplicateResolution(date: string, onFinished: (dates: string[]) => void): DuplicateResolutionControl {
  const [watch, setWatch] = useState<Watch | null>(null);
  const errorSeq = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const finished = useRef(onFinished);
  useEffect(() => { finished.current = onFinished; }, [onFinished]);

  const follow = useCallback((begin: (signal: AbortSignal) => Promise<DuplicateResolution>, rejoin = false) => {
    controller.current?.abort();
    const current = new AbortController();
    controller.current = current;
    const update = (state: WatchState) => { if (!current.signal.aborted) setWatch({ date, state }); };
    if (!rejoin) update({ kind: "starting" });
    void (async () => {
      try {
        let run = await begin(current.signal);
        if (duplicateResolutionFinished(run)) {
          forget(date);
          if (rejoin) {
            if (!current.signal.aborted) setWatch(null);
            return;
          }
          update({ kind: "finished", run });
          if (!current.signal.aborted) finished.current(run.result?.affected_dates ?? [date]);
          return;
        }
        remember(date, run.run_id);
        update({ kind: "watching", run });
        const deadline = Date.now() + WATCH_MS;
        while (!duplicateResolutionFinished(run) && Date.now() < deadline && !current.signal.aborted) {
          await wait(POLL_MS, current.signal);
          if (current.signal.aborted) return;
          run = await duplicateResolution(run.run_id, current.signal);
          if (duplicateResolutionFinished(run)) {
            forget(date);
            update({ kind: "finished", run });
            if (!current.signal.aborted) finished.current(run.result?.affected_dates ?? [date]);
            return;
          }
          update({ kind: "watching", run });
        }
        if (!current.signal.aborted && !duplicateResolutionFinished(run)) {
          update({ kind: "watch_timeout", run });
        }
      } catch (error) {
        if (current.signal.aborted) return;
        errorSeq.current += 1;
        update({ kind: "error", message: error instanceof Error ? error.message : "Duplicate resolution failed.", seq: errorSeq.current });
      }
    })();
  }, [date]);

  useEffect(() => {
    // Rejoin this day's active run after navigation, reload or reconnection.
    const runId = stored(date);
    let cancelled = false;
    queueMicrotask(() => {
      if (cancelled) return;
      if (runId) follow((signal) => duplicateResolution(runId, signal), true);
      else setWatch(null);
    });
    return () => {
      cancelled = true;
      controller.current?.abort();
    };
  }, [date, follow]);

  const start = useCallback(() => follow((signal) => startDuplicateResolution(date, signal)), [date, follow]);
  const shown = watch?.date === date ? watch : null;
  const state = shown?.state ?? null;
  const running = state !== null && (state.kind === "starting" || state.kind === "watching");
  const message = state === null ? ""
    : state.kind === "starting" ? "Resolving duplicates…"
    : state.kind === "error" ? state.message
    : state.kind === "watch_timeout" ? "Duplicate resolution is still running in the background. Click Resolve Duplicates to check progress."
    : duplicateResolutionMessage(state.run);
  const feedbackKey = state === null ? null
    : state.kind === "starting" ? `duplicate-resolution:${date}:starting`
    : state.kind === "error" ? `duplicate-resolution:${date}:error:${state.seq}`
    : state.kind === "watch_timeout" ? `duplicate-resolution:${state.run.run_id}:timeout`
    : `duplicate-resolution:${state.run.run_id}:${state.run.status}:${state.run.result?.resolved ?? 0}`;
  const isError = state?.kind === "error" || (state?.kind === "finished" && state.run.status !== "SUCCEEDED");
  const hasRemaining = state?.kind === "finished" && Boolean(state.run.result?.remaining.length || state.run.result?.cluster_errors.length);
  const tone: FeedbackTone = isError ? "error" : state?.kind === "finished" ? (hasRemaining ? "warning" : "success") : "info";
  const autoExpireMs = state?.kind === "finished" && state.run.status === "SUCCEEDED" && !hasRemaining ? CLEAN_SUCCESS_EXPIRE_MS : undefined;
  return { date, running, message, feedbackKey, tone, autoExpireMs, watch: shown, start };
}

export function DuplicateResolutionButton({ control }: { control: DuplicateResolutionControl }) {
  const label = "Resolve every safely identifiable duplicate on this day";
  return <button type="button" className="score-refresh" aria-label={label} title={label} disabled={control.running} aria-busy={control.running} onClick={control.start} data-testid="resolve-duplicates">
    <Icon name="refresh" className={control.running ? "spinning" : ""} /><span>Resolve Duplicates</span>
  </button>;
}

const when = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: DISPLAY_TIME_ZONE });

// What the run changed and every conflict it left, each one ready for Mark as Duplicate.
export function DuplicateResolutionStatus({ control }: { control: DuplicateResolutionControl }) {
  const selection = useDuplicateSelection();
  const watch = control.watch;
  if (!watch) return null;
  const run = watch.state.kind === "watching" || watch.state.kind === "finished" || watch.state.kind === "watch_timeout" ? watch.state.run : null;
  const remaining = run?.result?.remaining ?? [];
  return (
    <OperationFeedbackNotice
      operationKey={control.feedbackKey}
      tone={control.tone}
      autoExpireMs={control.autoExpireMs}
      className="score-refresh-status"
      testId="duplicate-resolution-status"
    >
      <p>{control.message}</p>
      {remaining.length > 0 && <details open={remaining.length <= 5}>
        <summary>{remaining.length} {remaining.length === 1 ? "conflict" : "conflicts"} left: {remaining.filter((c) => c.disposition === "OWNER_DECISION").length} need your decision, the rest await evidence and are rechecked automatically</summary>
        <ul className="text-xs">
          {remaining.map((conflict) => <li key={conflict.fixture_ids.join(",")} className="my-1">
            <strong>{conflict.disposition === "OWNER_DECISION" ? "Needs your decision" : "Awaiting evidence"}: </strong>
            {conflict.fixtures.map((f) => `${f.home} vs ${f.away} · ${f.competition} · ${when.format(new Date(f.kickoff_at))}`).join("  |  ")}
            <div className="mf-muted">{[conflict.refusal && !conflict.blockers.length ? conflict.refusal : null, ...conflict.blockers].filter(Boolean).map((code) => explainReason(String(code))).join("; ")}</div>
            <button type="button" className="mark-duplicate" onClick={() => {
              selection.replace(conflict.fixtures.map((f) => ({ id: f.fixture_id, label: `${f.home} vs ${f.away}`, kickoff_at: f.kickoff_at, competition: f.competition })));
              selection.setOpen(true);
            }}>Review in Mark as Duplicate</button>
          </li>)}
        </ul>
      </details>}
    </OperationFeedbackNotice>
  );
}

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = window.setTimeout(resolve, ms);
    signal.addEventListener("abort", () => { window.clearTimeout(timer); resolve(); }, { once: true });
  });
}
