"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { FixtureDay, FixtureGroup, ProductEvent } from "@/lib/contracts";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import { useLiveScope, useLiveStatus } from "@/hooks/use-live-events";
import { checkpointOffset } from "@/lib/live-events";

// One fixture day: an authorized snapshot plus its committed changes. Changes
// reload only the fixtures they name; freshness changes patch in place. An
// HTTP response older than an event already seen never replaces newer state.

const REFETCH_DELAY = 250;
const MAX_TARGETED = 100;
const REQUEST_TIMEOUT = 15_000;
const MAX_RETRY_DELAY = 30_000;
// Days already shown reappear at once while they reload; older copies would show old scores.
const KEPT_DAYS = 5;
const KEPT_DAY_AGE = 5 * 60_000;
const SNAPSHOT_RETRY_DELAYS = [250, 500] as const;

type DayState = {
  date: string;
  loadedDate: string | null;
  groups: FixtureGroup[] | null;
  checkpoint: string | null;
  loading: boolean;
  refreshing: boolean;
  error: string | null;
};

type KeptDay = { day: FixtureDay; at: number };

type FixtureChangeListener = (event: ProductEvent) => void;

function fixtureDayScope(date: string): string | null {
  return DISPLAY_TIME_ZONE === "Africa/Lagos" ? `fixtures:${date}` : null;
}

function latestFixtureVersions(groups: FixtureGroup[]): Map<string, number> {
  const versions = new Map<string, number>();
  for (const { fixtures } of groups) {
    for (const { id, version } of fixtures) versions.set(id, Math.max(version, versions.get(id) ?? 0));
  }
  return versions;
}

/** Replaces older occurrences of a fixture with every occurrence in the response. */
export function mergeFixtures(groups: FixtureGroup[], incoming: FixtureGroup[], requested: Set<string>): FixtureGroup[] {
  const current = latestFixtureVersions(groups);
  const received = latestFixtureVersions(incoming);
  const result = groups.map((group) => ({
    ...group,
    fixtures: group.fixtures.filter((fixture) => {
      const version = received.get(fixture.id);
      return version === undefined ? !requested.has(fixture.id) : version < (current.get(fixture.id) ?? fixture.version);
    }),
  }));
  for (const group of incoming) {
    const fixtures = group.fixtures.filter(({ id, version }) => (received.get(id) ?? version) >= (current.get(id) ?? 0));
    const target = result.find((item) => item.competition.id === group.competition.id);
    if (target) target.fixtures = [...target.fixtures, ...fixtures].sort((left, right) => left.kickoff_at.localeCompare(right.kickoff_at) || left.id.localeCompare(right.id));
    else result.push({ ...group, fixtures });
  }
  return result.filter((group) => group.fixtures.length > 0);
}

function patchFreshness(groups: FixtureGroup[], event: ProductEvent, deadline: string, observed: string): FixtureGroup[] {
  const stale = Date.parse(deadline) <= Date.now();
  return groups.map((group) => ({ ...group, fixtures: group.fixtures.map((fixture) => fixture.id !== event.entity_id || fixture.version >= event.version ? fixture : {
    ...fixture, version: event.version, stale_after: deadline,
    last_successful_update: observed, stale, freshness: stale ? "STALE" as const : "FRESH" as const,
  }) }));
}

export function useFixtureDay(date: string, onFixtureChange?: FixtureChangeListener, onSnapshotRecovery?: () => void) {
  const [state, setState] = useState<DayState>({ date, loadedDate: null, groups: null, checkpoint: null, loading: true, refreshing: false, error: null });
  const kept = useRef(new Map<string, KeptDay>());
  const prefetching = useRef<AbortController | null>(null);
  const versions = useRef(new Map<string, number>());
  const offsets = useRef(new Map<string, number>());
  const pending = useRef(new Set<string>());
  const targeted = useRef<{ controller: AbortController; ids: Set<string> } | null>(null);
  const snapshot = useRef<AbortController | null>(null);
  const snapshotDue = useRef(false);
  const snapshotRetries = useRef(0);
  const snapshotRetryTimer = useRef<number | null>(null);
  const hasError = useRef(false);
  const failures = useRef(0);
  const timer = useRef<number | null>(null);
  const listener = useRef(onFixtureChange);
  const snapshotRecovered = useRef(onSnapshotRecovery);
  const flushLater = useRef<() => void>(() => undefined);
  const loadLater = useRef<() => void>(() => undefined);
  const retryLoadLater = useRef<() => void>(() => undefined);
  const liveStatus = useLiveStatus();

  const clearSnapshotRetry = useCallback(() => {
    if (snapshotRetryTimer.current !== null) {
      window.clearTimeout(snapshotRetryTimer.current);
      snapshotRetryTimer.current = null;
    }
  }, []);

  const scheduleTargeted = useCallback((delay: number) => {
    timer.current ??= window.setTimeout(() => flushLater.current(), delay);
  }, []);
  useEffect(() => {
    listener.current = onFixtureChange;
    snapshotRecovered.current = onSnapshotRecovery;
    hasError.current = state.error !== null;
    if (state.loadedDate && state.groups) keepDay(kept.current, state.loadedDate, { groups: state.groups, checkpoint: state.checkpoint });
  });

  // latest waits for the newest committed data; otherwise the API may answer with
  // a day a few changes behind, which the event stream brings up to date.
  const load = useCallback((background: boolean, latest = false): void => {
    if ((snapshot.current || snapshotRetryTimer.current !== null) && background) {
      snapshotDue.current ||= latest;
      return;
    }
    clearSnapshotRetry();
    snapshotDue.current = false;
    snapshot.current?.abort();
    if (targeted.current) {
      targeted.current.ids.forEach((id) => pending.current.add(id));
      targeted.current.controller.abort();
      targeted.current = null;
    }
    const controller = new AbortController();
    snapshot.current = controller;
    queueMicrotask(() => {
      if (snapshot.current !== controller) return;
      const shown = keptDay(kept.current, date);
      setState((previous) => previous.date === date
        ? { ...previous, loading: previous.groups === null, refreshing: previous.groups !== null && !background, error: null }
        : {
            date,
            loadedDate: shown ? date : null,
            groups: shown?.groups ?? null,
            checkpoint: shown?.checkpoint ?? null,
            loading: !shown,
            refreshing: shown !== null,
            error: null,
          });
    });
    api.fixtureDay(new URLSearchParams({ date, timezone: DISPLAY_TIME_ZONE, ...(latest ? { fresh: "true" } : {}) }), requestSignal(controller))
      .then((day: FixtureDay) => {
        if (snapshot.current !== controller || controller.signal.aborted) return;
        snapshotRetries.current = 0;
        const offset = checkpointOffset(day.checkpoint, fixtureDayScope(date) ?? "");
        const unconfirmed = new Set([...offsets.current].filter(([, eventOffset]) => offset !== null && eventOffset > offset).map(([id]) => id));
        setState((previous) => ({
          date,
          loadedDate: date,
          checkpoint: previous.loadedDate === date && previous.checkpoint ? previous.checkpoint : day.checkpoint,
          groups: previous.loadedDate === date && previous.groups ? mergeFixtures(previous.groups, day.groups, idsOf(previous.groups, unconfirmed)) : day.groups,
          loading: false,
          refreshing: false,
          error: null,
        }));
        if (background) snapshotRecovered.current?.();
      })
      .catch((error: unknown) => {
        if (snapshot.current !== controller || controller.signal.aborted) return;
        if (!background && snapshotRetries.current < SNAPSHOT_RETRY_DELAYS.length && isTransientSnapshotError(error)) {
          const delay = SNAPSHOT_RETRY_DELAYS[snapshotRetries.current];
          snapshotRetries.current += 1;
          snapshotRetryTimer.current = window.setTimeout(() => {
            snapshotRetryTimer.current = null;
            retryLoadLater.current();
          }, delay);
          return;
        }
        setState((previous) => ({ ...previous, loading: false, refreshing: false, error: formatFixtureRequestError(error) }));
      })
      .finally(() => {
        if (snapshot.current !== controller) return;
        snapshot.current = null;
        if (snapshotDue.current) loadLater.current();
        else if (pending.current.size > 0) scheduleTargeted(REFETCH_DELAY);
      });
  }, [clearSnapshotRetry, date, scheduleTargeted]);

  useEffect(() => {
    loadLater.current = () => load(true, true);
    retryLoadLater.current = () => load(false);
  }, [load]);

  useEffect(() => {
    versions.current = new Map();
    offsets.current = new Map();
    pending.current = new Set();
    failures.current = 0;
    snapshotRetries.current = 0;
    load(false);
    return () => {
      clearSnapshotRetry();
      snapshot.current?.abort();
      targeted.current?.controller.abort();
      prefetching.current?.abort();
      snapshot.current = null;
      snapshotDue.current = false;
      targeted.current = null;
      if (timer.current !== null) window.clearTimeout(timer.current);
      timer.current = null;
    };
  }, [clearSnapshotRetry, load]);

  const flush = useCallback(() => {
    timer.current = null;
    if (snapshot.current || targeted.current || document.hidden || !navigator.onLine) return;
    const ids = pending.current;
    if (ids.size === 0) return;
    pending.current = new Set();
    if (ids.size > MAX_TARGETED) { load(true, true); return; }
    const controller = new AbortController();
    targeted.current = { controller, ids };
    api.fixtureDay(new URLSearchParams({ date, timezone: DISPLAY_TIME_ZONE, fixtures: [...ids].join(",") }), requestSignal(controller))
      .then((day) => {
        if (controller.signal.aborted) return;
        const offset = checkpointOffset(day.checkpoint, fixtureDayScope(date) ?? "");
        const fetched = latestFixtureVersions(day.groups);
        const confirmed = new Set<string>();
        for (const id of ids) {
          const version = fetched.get(id);
          const applied = version === undefined ? offset !== null && offset >= (offsets.current.get(id) ?? 0) : version >= (versions.current.get(id) ?? 0);
          (applied ? confirmed : pending.current).add(id);
        }
        failures.current = confirmed.size === ids.size ? 0 : failures.current + 1;
        setState((previous) => previous.date !== date || previous.loadedDate !== date || previous.groups === null ? previous
          : { ...previous, error: null, groups: mergeFixtures(previous.groups, day.groups, confirmed) });
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        ids.forEach((id) => pending.current.add(id));
        failures.current++;
        if (failures.current >= 3) {
          setState((previous) => ({ ...previous, error: error instanceof Error ? error.message : "Request failed" }));
        }
      })
      .finally(() => {
        if (targeted.current?.controller !== controller) return;
        targeted.current = null;
        if (pending.current.size > 0) {
          const delay = failures.current === 0 ? REFETCH_DELAY : Math.min(MAX_RETRY_DELAY, 1000 * 2 ** Math.min(failures.current - 1, 5));
          scheduleTargeted(delay);
        }
      });
  }, [date, load, scheduleTargeted]);
  useEffect(() => { flushLater.current = flush; }, [flush]);

  useEffect(() => {
    const resume = () => {
      if (document.hidden || !navigator.onLine) return;
      if (pending.current.size > 0) {
        scheduleTargeted(0);
      }
      if (hasError.current && !snapshot.current && snapshotRetryTimer.current === null) {
        snapshotRetries.current = 0;
        retryLoadLater.current();
      }
    };
    document.addEventListener("visibilitychange", resume);
    window.addEventListener("online", resume);
    return () => {
      document.removeEventListener("visibilitychange", resume);
      window.removeEventListener("online", resume);
    };
  }, [scheduleTargeted]);

  const scope = fixtureDayScope(date);
  useLiveScope(state.date === date && state.loadedDate === date && state.checkpoint ? scope : null, state.checkpoint, {
    onChange: (event) => {
      if (event.entity_type !== "fixture") return;
      if ((versions.current.get(event.entity_id) ?? 0) >= event.version) return;
      versions.current.set(event.entity_id, event.version);
      offsets.current.set(event.entity_id, event.offset);
      listener.current?.(event);
      const id = event.entity_id;
      const freshnessOnly = event.changes.join() === "freshness";
      if (freshnessOnly) {
        if (pending.current.has(id) || targeted.current?.ids.has(id)) return;
        const times = freshnessTimes(event);
        if (times) {
          setState((previous) => previous.date === date && previous.loadedDate === date && previous.groups ? { ...previous, groups: patchFreshness(previous.groups, event, ...times) } : previous);
          return;
        }
      } else if (!event.invalidates.includes("fixture") && !event.invalidates.includes("high_probability_markets")) return;
      pending.current.add(id);
      scheduleTargeted(REFETCH_DELAY);
    },
    onReset: () => { load(true, true); },
    onResume: () => { load(true, true); },
  });

  const hasUnsettled = state.date === date && state.loadedDate === date && state.groups?.some((group) => group.fixtures.some((fixture) => {
    if (["LIVE", "HALF_TIME", "INTERRUPTED", "SUSPENDED"].includes(fixture.status)) return true;
    if (fixture.status !== "SCHEDULED") return false;
    const untilKickoff = Date.parse(fixture.kickoff_at) - Date.now();
    return untilKickoff >= -4 * 60 * 60_000 && untilKickoff <= 5 * 60_000;
  }));
  const safetyInterval = liveStatus === "live" && !state.error ? 90_000 : 30_000;
  useEffect(() => {
    if (!hasUnsettled && !state.error) return;
    const delay = safetyInterval;
    const timer = window.setInterval(() => {
      if (!document.hidden && navigator.onLine) load(true);
    }, delay + Math.round(Math.random() * delay / 4));
    return () => window.clearInterval(timer);
  }, [hasUnsettled, load, safetyInterval, state.error]);

  const retry = useCallback(() => {
    snapshotRetries.current = SNAPSHOT_RETRY_DELAYS.length;
    clearSnapshotRetry();
    load(false, true);
  }, [clearSnapshotRetry, load]);
  const refresh = useCallback(() => { load(true, true); }, [load]);
  /** Loads the day the user is heading for; only one such request is open at a time. */
  const prefetch = useCallback((next: string) => {
    prefetching.current?.abort();
    if (document.hidden || keptDay(kept.current, next)) return;
    const controller = new AbortController();
    prefetching.current = controller;
    api.fixtureDay(new URLSearchParams({ date: next, timezone: DISPLAY_TIME_ZONE }), requestSignal(controller))
      .then((day) => { if (!controller.signal.aborted) keepDay(kept.current, next, day); })
      .catch(() => undefined); // Opening the day loads it and reports any error.
  }, []);
  const current = state.date === date
    ? state
    : {
        date,
        loadedDate: null,
        groups: null,
        checkpoint: null,
        loading: true,
        refreshing: false,
        error: null,
      };
  return {
    data: current.groups,
    loadedDate: current.loadedDate,
    loading: current.loading,
    refreshing: current.refreshing,
    error: current.error,
    live: current.checkpoint !== null && current.loadedDate === date,
    retry,
    refresh,
    prefetch,
  };
}

function keptDay(days: Map<string, KeptDay>, date: string): FixtureDay | null {
  const entry = days.get(date);
  return entry && Date.now() - entry.at < KEPT_DAY_AGE ? entry.day : null;
}

function keepDay(days: Map<string, KeptDay>, date: string, day: FixtureDay) {
  days.delete(date);
  days.set(date, { day, at: Date.now() });
  if (days.size > KEPT_DAYS) days.delete(days.keys().next().value!);
}

function idsOf(groups: FixtureGroup[], excluded: Set<string>): Set<string> {
  return new Set(groups.flatMap((group) => group.fixtures.map((fixture) => fixture.id)).filter((id) => !excluded.has(id)));
}

function freshnessTimes(event: ProductEvent): [string, string] | null {
  const { stale_after: deadline, last_fetched_at: observed } = event.payload;
  return dateValue(deadline) && dateValue(observed) ? [deadline, observed] : null;
}

function dateValue(value: unknown): value is string {
  return typeof value === "string" && Number.isFinite(Date.parse(value));
}

function isTransientSnapshotError(error: unknown): boolean {
  const name = typeof error === "object" && error !== null && "name" in error ? (error as { name?: unknown }).name : undefined;
  if (name === "AbortError") return false;
  const status = typeof error === "object" && error !== null && "status" in error ? (error as { status?: unknown }).status : undefined;
  if (typeof status === "number") {
    return status === 408 || status === 429 || status >= 500;
  }
  return true;
}

function formatFixtureRequestError(error: unknown): string {
  if (typeof error === "object" && error !== null) {
    const name = "name" in error ? (error as { name?: unknown }).name : undefined;
    const message = "message" in error ? (error as { message?: unknown }).message : undefined;
    if (name === "TimeoutError" || (typeof message === "string" && /timed out/i.test(message))) {
      return "Fixture request timed out. Please retry.";
    }
    if (typeof message === "string" && message.length > 0) return message;
  }
  return "Request failed";
}

function requestSignal(controller: AbortController): AbortSignal {
  return AbortSignal.any([controller.signal, AbortSignal.timeout(REQUEST_TIMEOUT)]);
}
