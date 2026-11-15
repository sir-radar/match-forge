"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { Fixture, FixtureDay, FixtureGroup, ProductEvent } from "@/lib/contracts";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import { useLiveScope } from "@/hooks/use-live-events";

// One fixture day: an authorized snapshot plus its committed changes. Changes
// reload only the fixtures they name; freshness changes patch in place. An
// HTTP response older than an event already seen never replaces newer state.

const REFETCH_DELAY = 250;
const MAX_TARGETED = 100;

type DayState = { date: string; groups: FixtureGroup[] | null; checkpoint: string | null; loading: boolean; refreshing: boolean; error: string | null };

export type FixtureChangeListener = (event: ProductEvent) => void;

export function fixtureDayScope(date: string): string | null {
  return DISPLAY_TIME_ZONE === "Africa/Lagos" ? `fixtures:${date}` : null;
}

/** Applies a reload of the requested fixtures; a requested fixture absent from it left this day. */
export function mergeFixtures(groups: FixtureGroup[], incoming: FixtureGroup[], requested: Set<string>): FixtureGroup[] {
  const replacements = new Map<string, { fixture: Fixture; group: FixtureGroup }>();
  for (const group of incoming) for (const fixture of group.fixtures) replacements.set(fixture.id, { fixture, group });
  const current = new Map<string, Fixture>();
  for (const group of groups) for (const fixture of group.fixtures) current.set(fixture.id, fixture);
  const keep = (fixture: Fixture) => {
    const replacement = replacements.get(fixture.id)?.fixture;
    if (replacement) return replacement.version >= fixture.version ? replacement : fixture;
    return requested.has(fixture.id) ? null : fixture;
  };
  const result = groups.map((group) => ({ ...group, fixtures: group.fixtures.map(keep).filter((item): item is Fixture => item !== null) }));
  for (const { fixture, group } of replacements.values()) {
    if (current.has(fixture.id)) continue;
    const target = result.find((item) => item.competition.id === group.competition.id);
    if (target) target.fixtures = [...target.fixtures, fixture].sort((left, right) => left.kickoff_at.localeCompare(right.kickoff_at) || left.id.localeCompare(right.id));
    else result.push({ ...group, fixtures: [fixture] });
  }
  return result.filter((group) => group.fixtures.length > 0);
}

function patchFreshness(groups: FixtureGroup[], event: ProductEvent): FixtureGroup[] {
  const staleAfter = typeof event.payload.stale_after === "string" ? event.payload.stale_after : null;
  const fetched = typeof event.payload.last_fetched_at === "string" ? event.payload.last_fetched_at : null;
  return groups.map((group) => ({ ...group, fixtures: group.fixtures.map((fixture) => fixture.id !== event.entity_id || fixture.version >= event.version ? fixture : {
    ...fixture, version: event.version, stale_after: staleAfter ?? fixture.stale_after,
    last_successful_update: fetched ?? fixture.last_successful_update, stale: false, freshness: "FRESH" as const,
  }) }));
}

export function useFixtureDay(date: string, onFixtureChange?: FixtureChangeListener) {
  const [state, setState] = useState<DayState>({ date, groups: null, checkpoint: null, loading: true, refreshing: false, error: null });
  const generation = useRef(0);
  const versions = useRef(new Map<string, number>());
  const pending = useRef(new Set<string>());
  const timer = useRef<number | null>(null);
  const listener = useRef(onFixtureChange);
  useEffect(() => { listener.current = onFixtureChange; });

  const load = useCallback((background: boolean) => {
    const current = ++generation.current;
    const controller = new AbortController();
    queueMicrotask(() => {
      if (current !== generation.current) return;
      setState((previous) => previous.date === date
        ? { ...previous, loading: previous.groups === null, refreshing: previous.groups !== null && !background, error: null }
        : { date, groups: null, checkpoint: null, loading: true, refreshing: false, error: null });
    });
    api.fixtureDay(new URLSearchParams({ date, timezone: DISPLAY_TIME_ZONE }), controller.signal)
      .then((day: FixtureDay) => {
        if (current !== generation.current || controller.signal.aborted) return;
        setState((previous) => ({
          date, checkpoint: previous.date === date && previous.checkpoint ? previous.checkpoint : day.checkpoint,
          groups: previous.date === date && previous.groups ? mergeFixtures(previous.groups, day.groups, idsOf(previous.groups)) : day.groups,
          loading: false, refreshing: false, error: null,
        }));
      })
      .catch((error: unknown) => {
        if (current !== generation.current || controller.signal.aborted) return;
        setState((previous) => ({ ...previous, loading: false, refreshing: false, error: error instanceof Error ? error.message : "Request failed" }));
      });
    return controller;
  }, [date]);

  useEffect(() => {
    versions.current = new Map();
    pending.current = new Set();
    const controller = load(false);
    return () => {
      controller.abort();
      if (timer.current !== null) window.clearTimeout(timer.current);
      timer.current = null;
    };
  }, [load]);

  const flushLater = useRef<() => void>(() => undefined);
  const flush = useCallback(() => {
    timer.current = null;
    const ids = [...pending.current];
    pending.current = new Set();
    if (ids.length === 0) return;
    if (ids.length > MAX_TARGETED) { load(true); return; }
    const requested = new Set(ids);
    api.fixtureDay(new URLSearchParams({ date, timezone: DISPLAY_TIME_ZONE, fixtures: ids.join(",") }))
      .then((day) => {
        setState((previous) => previous.date !== date || previous.groups === null ? previous
          : { ...previous, groups: mergeFixtures(previous.groups, day.groups, requested) });
        // A response read before the change committed is retried once more.
        const behind = day.groups.flatMap((group) => group.fixtures).filter((fixture) => fixture.version < (versions.current.get(fixture.id) ?? 0));
        if (behind.length) { behind.forEach((fixture) => pending.current.add(fixture.id)); timer.current = window.setTimeout(() => flushLater.current(), REFETCH_DELAY * 4); }
      })
      .catch(() => {
        // The last verified fixtures stay; the connection banner explains delivery state.
      });
  }, [date, load]);
  useEffect(() => { flushLater.current = flush; }, [flush]);

  const scope = fixtureDayScope(date);
  useLiveScope(state.date === date && state.checkpoint ? scope : null, state.checkpoint, {
    onChange: (event) => {
      if (event.entity_type !== "fixture") return;
      if ((versions.current.get(event.entity_id) ?? 0) >= event.version) return;
      versions.current.set(event.entity_id, event.version);
      listener.current?.(event);
      if (event.changes.every((change) => change === "freshness")) {
        setState((previous) => previous.groups ? { ...previous, groups: patchFreshness(previous.groups, event) } : previous);
        return;
      }
      if (!event.invalidates.includes("fixture")) return;
      pending.current.add(event.entity_id);
      timer.current ??= window.setTimeout(() => flushLater.current(), REFETCH_DELAY);
    },
    onReset: () => { load(true); },
  });

  const retry = useCallback(() => { load(false); }, [load]);
  const current = state.date === date ? state : { date, groups: null, checkpoint: null, loading: true, refreshing: false, error: null };
  return { data: current.groups, loading: current.loading, refreshing: current.refreshing, error: current.error, live: current.checkpoint !== null, retry };
}

function idsOf(groups: FixtureGroup[]): Set<string> {
  return new Set(groups.flatMap((group) => group.fixtures.map((fixture) => fixture.id)));
}
