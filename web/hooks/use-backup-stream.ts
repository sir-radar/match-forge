"use client";

import { useEffect, useState } from "react";
import { parseBackupJob, parseBackupView, type BackupJob, type BackupView } from "@/lib/backup";

const STREAM_URL = `${process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8080"}/v1/admin/backup/events`;
// The API sends a heartbeat every 15 seconds. Two missed ones mean the connection is dead.
const SILENCE_MS = 35_000;
const REOPEN_MS = 4_000;

export type StreamState = "connecting" | "live" | "offline";

/** Progress for another job, or older than what is shown, is dropped. */
export function applyProgress(view: BackupView | null, job: BackupJob): BackupView | null {
  if (!view?.active || view.active.id !== job.id || job.sequence < view.active.sequence) return view;
  return { ...view, active: job };
}

/**
 * Follows the backup state over one Server-Sent Events connection. The API sends the whole
 * view on connect and on every state change, so a reload or a reconnect needs no replay.
 */
export function useBackupStream(initial: BackupView | null) {
  const [view, setView] = useState(initial);
  const [stream, setStream] = useState<StreamState>("connecting");
  useEffect(() => {
    if (typeof EventSource === "undefined") return;
    let source: EventSource | undefined, timer: number | undefined;
    const schedule = (delay: number) => {
      window.clearTimeout(timer);
      timer = window.setTimeout(reopen, delay);
    };
    const receive = (apply?: (data: unknown) => void) => (event: Event) => {
      try {
        apply?.(JSON.parse((event as MessageEvent<string>).data));
        setStream("live");
        schedule(SILENCE_MS);
      } catch {
        setStream("offline");
      }
    };
    const open = () => {
      source = new EventSource(STREAM_URL);
      source.addEventListener("view", receive((data) => setView(parseBackupView(data))));
      source.addEventListener("progress", receive((data) => {
        const job = parseBackupJob(data);
        setView((current) => applyProgress(current, job));
      }));
      source.addEventListener("heartbeat", receive());
      source.addEventListener("error", () => { setStream("offline"); schedule(REOPEN_MS); });
      schedule(SILENCE_MS);
    };
    const reopen = () => { source?.close(); setStream("offline"); open(); };
    open();
    return () => { window.clearTimeout(timer); source?.close(); };
  }, []);
  return { view, setView, stream };
}
