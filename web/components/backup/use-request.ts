"use client";

import { useCallback, useRef, useState } from "react";
import { BackupRequestError } from "@/lib/backup";

/** Runs one request at a time, so a double click sends it once, and keeps its error. */
function unexpectedRequestMessage(name: string): string {
  const actions: Record<string, string> = {
    check: "check backup readiness",
    preflight: "check the destination, recovery files and available space",
    "destination-check": "test the external-drive connection",
    start: "queue the backup",
    retry: "retry the backup",
    pause: "pause the backup",
    resume: "resume the backup",
    cancel: "cancel the backup",
    protect: "update backup protection",
    preview: "preview backup retention changes",
    log: "load the backup log",
  };
  const action = actions[name] ?? `complete the ${name.replaceAll("-", " ")} backup request`;
  return `The request to ${action} returned an unexpected response. Check Backup & Recovery before retrying.`;
}

export function useRequest() {
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const busy = useRef(false);
  const run = useCallback(async <T,>(name: string, request: () => Promise<T>): Promise<T | undefined> => {
    if (busy.current) return undefined;
    busy.current = true;
    setPending(name);
    setError(null);
    try {
      return await request();
    } catch (cause) {
      setError(cause instanceof BackupRequestError ? cause.message : unexpectedRequestMessage(name));
      return undefined;
    } finally {
      busy.current = false;
      setPending(null);
    }
  }, []);
  return { run, pending, error };
}
