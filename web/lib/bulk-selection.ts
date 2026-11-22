import { useCallback, useMemo, useState } from "react";

// Selection that survives filtering, sorting and paging. Each entry keeps the row it
// was selected from, so selections that are no longer displayed can still be counted,
// listed and confirmed.

export type Selection<T> = ReadonlyMap<string, T>;

export function toggled<T>(selection: Selection<T>, key: string, item: T, limit: number): Selection<T> {
  const next = new Map(selection);
  if (next.has(key)) next.delete(key);
  else if (next.size < limit) next.set(key, item);
  return next;
}

/** Adds every displayed eligible row, up to the limit, in display order. */
export function withDisplayed<T>(selection: Selection<T>, rows: { key: string; item: T }[], limit: number): Selection<T> {
  const next = new Map(selection);
  for (const row of rows) {
    if (next.size >= limit) break;
    if (!next.has(row.key)) next.set(row.key, row.item);
  }
  return next;
}

export function without<T>(selection: Selection<T>, keys: Iterable<string>): Selection<T> {
  const next = new Map(selection);
  for (const key of keys) next.delete(key);
  return next;
}

export function hiddenCount(selection: Selection<unknown>, displayed: Iterable<string>): number {
  const shown = new Set(displayed);
  let hidden = 0;
  for (const key of selection.keys()) if (!shown.has(key)) hidden += 1;
  return hidden;
}

export function useBulkSelection<T>(limit: number) {
  const [selection, setSelection] = useState<Selection<T>>(() => new Map());
  const toggle = useCallback((key: string, item: T) => setSelection((current) => toggled(current, key, item, limit)), [limit]);
  const selectDisplayed = useCallback((rows: { key: string; item: T }[]) => setSelection((current) => withDisplayed(current, rows, limit)), [limit]);
  const remove = useCallback((keys: Iterable<string>) => setSelection((current) => without(current, keys)), []);
  const clear = useCallback(() => setSelection(new Map()), []);
  return useMemo(() => ({ selection, limit, toggle, selectDisplayed, remove, clear }), [selection, limit, toggle, selectDisplayed, remove, clear]);
}
export type BulkSelection<T> = ReturnType<typeof useBulkSelection<T>>;
