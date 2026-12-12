"use client";

import { useCallback, useRef, useState } from "react";
import { BackupRequestError } from "@/lib/backup";

/** Runs one request at a time, so a double click sends it once, and keeps its error. */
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
      setError(cause instanceof BackupRequestError ? cause.message : "The API returned an unexpected answer. Reload the page.");
      return undefined;
    } finally {
      busy.current = false;
      setPending(null);
    }
  }, []);
  return { run, pending, error };
}
