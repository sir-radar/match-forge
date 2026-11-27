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
};

const EMPTY: PredictionChunksState = { items: [], consensus: [], total: null, checkpoint: null, loading: true, loadingMore: false, refreshing: false, hasMore: false, error: null };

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
  const [state, setState] = useState<PredictionChunksState>(() => initial ? {
    ...EMPTY, items: initial.predictions, consensus: initial.consensus ?? [],
    total: initial.total, checkpoint: initial.checkpoint ?? null,
    loading: false, hasMore: initial.next_cursor !== null,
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
    setState((previous) => keep > 0 ? { ...previous, refreshing: true, error: null } : { ...EMPTY });
    try {
      const { first, items, last } = await readFrom(Math.max(keep, 1), signal);
      if (!current(id, signal)) return;
      read.current = { as_of: first.as_of, next_cursor: last.next_cursor };
      setState({ items, consensus: first.consensus ?? [], total: first.total, checkpoint: first.checkpoint ?? null, loading: false, loadingMore: false, refreshing: false, hasMore: last.next_cursor !== null, error: null });
    } catch (error) {
      if (!current(id, signal)) return;
      setState((previous) => ({ ...previous, loading: false, refreshing: false, error: message(error) }));
    }
  }, [begin, readFrom]);

  useEffect(() => {
    if (scope === serverScope.current) return () => controller.current?.abort();
    serverScope.current = undefined;
    queueMicrotask(() => void load(0));
    // Aborting makes every pending result stale; a new scope starts a new read.
    const requests = controller;
    return () => requests.current?.abort();
  }, [load, scope]);

  const loadMore = useCallback(async () => {
    const position = read.current;
    if (!position?.next_cursor || state.loadingMore || state.refreshing || state.loading) return;
    const { id, signal } = begin();
    setState((previous) => ({ ...previous, loadingMore: true, error: null }));
    try {
      const chunk = await api.predictionChunk(chunkQuery(scope, position), signal);
      if (!current(id, signal)) return;
      read.current = { as_of: position.as_of, next_cursor: chunk.next_cursor };
      setState((previous) => ({ ...previous, items: [...previous.items, ...chunk.predictions], loadingMore: false, hasMore: chunk.next_cursor !== null }));
    } catch (error) {
      if (!current(id, signal)) return;
      setState((previous) => ({ ...previous, loadingMore: false, error: message(error) }));
    }
  }, [begin, scope, state.loading, state.loadingMore, state.refreshing]);

  const refresh = useCallback(() => void load(state.items.length), [load, state.items.length]);
  const retry = useCallback(() => {
    if (state.items.length > 0 && state.hasMore) void loadMore();
    else void load(state.items.length);
  }, [load, loadMore, state.items.length, state.hasMore]);

  return { ...state, complete: state.total !== null && !state.hasMore && !state.loading, loadMore, refresh, retry };
}
