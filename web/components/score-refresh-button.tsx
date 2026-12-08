"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { displayDay } from "@/lib/display-date";
import { Icon } from "@/components/icon";
import { type ScoreRefresh, scoreRefreshFinished, scoreRefreshMessage } from "@/lib/score-refresh";

const POLL_MS = 1500;
// The page stops watching after this; the refresh itself continues on the server.
const WATCH_MS = 120_000;

type WatchState =
  | { kind: "starting" }
  | { kind: "watching"; refresh: ScoreRefresh }
  | { kind: "finished"; refresh: ScoreRefresh }
  | { kind: "watch_timeout"; refresh: ScoreRefresh }
  | { kind: "error"; message: string };

type Watch = { date: string; state: WatchState };

export type ScoreRefreshControl = { date: string; future: boolean; running: boolean; message: string; start: () => void };

// Recovers missing scores for the selected matchday. Scores appear as the fixture
// day's live events arrive; this only starts or joins the refresh and reports how it
// ended. Changing the day abandons the watch (never the server-side refresh), and a
// report for another day is never shown.
export function useScoreRefresh(date: string, onFinished: () => void): ScoreRefreshControl {
  const [watch, setWatch] = useState<Watch | null>(null);
  const controller = useRef<AbortController | null>(null);
  const finished = useRef(onFinished);
  useEffect(() => { finished.current = onFinished; }, [onFinished]);
  useEffect(() => () => controller.current?.abort(), [date]);

  const start = useCallback(() => {
    controller.current?.abort();
    const current = new AbortController();
    controller.current = current;
    const update = (state: WatchState) => { if (!current.signal.aborted) setWatch({ date, state }); };
    update({ kind: "starting" });
    void (async () => {
      try {
        let refresh = await api.startScoreRefresh(date, current.signal);
        const deadline = Date.now() + WATCH_MS;
        if (scoreRefreshFinished(refresh)) {
          update({ kind: "finished", refresh });
          if (!current.signal.aborted) finished.current();
          return;
        }
        update({ kind: "watching", refresh });
        while (!scoreRefreshFinished(refresh) && Date.now() < deadline && !current.signal.aborted) {
          await wait(POLL_MS, current.signal);
          if (current.signal.aborted) return;
          refresh = await api.scoreRefresh(refresh.run_id, current.signal);
          if (scoreRefreshFinished(refresh)) {
            update({ kind: "finished", refresh });
            if (!current.signal.aborted) finished.current();
            return;
          }
          update({ kind: "watching", refresh });
        }
        if (!current.signal.aborted && !scoreRefreshFinished(refresh)) {
          update({ kind: "watch_timeout", refresh });
        }
      } catch (error) {
        update({ kind: "error", message: error instanceof Error ? error.message : "Score refresh failed." });
      }
    })();
  }, [date]);

  const shown = watch?.date === date ? watch.state : null;
  const running = shown !== null && (shown.kind === "starting" || shown.kind === "watching");
  const message = shown === null ? ""
    : shown.kind === "starting" ? "Refreshing scores…"
    : shown.kind === "error" ? shown.message
    : shown.kind === "watch_timeout" ? "Score refresh is still running in the background. Click Scores to check progress."
    : scoreRefreshMessage(shown.refresh);
  return { date, future: date > displayDay(), running, message, start };
}

export function ScoreRefreshButton({ control }: { control: ScoreRefreshControl }) {
  const label = control.future ? "No scores to refresh for a future day" : "Refresh scores";
  return <button type="button" className="score-refresh" aria-label={label} title={label} disabled={control.future || control.running} aria-busy={control.running} onClick={control.start}>
    <Icon name="refresh" className={control.running ? "spinning" : ""} /><span>Scores</span>
  </button>;
}

export function ScoreRefreshStatus({ control }: { control: ScoreRefreshControl }) {
  return <p className="score-refresh-status" role="status" aria-live="polite">{control.message}</p>;
}

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = window.setTimeout(resolve, ms);
    signal.addEventListener("abort", () => { window.clearTimeout(timer); resolve(); }, { once: true });
  });
}
