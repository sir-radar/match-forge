"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { forgetRun, rememberRun, storedRun } from "@/lib/persisted-run";
import { waitForPoll } from "@/lib/poll-wait";

type Run = { run_id: string; status: string; result?: { affected_dates: string[] } };

export type MatchdayWatchState<T extends Run> =
  | { kind: "starting" }
  | { kind: "watching"; run: T }
  | { kind: "finished"; run: T }
  | { kind: "watch_timeout"; run: T }
  | { kind: "error"; message: string; seq: number };

export type MatchdayWatch<T extends Run> = { date: string; state: MatchdayWatchState<T> };

type Actions<T extends Run> = {
  storageKey: string;
  pollMs: number;
  watchMs: number;
  errorMessage: string;
  start: (date: string, signal: AbortSignal) => Promise<T>;
  poll: (runId: string, signal: AbortSignal) => Promise<T>;
  isFinished: (run: T) => boolean;
};

type Update<T extends Run> = (state: MatchdayWatchState<T> | null) => void;

function finish<T extends Run>(date: string, run: T, actions: Actions<T>, signal: AbortSignal, update: Update<T>, onFinished: (dates: string[]) => void) {
  forgetRun(actions.storageKey, date);
  update({ kind: "finished", run });
  if (!signal.aborted) onFinished(run.result?.affected_dates ?? [date]);
}

async function pollUntilFinished<T extends Run>(date: string, run: T, actions: Actions<T>, signal: AbortSignal, update: Update<T>, onFinished: (dates: string[]) => void) {
  const deadline = Date.now() + actions.watchMs;
  while (!actions.isFinished(run) && Date.now() < deadline && !signal.aborted) {
    await waitForPoll(actions.pollMs, signal);
    if (signal.aborted) return;
    run = await actions.poll(run.run_id, signal);
    if (actions.isFinished(run)) {
      finish(date, run, actions, signal, update, onFinished);
      return;
    }
    update({ kind: "watching", run });
  }
  if (!signal.aborted && !actions.isFinished(run)) update({ kind: "watch_timeout", run });
}

async function followRun<T extends Run>(date: string, begin: (signal: AbortSignal) => Promise<T>, actions: Actions<T>, signal: AbortSignal, update: Update<T>, onFinished: (dates: string[]) => void, rejoin: boolean) {
  const run = await begin(signal);
  if (actions.isFinished(run)) {
    if (rejoin) {
      forgetRun(actions.storageKey, date);
      update(null);
    } else {
      finish(date, run, actions, signal, update, onFinished);
    }
    return;
  }
  rememberRun(actions.storageKey, date, run.run_id);
  update({ kind: "watching", run });
  await pollUntilFinished(date, run, actions, signal, update, onFinished);
}

export function useMatchdayRun<T extends Run>(date: string, onFinished: (dates: string[]) => void, actions: Actions<T>) {
  const [watch, setWatch] = useState<MatchdayWatch<T> | null>(null);
  const errorSeq = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const finished = useRef(onFinished);
  useEffect(() => { finished.current = onFinished; }, [onFinished]);

  const follow = useCallback((begin: (signal: AbortSignal) => Promise<T>, rejoin = false) => {
    controller.current?.abort();
    const current = new AbortController();
    controller.current = current;
    const update: Update<T> = (state) => { if (!current.signal.aborted) setWatch(state === null ? null : { date, state }); };
    if (!rejoin) update({ kind: "starting" });
    void followRun(date, begin, actions, current.signal, update, (dates) => finished.current(dates), rejoin)
      .catch((error: unknown) => {
        if (current.signal.aborted) return;
        errorSeq.current += 1;
        update({ kind: "error", message: error instanceof Error ? error.message : actions.errorMessage, seq: errorSeq.current });
      });
  }, [date, actions]);

  useEffect(() => {
    const runId = storedRun(actions.storageKey, date);
    let cancelled = false;
    queueMicrotask(() => {
      if (cancelled) return;
      if (runId) follow((signal) => actions.poll(runId, signal), true);
      else setWatch(null);
    });
    return () => {
      cancelled = true;
      controller.current?.abort();
    };
  }, [date, actions, follow]);

  const start = useCallback(() => follow((signal) => actions.start(date, signal)), [date, actions, follow]);
  const shown = watch?.date === date ? watch : null;
  const state = shown?.state;
  const running = state?.kind === "starting" || state?.kind === "watching";
  return { watch: shown, running, start };
}
