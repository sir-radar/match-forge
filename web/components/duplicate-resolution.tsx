"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Icon } from "@/components/icon";
import { OwnerUnlock, useDuplicateSelection } from "@/components/fixture-duplicates";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import { explainReason } from "@/lib/fixture-duplicates";
import {
  type DuplicateResolution, DuplicateResolutionError, duplicateResolution, duplicateResolutionFinished,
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
  | { kind: "needs_owner" }
  | { kind: "error"; message: string };

type Watch = { date: string; state: WatchState };

export type DuplicateResolutionControl = {
  date: string; running: boolean; message: string; watch: Watch | null;
  start: () => void; unlocked: () => void;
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

// Resolves every safely identifiable duplicate of the selected matchday. Corrected
// fixtures arrive through the fixture-day events; when the run ends the page reloads
// the day (and any day a kickoff correction moved a fixture to or from).
export function useDuplicateResolution(date: string, onFinished: (dates: string[]) => void): DuplicateResolutionControl {
  const [watch, setWatch] = useState<Watch | null>(null);
  const controller = useRef<AbortController | null>(null);
  const finished = useRef(onFinished);
  useEffect(() => { finished.current = onFinished; }, [onFinished]);

  const follow = useCallback((begin: (signal: AbortSignal) => Promise<DuplicateResolution>) => {
    controller.current?.abort();
    const current = new AbortController();
    controller.current = current;
    const update = (state: WatchState) => { if (!current.signal.aborted) setWatch({ date, state }); };
    update({ kind: "starting" });
    void (async () => {
      try {
        let run = await begin(current.signal);
        remember(date, run.run_id);
        if (duplicateResolutionFinished(run)) {
          update({ kind: "finished", run });
          if (!current.signal.aborted) finished.current(run.result?.affected_dates ?? [date]);
          return;
        }
        update({ kind: "watching", run });
        const deadline = Date.now() + WATCH_MS;
        while (!duplicateResolutionFinished(run) && Date.now() < deadline && !current.signal.aborted) {
          await wait(POLL_MS, current.signal);
          if (current.signal.aborted) return;
          run = await duplicateResolution(run.run_id, current.signal);
          if (duplicateResolutionFinished(run)) {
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
        const owner = error instanceof DuplicateResolutionError && error.code === "owner_approval_required";
        update(owner
          ? { kind: "needs_owner" }
          : { kind: "error", message: error instanceof Error ? error.message : "Duplicate resolution failed." });
      }
    })();
  }, [date]);

  useEffect(() => {
    // Rejoin this day's run after navigation, reload or reconnection.
    const runId = stored(date);
    let cancelled = false;
    queueMicrotask(() => {
      if (cancelled) return;
      if (runId) follow((signal) => duplicateResolution(runId, signal));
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
    : state.kind === "needs_owner" ? "Unlock owner actions to resolve duplicates."
    : state.kind === "error" ? state.message
    : state.kind === "watch_timeout" ? "Duplicate resolution is still running in the background. Click Resolve Duplicates to check progress."
    : duplicateResolutionMessage(state.run);
  return { date, running, message, watch: shown, start, unlocked: start };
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
  return <div className="score-refresh-status" data-testid="duplicate-resolution-status">
    <p role="status" aria-live="polite">{control.message}</p>
    {watch.state.kind === "needs_owner" && <OwnerUnlock onUnlocked={control.unlocked} />}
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
  </div>;
}

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = window.setTimeout(resolve, ms);
    signal.addEventListener("abort", () => { window.clearTimeout(timer); resolve(); }, { once: true });
  });
}
