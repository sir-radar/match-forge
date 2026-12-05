"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { displayDay } from "@/lib/display-date";
import { Icon } from "@/components/icon";
import { type ScoreRefresh, scoreRefreshFinished, scoreRefreshMessage } from "@/lib/score-refresh";

const POLL_MS = 1500;
// The page stops watching after this; the refresh itself continues on the server.
const WATCH_MS = 120_000;

type Watch = { date: string; refresh: ScoreRefresh | null; error: string | null };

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
    const update = (next: Omit<Watch, "date">) => { if (!current.signal.aborted) setWatch({ date, ...next }); };
    update({ refresh: null, error: null });
    void (async () => {
      try {
        let refresh = await api.startScoreRefresh(date, current.signal);
        const deadline = Date.now() + WATCH_MS;
        update({ refresh, error: null });
        while (!scoreRefreshFinished(refresh) && Date.now() < deadline && !current.signal.aborted) {
          await wait(POLL_MS, current.signal);
          if (current.signal.aborted) return;
          refresh = await api.scoreRefresh(refresh.run_id, current.signal);
          update({ refresh, error: null });
        }
        if (!current.signal.aborted && scoreRefreshFinished(refresh)) finished.current();
      } catch (error) {
        update({ refresh: null, error: error instanceof Error ? error.message : "Score refresh failed." });
      }
    })();
  }, [date]);

  const shown = watch?.date === date ? watch : null;
  const running = shown !== null && shown.error === null && (shown.refresh === null || !scoreRefreshFinished(shown.refresh));
  const message = shown === null ? "" : shown.error ?? (shown.refresh ? scoreRefreshMessage(shown.refresh) : "Refreshing scores…");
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
