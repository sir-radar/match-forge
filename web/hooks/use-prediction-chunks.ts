"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { ExternalConsensus, ExternalPrediction, ExternalPredictionChunk } from "@/lib/contracts";

// Reads the whole selected External Predictions scope in bounded chunks. Each
// read keeps the first chunk's snapshot (as_of) and follows the backend cursor,
// so rows never repeat or go missing while predictions are collected. More
// chunks load when the reader nears the end; a failed chunk keeps the loaded
// rows and can be retried. A refresh re-reads at least the rows already loaded
// under a new snapshot and swaps them in at once, so the scroll position holds.

const PREDICTION_CHUNK_SIZE = 200;

type Read = { as_of: string; next_cursor: string | null };
export type PredictionChunkFailedOp = "initial" | "more" | "refresh";
export type PredictionChunkActivity =
  | { kind: "idle" }
  | { kind: "initial-loading" }
  | { kind: "loading-more" }
  | { kind: "refreshing" }
  | { kind: "error"; failedOp: PredictionChunkFailedOp; message: string };

export type PredictionChunksState = {
  items: ExternalPrediction[];
  consensus: ExternalConsensus[];
  total: number | null;
  checkpoint: string | null;
  loading: boolean;
  loadingMore: boolean;
  refreshing: boolean;
  hasMore: boolean;
  error: string | null;
  failedOperation: PredictionChunkFailedOp | null;
};

type InternalState = {
  items: ExternalPrediction[];
  consensus: ExternalConsensus[];
  total: number | null;
  checkpoint: string | null;
  hasMore: boolean;
  activity: PredictionChunkActivity;
};

const EMPTY: InternalState = {
  items: [],
  consensus: [],
  total: null,
  checkpoint: null,
  hasMore: false,
  activity: { kind: "initial-loading" },
};

function chunkQuery(scope: string, read?: Read) {
  const query = new URLSearchParams(scope);
  query.set("limit", String(PREDICTION_CHUNK_SIZE));
  if (read?.next_cursor) { query.set("as_of", read.as_of); query.set("cursor", read.next_cursor); }
  return query;
}

function message(error: unknown) {
  return error instanceof Error ? error.message : "Request failed";
}

export function usePredictionChunks(scope: string, initial?: ExternalPredictionChunk, initialScope?: string) {
  const [state, setState] = useState<InternalState>(() => initial ? {
    items: initial.predictions,
    consensus: initial.consensus ?? [],
    total: initial.total,
    checkpoint: initial.checkpoint ?? null,
    hasMore: initial.next_cursor !== null,
    activity: { kind: "idle" },
  } : EMPTY);
  const read = useRef<Read | null>(initial ? { as_of: initial.as_of, next_cursor: initial.next_cursor } : null);
  const serverScope = useRef(initial ? initialScope : undefined);
  const generation = useRef(0);
  const controller = useRef<AbortController | null>(null);

  // Starts a request that a newer scope, refresh or unmount cancels.
  const begin = useCallback(() => {
    controller.current?.abort();
    const next = new AbortController();
    controller.current = next;
    return { id: ++generation.current, signal: next.signal };
  }, []);
  const current = (id: number, signal: AbortSignal) => id === generation.current && !signal.aborted;

  // Reads chunks from the start until at least `rows` rows or the end.
  const readFrom = useCallback(async (rows: number, signal: AbortSignal) => {
    let chunk: ExternalPredictionChunk = await api.predictionChunk(chunkQuery(scope), signal);
    const first = chunk;
    const items = [...chunk.predictions];
    while (items.length < rows && chunk.next_cursor) {
      chunk = await api.predictionChunk(chunkQuery(scope, { as_of: first.as_of, next_cursor: chunk.next_cursor }), signal);
      items.push(...chunk.predictions);
    }
    return { first, items, last: chunk };
  }, [scope]);

  const load = useCallback(async (keep: number) => {
    const { id, signal } = begin();
    const failedOp: PredictionChunkFailedOp = keep > 0 ? "refresh" : "initial";
    setState((previous) => keep > 0
      ? { ...previous, activity: { kind: "refreshing" } }
      : { ...EMPTY });
    try {
      const { first, items, last } = await readFrom(Math.max(keep, 1), signal);
      if (!current(id, signal)) return;
      read.current = { as_of: first.as_of, next_cursor: last.next_cursor };
      setState({
        items,
        consensus: first.consensus ?? [],
        total: first.total,
        checkpoint: first.checkpoint ?? null,
        hasMore: last.next_cursor !== null,
        activity: { kind: "idle" },
      });
    } catch (error) {
      if (!current(id, signal)) return;
      setState((previous) => ({ ...previous, activity: { kind: "error", failedOp, message: message(error) } }));
    }
  }, [begin, readFrom]);

  useEffect(() => {
    if (scope === serverScope.current) return () => controller.current?.abort();
    serverScope.current = undefined;
    let cancelled = false;
    queueMicrotask(() => { if (!cancelled) void load(0); });
    // Aborting makes every pending result stale; a new scope starts a new read.
    const requests = controller;
    return () => {
      cancelled = true;
      requests.current?.abort();
    };
  }, [load, scope]);

  const busy = state.activity.kind === "initial-loading" || state.activity.kind === "loading-more" || state.activity.kind === "refreshing";

  const loadMore = useCallback(async () => {
    const position = read.current;
    if (!position?.next_cursor || busy) return;
    const { id, signal } = begin();
    setState((previous) => ({ ...previous, activity: { kind: "loading-more" } }));
    try {
      const chunk = await api.predictionChunk(chunkQuery(scope, position), signal);
      if (!current(id, signal)) return;
      read.current = { as_of: position.as_of, next_cursor: chunk.next_cursor };
      setState((previous) => ({
        ...previous,
        items: [...previous.items, ...chunk.predictions],
        hasMore: chunk.next_cursor !== null,
        activity: { kind: "idle" },
      }));
    } catch (error) {
      if (!current(id, signal)) return;
      setState((previous) => ({ ...previous, activity: { kind: "error", failedOp: "more", message: message(error) } }));
    }
  }, [begin, busy, scope]);

  const refresh = useCallback(() => void load(state.items.length), [load, state.items.length]);
  const failedOperation = state.activity.kind === "error" ? state.activity.failedOp : null;
  const retry = useCallback(() => {
    if (failedOperation === "more") void loadMore();
    else if (failedOperation === "refresh") void load(state.items.length);
    else if (failedOperation === "initial") void load(0);
    else if (state.items.length > 0 && state.hasMore) void loadMore();
    else void load(state.items.length);
  }, [failedOperation, load, loadMore, state.hasMore, state.items.length]);

  const loading = state.activity.kind === "initial-loading";
  const loadingMore = state.activity.kind === "loading-more";
  const refreshing = state.activity.kind === "refreshing";
  const error = state.activity.kind === "error" ? state.activity.message : null;

  return {
    items: state.items,
    consensus: state.consensus,
    total: state.total,
    checkpoint: state.checkpoint,
    hasMore: state.hasMore,
    loading,
    loadingMore,
    refreshing,
    error,
    failedOperation,
    complete: state.total !== null && !state.hasMore && !loading,
    loadMore,
    refresh,
    retry,
  };
}
