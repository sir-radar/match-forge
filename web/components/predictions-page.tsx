"use client";

import { ExternalSettlementControl } from "@/components/settlement-panel";
import { formatMinProbability, ModelAgreementFilter } from "@/components/model-agreement-filter";
import { SettlementBadge } from "@/components/settlement-badge";
import Link from "next/link";
import { Fragment, useCallback, useMemo, useRef, useState, type ReactNode } from "react";
import { RivalryBadge } from "@/components/rivalry-badge";
import { useRivalryFilter } from "@/hooks/use-rivalry-filter";
import { parseRivalryFilter, RIVALRY_FILTER_OPTIONS, type RivalryFilter } from "@/lib/rivalry-filter";
import { Icon } from "@/components/icon";
import { Logo } from "@/components/logo";
import { usePredictionChunks, type DedicatedPredictionSource, type PredictionEndpoint } from "@/hooks/use-prediction-chunks";
import { useWindowedRows } from "@/hooks/use-windowed-rows";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import { safeHttpUrl } from "@/lib/url";
import { useCoalesced, useLiveScope } from "@/hooks/use-live-events";
import type {
  ExternalPrediction,
  ExternalSourceSummary,
  ExternalConsensus,
  ExternalPredictionChunk,
} from "@/lib/contracts";
import { AssociationSummary } from "@/components/external-association";
import { ResolveAwaitingReviewsControl } from "@/components/external-fixture-recovery";



type FacetFilters = {
  source: string;
  continent: string;
  country: string;
  competition: string;
  market: string;
  agreement: string;
  min_probability: string;
  settlement: string;
  search: string;
  rivalry: RivalryFilter;
};


const EMPTY_FILTERS: FacetFilters = {
  source: "",
  continent: "",
  country: "",
  competition: "",
  market: "",
  agreement: "",
  min_probability: "",
  settlement: "",
  search: "",
  rivalry: "",
};

const FILTER_LABELS: Record<keyof FacetFilters, string> = {
  source: "Source",
  continent: "Continent",
  country: "Country",
  competition: "Comp",
  market: "Market",
  agreement: "Agreement",
  min_probability: "Model Agreement",
  settlement: "Settlement",
  search: "Search",
  rivalry: "Rivalries",
};

const mono = "font-mono tabular-nums";
const control = "h-8 w-full min-w-0 rounded-sm border border-mf-high bg-mf-container px-2 text-mf-10 text-mf-ink outline-none focus:border-mf-secondary";

const DEDICATED_PREDICTION_SOURCES: ReadonlyArray<{ code: DedicatedPredictionSource; label: string }> = [
  { code: "soccervital", label: "SoccerVital" },
  { code: "predictz", label: "PredictZ" },
  { code: "eaglepredict", label: "EaglePredict" },
  { code: "statarea", label: "Statarea" },
  { code: "btfstats", label: "BTFStats" },
];

type DismissedPrediction = {
  prediction_id: string;
  source_code: string;
  source_name: string;
  competition: string;
  home_team: string;
  away_team: string;
  market: string;
  selection: string;
  dismissed_date: string;
  reason: string;
  dismissed_at: string;
};

type DayRemovalBanner = {
  day: string;
  kind: "ok" | "error";
  text: string;
  undo?: { predictionId: string; label: string };
};

const EMPTY_HIDDEN_IDS: ReadonlySet<string> = new Set();

export function PredictionsPage({
  initialDate,
  initialArchive,
  lockedSource,
  pageTitle,
  pageSubtitle,
}: {
  initialDate: string;
  initialArchive?: ExternalPredictionChunk;
  lockedSource?: DedicatedPredictionSource;
  pageTitle?: string;
  pageSubtitle?: string;
}) {
  const [day, setDay] = useState(initialDate);
  const [baseFilters, setFilters] = useState<FacetFilters>({
    ...EMPTY_FILTERS,
    source: lockedSource ?? "",
  });
  const [rivalry, setRivalry] = useRivalryFilter();
  const filters = useMemo(() => ({ ...baseFilters, rivalry }), [baseFilters, rivalry]);
  const endpoint: PredictionEndpoint = lockedSource ?? "overview";
  const predictionQuery = useMemo(
    () => buildPredictionQuery(day, filters, Boolean(lockedSource)),
    [day, filters, lockedSource],
  );
  const initialQuery = buildPredictionQuery(
    initialDate,
    { ...EMPTY_FILTERS, source: lockedSource ?? "" },
    Boolean(lockedSource),
  );
  // The whole selected scope, read in bounded chunks from its dedicated endpoint.
  const predictions = usePredictionChunks(predictionQuery, initialArchive, initialQuery, endpoint);
  const { refresh: refreshPredictions } = predictions;
  const [hiddenState, setHiddenState] = useState<{ day: string; ids: ReadonlySet<string> }>({
    day: initialDate,
    ids: EMPTY_HIDDEN_IDS,
  });
  const hiddenIds = hiddenState.day === day ? hiddenState.ids : EMPTY_HIDDEN_IDS;
  const [removalBannerState, setRemovalBannerState] = useState<DayRemovalBanner | null>(null);
  const removalBanner = removalBannerState?.day === day ? removalBannerState : null;
  const [dismissedOpen, setDismissedOpen] = useState(false);
  const [dismissedItems, setDismissedItems] = useState<DismissedPrediction[]>([]);
  const [dismissedLoading, setDismissedLoading] = useState(false);
  const [dismissedError, setDismissedError] = useState<string | null>(null);
  const [restoringId, setRestoringId] = useState<string | null>(null);

  const loadDismissed = useCallback(async (targetDay: string, sourceFilter: string) => {
    setDismissedLoading(true);
    setDismissedError(null);
    try {
      const params = new URLSearchParams({ date: targetDay });
      if (sourceFilter) {
        params.set("source", sourceFilter);
      } else if (!lockedSource) {
        params.set(
          "exclude_sources",
          DEDICATED_PREDICTION_SOURCES.map((item) => item.code).join(","),
        );
      }
      const response = await fetch(`/admin/api/external-predictions/dismissed?${params.toString()}`);
      if (!response.ok) {
        setDismissedError("Removed entries unavailable");
        setDismissedItems([]);
        return;
      }
      const data = (await response.json()) as { items?: DismissedPrediction[] };
      setDismissedItems(Array.isArray(data.items) ? data.items : []);
    } catch {
      setDismissedError("Could not load removed entries");
    } finally {
      setDismissedLoading(false);
    }
  }, [lockedSource]);

  const refresh = useCallback(() => {
    refreshPredictions();
  }, [refreshPredictions]);

  const handleDismiss = useCallback(async (item: ExternalPrediction): Promise<boolean> => {
    const label = `${item.home_team} vs ${item.away_team}`;
    try {
      const response = await fetch(`/admin/api/external-predictions/${encodeURIComponent(item.id)}/dismiss`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ date: day, reason: "Removed from selected day view" }),
      });
      if (!response.ok) {
        const body = (await response.json().catch(() => ({}))) as { error?: string };
        setRemovalBannerState({ day, kind: "error", text: body.error ?? `Could not remove ${label} from ${day}` });
        return false;
      }
      setHiddenState((current) => {
        const base = current.day === day ? current.ids : EMPTY_HIDDEN_IDS;
        return { day, ids: new Set([...base, item.id]) };
      });
      setRemovalBannerState({
        day,
        kind: "ok",
        text: `Removed ${label} from ${day}. Canonical fixtures and historical records were kept.`,
        undo: { predictionId: item.id, label },
      });
      refresh();
      if (dismissedOpen) void loadDismissed(day, filters.source);
      return true;
    } catch {
      setRemovalBannerState({ day, kind: "error", text: `Could not remove ${label} from ${day}` });
      return false;
    }
  }, [day, dismissedOpen, filters.source, loadDismissed, refresh]);

  const handleRestore = useCallback(async (predictionId: string, label: string) => {
    setRestoringId(predictionId);
    try {
      const response = await fetch(`/admin/api/external-predictions/${encodeURIComponent(predictionId)}/restore`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ date: day, reason: "Restored to selected day view" }),
      });
      if (!response.ok) {
        const body = (await response.json().catch(() => ({}))) as { error?: string };
        setRemovalBannerState({ day, kind: "error", text: body.error ?? `Could not restore ${label} to ${day}` });
        return;
      }
      setHiddenState((current) => {
        if (current.day !== day || !current.ids.has(predictionId)) return current;
        const next = new Set(current.ids);
        next.delete(predictionId);
        return { day, ids: next };
      });
      setDismissedItems((current) => current.filter((entry) => entry.prediction_id !== predictionId));
      setRemovalBannerState({ day, kind: "ok", text: `Restored ${label} to ${day}.` });
      refresh();
    } catch {
      setRemovalBannerState({ day, kind: "error", text: `Could not restore ${label} to ${day}` });
    } finally {
      setRestoringId(null);
    }
  }, [day, refresh]);

  // Captures, settlement revisions and comparison reports arrive as committed
  // changes; a burst reloads the archive once. Settlement does not depend on
  // any MatchForge forecast.
  const reload = useCoalesced(refresh, 1000);
  useLiveScope("predictions", predictions.checkpoint, { onChange: reload, onReset: reload });

  const sourceItems = predictions.sources;
  const consensus = predictions.consensus;
  const totalSelections = predictions.total ?? predictions.items.length;
  const reviewed = sourceItems.length;
  const tracked = sourceItems.reduce((sum, item) => sum + item.tracked_selections, 0);

  const handleDayChange = (nextDay: string) => {
    setDay(nextDay);
    if (dismissedOpen) void loadDismissed(nextDay, filters.source);
  };
  const updateFilter = (key: keyof FacetFilters, value: string) => {
    if (key === "source" && lockedSource) return;
    if (key === "rivalry") setRivalry(parseRivalryFilter(value));
    else {
      setFilters((current) => ({ ...current, [key]: value }));
      if (key === "source" && dismissedOpen) void loadDismissed(day, value);
    }
  };
  const resetFilters = () => {
    const nextSource = lockedSource ?? "";
    setFilters({ ...EMPTY_FILTERS, source: nextSource });
    setRivalry("");
    if (dismissedOpen) void loadDismissed(day, nextSource);
  };

  return (
    <div className="min-h-screen bg-mf-surface text-mf-ink antialiased">
      <PredictionsHeader status={requestState(predictions)} />
      <main id="main" tabIndex={-1} className="min-h-[calc(100vh-3.5rem)] pt-14">
        <Intro
          lockedSource={lockedSource}
          title={pageTitle}
          subtitle={pageSubtitle}
          onRecoveryCompleted={refresh}
          onImported={lockedSource === "predictz" ? (importedDate) => {
            setDay(importedDate);
            refresh();
          } : undefined}
        />
        <MetricStrip reviewed={reviewed} tracked={tracked} />
        <ExternalSettlementControl day={day} source={filters.source} onCompleted={refresh} />
        <FiltersBar
          day={day}
          today={initialDate}
          filters={filters}
          lockedSource={lockedSource}
          sources={sourceItems}
          count={totalSelections}
          refreshing={predictions.refreshing}
          status={requestState(predictions)}
          onDayChange={handleDayChange}
          onFilterChange={updateFilter}
          onReset={resetFilters}
          onRefresh={refresh}
        />

        <ConsensusResource loading={predictions.loading} unavailable={predictions.consensusUnavailable} rows={consensus} />

        {removalBanner && (
          <div
            role={removalBanner.kind === "error" ? "alert" : "status"}
            className={`mx-auto mt-2 flex max-w-[1720px] flex-wrap items-center justify-between gap-2 rounded-sm border px-4 py-2 text-mf-11 ${mono} ${
              removalBanner.kind === "error"
                ? "border-mf-error/40 bg-rose-950/20 text-mf-error"
                : "border-mf-primary/40 bg-emerald-950/20 text-mf-primary"
            }`}
          >
            <span>{removalBanner.text}</span>
            <div className="flex items-center gap-2">
              {removalBanner.undo && (
                <button
                  type="button"
                  disabled={restoringId === removalBanner.undo.predictionId}
                  onClick={() => void handleRestore(removalBanner.undo!.predictionId, removalBanner.undo!.label)}
                  className="rounded-sm border border-mf-primary/60 bg-mf-primary/15 px-2 py-0.5 text-mf-10 font-semibold text-mf-primary hover:bg-mf-primary/25 disabled:opacity-50"
                >
                  Undo
                </button>
              )}
              <button
                type="button"
                aria-label="Dismiss notification"
                onClick={() => setRemovalBannerState(null)}
                className="text-mf-muted hover:text-mf-ink"
              >
                ×
              </button>
            </div>
          </div>
        )}

        <PredictionTableResource
          day={day}
          predictions={predictions}
          hiddenIds={hiddenIds}
          onDismiss={handleDismiss}
          reset={resetFilters}
        />

        <DismissedPredictionsPanel
          day={day}
          open={dismissedOpen}
          loading={dismissedLoading}
          error={dismissedError}
          items={dismissedItems}
          restoringId={restoringId}
          onToggle={(isOpen) => {
            setDismissedOpen(isOpen);
            if (isOpen) void loadDismissed(day, filters.source);
          }}
          onRestore={(item) => void handleRestore(item.prediction_id, `${item.home_team} vs ${item.away_team}`)}
        />

      </main>
      <PredictionsFooter />
    </div>
  );
}

function ConsensusResource({ loading, unavailable, rows }: {
  loading: boolean;
  unavailable: boolean;
  rows: ExternalConsensus[];
}) {
  if (loading) return null;
  if (unavailable) return <p role="status" className="mx-auto max-w-[1720px] px-4 py-2 text-mf-11 text-mf-muted">Consensus is temporarily unavailable. The selections below are complete.</p>;
  if (rows.length === 0) return null;
  return <Consensus rows={rows} />;
}

type Predictions = ReturnType<typeof usePredictionChunks>;

function PredictionTableResource({
  day,
  predictions,
  hiddenIds,
  onDismiss,
  reset,
}: {
  day: string;
  predictions: Predictions;
  hiddenIds: ReadonlySet<string>;
  onDismiss: (item: ExternalPrediction) => Promise<boolean>;
  reset: () => void;
}) {
  const { loading, error, items } = predictions;
  const visibleItems = useMemo(
    () => (hiddenIds.size === 0 ? items : items.filter((item) => !hiddenIds.has(item.id))),
    [items, hiddenIds],
  );
  let content: ReactNode;
  if (loading) {
    content = <Loading />;
  } else if (error && visibleItems.length === 0) {
    content = <ErrorState label="External selections unavailable" message={error} retry={predictions.retry} />;
  } else if (visibleItems.length === 0) {
    content = <EmptyState day={day} reset={reset} />;
  } else {
    content = <Results day={day} predictions={predictions} items={visibleItems} onDismiss={onDismiss} />;
  }
  return <section className="w-full bg-mf-surface px-4 py-3" aria-label="External prediction records"><div className="mx-auto max-w-[1720px]">{content}</div></section>;
}

function PredictionsHeader({ status }: { status: string }) {
  return (
    <header className="fixed inset-x-0 top-0 z-50 h-14 border-b border-mf-high bg-mf-lowest">
      <div className="flex h-full w-full items-center justify-between px-4">
        <div className="flex min-w-0 items-center gap-5">
          <div className="flex shrink-0 items-center gap-1.5">
            <Link href="/" aria-label="MatchForge home" className="flex items-center"><Logo /></Link>
            <span className={`${mono} hidden rounded-sm border border-mf-line bg-mf-container px-1 py-0.5 text-mf-9 text-mf-outline sm:inline`}>CORE.v4</span>
          </div>
          <nav aria-label="Primary navigation" className="hidden h-14 items-stretch md:flex">
            <HeaderLink href="/">Matches</HeaderLink>
            <HeaderLink href="/performance">Performance</HeaderLink>
            <HeaderLink href="/predictions" current>External Predictions</HeaderLink>
            <HeaderLink href="/admin/data-sync">Admin</HeaderLink>
          </nav>
        </div>

        <div className="flex shrink-0 items-center gap-3">
          <div className={`hidden items-center gap-2 rounded-sm border border-mf-line bg-mf-container px-2 py-1 text-mf-9 uppercase tracking-wider sm:flex ${mono}`}>Selections: {status}</div>
          <div className={`hidden items-center gap-1 text-mf-10 text-mf-muted lg:flex ${mono}`}><span aria-hidden="true">◷</span> {DISPLAY_TIME_ZONE}</div>
          <div className="hidden h-4 w-px bg-mf-high lg:block" />
          <span className="grid h-8 w-8 place-items-center rounded-full bg-mf-primary text-mf-on-primary"><Icon name="person" className="h-[18px] w-[18px]" /><span className="sr-only">Operator profile</span></span>
        </div>
      </div>
    </header>
  );
}

function HeaderLink({ href, current = false, children }: { href: string; current?: boolean; children: ReactNode }) {
  return (
    <Link
      href={href}
      aria-current={current ? "page" : undefined}
      className={`grid place-items-center border-b-2 px-3 font-['Space_Grotesk',system-ui,sans-serif] text-mf-13 font-semibold transition-colors ${current ? "border-mf-primary bg-mf-high text-mf-primary" : "border-transparent text-mf-muted hover:bg-mf-container hover:text-mf-ink"}`}
    >
      {children}
    </Link>
  );
}

function Intro({
  lockedSource,
  title,
  subtitle,
  onRecoveryCompleted,
  onImported,
}: {
  lockedSource?: DedicatedPredictionSource;
  title?: string;
  subtitle?: string;
  onRecoveryCompleted: () => void;
  onImported?: (importedDate: string) => void;
}) {
  const tabs: Array<{ href: string; label: string; active: boolean }> = [
    { href: "/predictions", label: "Overview", active: !lockedSource },
    ...DEDICATED_PREDICTION_SOURCES.map((source) => ({
      href: `/predictions/${source.code}`,
      label: source.label,
      active: lockedSource === source.code,
    })),
  ];
  return (
    <section className="w-full border-b border-mf-high bg-mf-lowest px-4 py-3">
      <div className="mx-auto flex max-w-[1720px] flex-col gap-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
            <h1 className="text-2xl font-semibold tracking-tight">{title ?? "External predictions"}</h1>
            {subtitle && <p className="text-mf-12 text-mf-muted">{subtitle}</p>}
          </div>
          <span
            className={`inline-flex items-center gap-1.5 rounded-sm border border-mf-primary/25 bg-mf-low px-2.5 py-1 text-mf-10 uppercase tracking-wide text-mf-primary ${mono}`}
            title="External selections never change MatchForge forecast probabilities."
          >
            <Icon name="verified" className="h-3.5 w-3.5 shrink-0" />
            <span>Model influence: 0.00%</span>
          </span>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <nav aria-label="External prediction sources" className="flex flex-wrap items-center gap-1.5">
            {tabs.map((tab) => (
              <Link
                key={tab.href}
                href={tab.href}
                aria-current={tab.active ? "page" : undefined}
                className={`rounded-sm border px-2.5 py-1 text-mf-11 font-semibold transition-colors ${mono} ${
                  tab.active
                    ? "border-mf-primary bg-mf-primary/15 text-mf-primary"
                    : "border-mf-high bg-mf-low text-mf-muted hover:border-mf-line hover:text-mf-ink"
                }`}
              >
                {tab.label}
              </Link>
            ))}
          </nav>
          <div className="flex flex-wrap items-center gap-2">
            <ResolveAwaitingReviewsControl source={lockedSource} onCompleted={onRecoveryCompleted} />
            {lockedSource === "predictz" && onImported && <PredictZHtmlImport onImported={onImported} />}
          </div>
        </div>
      </div>
    </section>
  );
}

type PredictZImportResult = {
  prediction_date?: string;
  parsed?: number;
  inserted?: number;
  existing?: number;
  competitions?: string[];
  error?: string;
};

function PredictZHtmlImport({ onImported }: { onImported: (importedDate: string) => void }) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

  const handleFileChange = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setBusy(true);
    setStatus(null);
    try {
      const html = await file.text();
      const response = await fetch("/admin/api/external-sources/predictz/import-html", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ html }),
      });
      const data = (await response.json()) as PredictZImportResult;
      if (!response.ok) {
        setStatus({ kind: "error", text: data.error ?? "Import failed" });
        return;
      }
      const dateLabel = data.prediction_date ?? "selected date";
      const count = data.parsed ?? 0;
      const comps = data.competitions?.length ?? 0;
      const inserted = data.inserted ?? 0;
      const existing = data.existing ?? 0;
      const detail =
        data.inserted !== undefined || data.existing !== undefined
          ? ` (${inserted} new, ${existing} existing)`
          : "";
      setStatus({
        kind: "ok",
        text: `Imported ${count} predictions (${comps} leagues) for ${dateLabel}${detail}`,
      });
      if (data.prediction_date) onImported(data.prediction_date);
    } catch {
      setStatus({ kind: "error", text: "Could not upload PredictZ HTML file" });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-wrap items-center gap-2">
      <input
        ref={inputRef}
        type="file"
        accept=".html,.htm,text/html"
        aria-label="PredictZ HTML file"
        className="sr-only"
        onChange={handleFileChange}
      />
      <button
        type="button"
        disabled={busy}
        aria-label="Import PredictZ HTML"
        onClick={() => inputRef.current?.click()}
        className={`rounded-sm border border-mf-primary/60 bg-mf-primary/15 px-3 py-1 text-mf-11 font-semibold text-mf-primary transition-colors hover:bg-mf-primary/25 disabled:opacity-50 ${mono}`}
      >
        {busy ? "Importing HTML…" : "Import HTML"}
      </button>
      {status && (
        <span className={`text-mf-11 ${mono} ${status.kind === "error" ? "text-mf-error" : "text-mf-primary"}`}>
          {status.text}
        </span>
      )}
    </div>
  );
}

function MetricStrip({ reviewed, tracked }: { reviewed: number; tracked: number }) {
  return (
    <section className="w-full border-b border-mf-high bg-mf-surface px-4 py-3" aria-label="External prediction summary">
      <dl className="mx-auto grid max-w-[1720px] grid-cols-2 gap-4">
        <div className="border-l-2 border-mf-secondary pl-3">
          <dt className={`text-mf-10 uppercase text-mf-muted ${mono}`}>Prediction sources</dt>
          <dd className={`mt-1 text-2xl font-semibold text-mf-ink ${mono}`}>{fmt(reviewed)}</dd>
        </div>
        <div className="border-l-2 border-mf-primary pl-3">
          <dt className={`text-mf-10 uppercase text-mf-muted ${mono}`}>Stored selections</dt>
          <dd className={`mt-1 text-2xl font-semibold text-mf-ink ${mono}`}>{fmt(tracked)}</dd>
        </div>
      </dl>
    </section>
  );
}

function FiltersBar({ day, today, filters, lockedSource, sources, count, refreshing, status, onDayChange, onFilterChange, onReset, onRefresh }: {
  day: string;
  today: string;
  filters: FacetFilters;
  lockedSource?: DedicatedPredictionSource;
  sources: ExternalSourceSummary[];
  count: number;
  refreshing: boolean;
  status: string;
  onDayChange: (day: string) => void;
  onFilterChange: (key: keyof FacetFilters, value: string) => void;
  onReset: () => void;
  onRefresh: () => void;
}) {
  const active = Object.entries(filters).filter(
    (entry): entry is [keyof FacetFilters, string] =>
      entry[1] !== "" && !(lockedSource && entry[0] === "source"),
  );

  return (
    <section className="sticky top-14 z-30 w-full border-b border-mf-high bg-mf-lowest/95 px-4 py-2 backdrop-blur" aria-label="Prediction filters">
      <div className="mx-auto flex max-w-[1720px] flex-col gap-1.5">
        <div className="grid grid-cols-2 items-center gap-1.5 sm:grid-cols-4 md:grid-cols-8 lg:grid-cols-9">
          <div className="col-span-2 flex h-8 min-w-0 items-center rounded-sm border border-mf-high bg-mf-container focus-within:border-mf-secondary">
            <button type="button" onClick={() => onDayChange(addDays(day, -1))} aria-label="Previous day" className="grid h-full w-8 shrink-0 place-items-center border-r border-mf-high text-mf-muted hover:bg-mf-high hover:text-mf-ink"><Icon name="chevron-left" className="h-4 w-4" /></button>
            <Icon name="calendar" className="ml-2 h-4 w-4 shrink-0 text-mf-outline" />
            <label className="min-w-0 flex-1">
              <span className="sr-only">Prediction day</span>
              <input aria-label="Prediction day" type="date" value={day} max={today} onChange={(event) => event.target.value && onDayChange(event.target.value)} className={`h-[30px] w-full min-w-0 border-0 bg-transparent px-2 text-mf-10 text-mf-ink outline-none ${mono}`} />
            </label>
            <button type="button" onClick={() => onDayChange(addDays(day, 1))} aria-label="Next day" disabled={day >= today} className="grid h-full w-8 shrink-0 place-items-center border-l border-mf-high text-mf-muted hover:bg-mf-high hover:text-mf-ink disabled:cursor-not-allowed disabled:opacity-35"><Icon name="chevron-right" className="h-4 w-4" /></button>
          </div>

          <select aria-label="Source" className={control} disabled={Boolean(lockedSource)} value={filters.source} onChange={(event) => onFilterChange("source", event.target.value)}>
            {lockedSource ? <option value={lockedSource}>{DEDICATED_PREDICTION_SOURCES.find((item) => item.code === lockedSource)?.label ?? lockedSource}</option> : <><option value="">All Sources ({sources.length})</option>{sources.map((source) => <option key={source.code} value={source.code}>{source.name}</option>)}</>}
          </select>
          <input aria-label="Continent" className={control} placeholder="All continents" value={filters.continent} onChange={(event) => onFilterChange("continent", event.target.value)} />
          <input aria-label="Country" className={control} placeholder="All countries" value={filters.country} onChange={(event) => onFilterChange("country", event.target.value)} />
          <input aria-label="Competition" className={control} placeholder="All competitions" value={filters.competition} onChange={(event) => onFilterChange("competition", event.target.value)} />
          <select aria-label="Market" className={control} value={filters.market} onChange={(event) => onFilterChange("market", event.target.value)}><option value="">All Markets</option><option value="RESULT_1X2">1X2 Match Result</option><option value="DOUBLE_CHANCE">Double Chance</option><option value="DRAW_NO_BET">Draw No Bet</option><option value="TOTAL_GOALS">Total Goals O/U</option><option value="TEAM_GOALS">Team Goals O/U</option><option value="BTTS">Both Teams To Score</option><option value="TEAM_TO_SCORE">Team to Score</option><option value="CORRECT_SCORE">Correct Score</option><option value="ODD_EVEN_GOALS">Odd/Even Goals</option><option value="EXACT_TOTAL_GOALS">Exact Total Goals</option><option value="EXCLUDED_TOTAL_GOALS">Excluded Number of Goals</option><option value="EXCLUDED_HOME_GOALS">Excluded Number of Goals - Home</option><option value="EXCLUDED_AWAY_GOALS">Excluded Number of Goals - Away</option><option value="GOAL_RANGE">Goal Range</option><option value="WINNING_MARGIN">Winning Margin</option><option value="WIN_EITHER_HALF">Win Either Half</option><option value="WIN_BOTH_HALVES">Win Both Halves</option><option value="HT_FT">Half-Time / Full-Time</option><option value="FIRST_HALF_RESULT">First-Half Result</option><option value="SECOND_HALF_RESULT">Second-Half Result</option><option value="ASIAN_GOAL_HANDICAP">Asian Handicap</option><option value="EUROPEAN_GOAL_HANDICAP">European Handicap</option><option value="CORNERS_TOTAL">Total Corners</option><option value="CARDS_TOTAL">Total Cards</option><option value="YELLOW_CARDS">Yellow Cards</option><option value="RED_CARDS">Red Cards</option><option value="CLEAN_SHEET">Clean Sheet</option><option value="WIN_TO_NIL">Win to Nil</option><option value="RESULT_BTTS">Result & BTTS</option><option value="RESULT_GOALS">Result & Total Goals</option><option value="DOUBLE_CHANCE_BTTS">Double Chance & BTTS</option><option value="DOUBLE_CHANCE_GOALS">Double Chance & Total Goals</option><option value="GOALS_BTTS">Total Goals & BTTS</option><option value="UNMAPPED">Unmapped Provider Market</option></select>
          <select aria-label="Agreement" className={control} value={filters.agreement} onChange={(event) => onFilterChange("agreement", event.target.value)}><option value="">All Statuses</option><option value="AGREES">Agrees</option><option value="WEAK_SUPPORT">Weak support</option><option value="DISAGREES">Disagrees</option><option value="UNABLE_TO_EVALUATE">Unable to evaluate</option></select>
          <div className="col-span-2 flex items-center gap-1 sm:col-span-1">
            <button type="button" aria-label="Reset filters" onClick={onReset} className={`flex h-8 flex-1 items-center justify-center gap-1 rounded-sm bg-mf-high px-2 text-mf-10 text-mf-muted hover:bg-mf-bright ${mono}`}><span aria-hidden="true">↻</span> Reset</button>
            <button type="button" aria-label="Refresh filtered data" title="Refresh filtered data" onClick={onRefresh} className="grid h-8 w-8 shrink-0 place-items-center rounded-sm bg-mf-primary text-mf-on-primary hover:bg-mf-primary-fixed"><Icon name="refresh" className={refreshing ? "h-4 w-4 spinning" : "h-4 w-4"} /></button>
          </div>
        </div>

        <div className="grid grid-cols-2 items-center gap-1.5 sm:grid-cols-4">
          <input type="search" aria-label="Search predictions" placeholder="Search teams, leagues or picks" className={control} maxLength={80} value={filters.search} onChange={(event) => onFilterChange("search", event.target.value)} />
          <select aria-label="Settlement" className={control} value={filters.settlement} onChange={(event) => onFilterChange("settlement", event.target.value)}><option value="">All settlements</option><option value="PENDING">Pending</option><option value="WON">Won</option><option value="LOST">Lost</option><option value="VOID">Void</option></select>
          <select aria-label="Derbies and rivalries" className={control} value={filters.rivalry} onChange={(event) => onFilterChange("rivalry", event.target.value)}>{RIVALRY_FILTER_OPTIONS.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}</select>
        </div>
        <ModelAgreementFilter value={filters.min_probability} onChange={(value) => onFilterChange("min_probability", value)} />
        <div className={`flex flex-wrap items-center justify-between gap-1.5 border-t border-mf-high/50 pt-1.5 text-mf-9 ${mono}`}>
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="mr-1 uppercase tracking-wider text-mf-outline">Active filters:</span>
            <FilterPill label="Date" value={day} onRemove={null} />
            {active.map(([key, value]) => <FilterPill key={key} label={FILTER_LABELS[key]} value={filterDisplay(key, value)} onRemove={() => onFilterChange(key, "")} />)}
            {active.length > 0 && <button type="button" onClick={onReset} className="ml-1 text-mf-outline underline hover:text-mf-ink">Clear all</button>}
          </div>
          <div className="ml-auto flex items-center gap-3">
            <span className="rounded-sm border border-mf-line bg-mf-container px-2 py-0.5"><strong className="text-mf-primary">{fmt(count)}</strong> matching selections</span>
            <span className="flex items-center gap-1 text-mf-outline" aria-live="polite"><span className={`h-2 w-2 rounded-full ${refreshing ? "bg-mf-secondary" : "bg-mf-primary"}`} />Records: {status}</span>
          </div>
        </div>
      </div>
    </section>
  );
}

function FilterPill({ label, value, onRemove }: { label: string; value: string; onRemove: (() => void) | null }) {
  return (
    <span className="inline-flex items-center gap-1 rounded-sm border border-mf-line bg-mf-container px-2 py-0.5">
      <span>{label}:</span><strong className={label === "Date" ? "text-mf-ink" : "text-mf-secondary"}>{value}</strong>
      {onRemove && <button type="button" onClick={onRemove} aria-label={`Remove ${label} filter`} className="ml-1 hover:text-mf-error">×</button>}
    </span>
  );
}

function Consensus({ rows }: { rows: ExternalConsensus[] }) {
  const [expanded, setExpanded] = useState(true);
  return (
    <section
      className={`w-full border-b border-mf-high bg-mf-surface px-4 ${expanded ? "py-3" : "py-2"}`}
      aria-labelledby="consensus-title"
    >
      <div className="mx-auto max-w-[1720px]">
        <header
          className={`flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5 ${expanded ? "mb-1.5 border-b border-mf-high pb-1" : ""}`}
        >
          <div className="flex flex-wrap items-center gap-2">
            <h2 id="consensus-title" className="text-mf-15 font-semibold">Multi-Source External Consensus</h2>
            <span className={`rounded-sm border border-mf-bright bg-mf-high px-1.5 py-0.5 text-mf-9 uppercase text-mf-secondary ${mono}`}>Cluster Evaluation</span>
          </div>
          <div className="flex items-center gap-2 sm:gap-3">
            <span className={`text-mf-9 text-mf-outline ${mono}`}>Threshold: 2+ eligible sources · strict majority</span>
            <button
              type="button"
              aria-expanded={expanded}
              aria-controls={expanded ? "consensus-content" : undefined}
              aria-label={expanded ? "Collapse Multi-Source External Consensus" : "Expand Multi-Source External Consensus"}
              onClick={() => setExpanded((current) => !current)}
              className={`inline-flex shrink-0 items-center gap-1 rounded-sm border border-mf-bright bg-mf-container px-2 py-0.5 text-mf-9 text-mf-muted transition-colors hover:border-mf-secondary hover:text-mf-ink focus-visible:outline-2 focus-visible:outline-mf-secondary ${mono}`}
            >
              <span>{expanded ? "Collapse" : "Expand"}</span>
              <Icon
                name="chevron-down"
                className={`h-3.5 w-3.5 transition-transform duration-200 motion-reduce:transition-none ${expanded ? "rotate-180" : ""}`}
              />
            </button>
          </div>
        </header>

        {expanded && (
          <div id="consensus-content" className="grid grid-cols-1 gap-1.5 lg:grid-cols-3">
            {rows.map((row) => {
              const ratio = Math.round((row.count / row.total) * 100);
              return (
                <article key={row.id} className="rounded-sm border border-mf-high bg-mf-low p-1.5 hover:border-mf-outline/40">
                  <div className="mb-2 flex items-center justify-between gap-2 border-b border-mf-high/60 pb-1"><h3 className="text-mf-15 font-semibold">{row.fixture}</h3><span className={`text-mf-9 text-mf-outline ${mono}`}>{kickoff(row.kickoff)} {DISPLAY_TIME_ZONE}</span></div>
                  <dl className="space-y-1.5 text-mf-11">
                    <div className="flex items-center justify-between gap-2"><dt className="text-mf-muted">{market(row.market)} pick:</dt><dd className={`rounded-sm bg-mf-container px-1.5 py-0.5 font-semibold text-mf-secondary ${mono}`}>{row.selection}</dd></div>
                    <div className="flex items-center justify-between gap-2"><dt className="text-mf-muted">Consensus Ratio:</dt><dd className={`flex items-center gap-1.5 ${mono}`}><span className="h-1.5 w-16 overflow-hidden rounded-full bg-mf-container"><span className={`block h-full ${row.agreement === "AGREES" ? "bg-mf-primary" : "bg-amber-400"}`} style={{ width: `${ratio}%` }} /></span>{row.count} of {row.total} sources ({ratio}%){row.conflicting_sources > 0 && ` · ${row.conflicting_sources} excluded for contradictory picks`}</dd></div>
                    <div className="flex items-center justify-between gap-2 border-t border-mf-high/40 pt-1"><dt className="text-mf-muted">MatchForge Audit:</dt><dd><Badge value={row.agreement} /></dd></div>
                  </dl>
                </article>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}

function Results({
  day,
  predictions,
  items,
  onDismiss,
}: {
  day: string;
  predictions: Predictions;
  items: ExternalPrediction[];
  onDismiss: (item: ExternalPrediction) => Promise<boolean>;
}) {
  const { total, refreshing, loadingMore, hasMore, error, complete } = predictions;
  const body = useRef<HTMLTableSectionElement>(null);
  const [showAll, setShowAll] = useState(false);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [confirmingId, setConfirmingId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const { loadMore } = predictions;
  const nearEnd = useCallback(() => { if (hasMore && !error) void loadMore(); }, [hasMore, error, loadMore]);
  const rows = useWindowedRows(items.length, body, showAll, nearEnd);
  const count = total ?? items.length;
  const confirmDismiss = async (item: ExternalPrediction) => {
    setBusyId(item.id);
    const ok = await onDismiss(item);
    setBusyId(null);
    if (ok) setConfirmingId(null);
  };
  return (
    <div className="overflow-hidden rounded-sm border border-mf-high bg-mf-lowest" aria-busy={refreshing || loadingMore}>
      <div className="overflow-x-auto" tabIndex={0} aria-label="External selection records table">
        <table aria-rowcount={count + 1} className={`w-full min-w-[1180px] border-collapse text-left text-mf-10 ${mono}`}>
          <thead><tr className="h-10 border-b border-mf-high bg-mf-low text-mf-9 font-semibold uppercase tracking-wider text-mf-muted"><TH><span className="flex items-center justify-between">First capture ({DISPLAY_TIME_ZONE})<span aria-hidden="true">↓</span></span></TH><TH>Source Provider</TH><TH>Competition</TH><TH>Fixture / Match</TH><TH className="text-center">Kickoff ({DISPLAY_TIME_ZONE})</TH><TH>Target Market</TH><TH>External Pick</TH><TH className="text-center">Result</TH><TH className="text-center">Settlement</TH><TH className="text-right">MF Prob. (%)</TH><TH className="text-center">Consensus Status</TH><TH className="text-center">Info</TH></tr></thead>
          <tbody ref={body}>
            {rows.before > 0 && <tr aria-hidden="true" style={{ height: rows.before }}><td colSpan={12} /></tr>}
            {items.slice(rows.start, rows.end).map((item, offset) => ({ item, index: rows.start + offset })).map(({ item, index }) => {
              const sourceHref = safeHttpUrl(item.source_page);
              const isExpanded = expandedId === item.id;
              return (
              <Fragment key={item.id}>
              <tr data-row aria-rowindex={index + 2} className={`h-11 border-b border-mf-high/50 transition-colors hover:bg-mf-high/60 ${index % 2 ? "bg-mf-low/40" : "bg-mf-lowest"}`}>
                <TD className="text-mf-outline">{collected(item.collected_at)}</TD>
                <TD>{sourceHref
                  ? <a href={sourceHref} target="_blank" rel="noreferrer" className="font-['Space_Grotesk',system-ui,sans-serif] font-semibold hover:text-mf-secondary">{item.source}<span aria-hidden="true" className="ml-1 text-mf-outline">↗</span><span className="sr-only"> (opens in new tab)</span></a>
                  : <span className="font-['Space_Grotesk',system-ui,sans-serif] font-semibold">{item.source}</span>}</TD>
                <TD className="text-mf-muted">{item.competition || "Not provided"}</TD>
                <TD><strong className="font-['Space_Grotesk',system-ui,sans-serif] text-mf-15 font-semibold">{item.home_team} <span className="font-normal text-mf-outline">vs</span> {item.away_team}</strong>{item.rivalry && <> <RivalryBadge rivalry={item.rivalry} /></>}{item.source_revision_conflict && <p className="text-amber-300">Conflicting picks at the same capture time</p>}{item.fixture_association === "VERIFIED_PROVIDER_ONLY"
                  ? <p className="text-mf-muted">Verified provider fixture</p>
                  : <AssociationSummary item={item} />}</TD>
                <TD className="text-center text-mf-outline">{kickoffTime(item.kickoff_at)}</TD>
                <TD className="text-mf-muted">{market(item.market)}</TD>
                <TD><span className={`rounded-sm border border-mf-bright bg-mf-container px-2 py-0.5 font-semibold ${tone(item.agreement)}`}>{item.selection}</span>
                  {(item.source_odds !== null && item.source_odds !== undefined) && (
                    <span className="ml-1.5 text-mf-9 text-mf-muted">@ {item.source_odds.toFixed(2)}{item.source_bookmaker ? ` · ${item.source_bookmaker}` : ""}</span>
                  )}
                  {typeof item.provider_metadata?.tier === "string" && (
                    <span className="ml-1.5 rounded-sm border border-mf-high bg-mf-low px-1 py-0.5 text-mf-9 uppercase text-mf-muted">{item.provider_metadata.tier}</span>
                  )}
                  {item.provider_metadata?.provenance === "SCORELINE_DERIVED" && (
                    <span
                      className="ml-1.5 rounded-sm border border-mf-bright bg-mf-high px-1 py-0.5 text-mf-9 uppercase text-mf-muted"
                      title={typeof item.provider_metadata?.predicted_scoreline === "string" ? `Derived from Correct Score ${item.provider_metadata.predicted_scoreline}` : "Derived from Correct Score"}
                    >
                      Derived
                    </span>
                  )}</TD>
                <TD className="text-center"><span title={item.result_score_basis ? `Score basis: ${item.result_score_basis}` : undefined}>{item.actual_home_score === null ? "—" : `${item.actual_home_score}–${item.actual_away_score}`}</span></TD>
                <TD className="text-center"><SettlementBadge state={item.settlement_state} title={item.result_provider && item.result_updated_at ? `${item.result_provider} · ${item.result_updated_at}` : undefined} />
                  {item.settlement_verification_reason && <small className="mt-0.5 block text-mf-muted" title={item.settlement_verification_reason}>Verification needed</small>}</TD>
                <TD className={`text-right font-bold ${tone(item.agreement)}`}>{probability(item.matchforge_probability)}</TD>
                <TD className="text-center"><span title={item.comparison_reason?.replaceAll("_", " ").toLowerCase()}><Badge value={item.comparison_status && item.comparison_status !== "READY" ? item.comparison_status : item.agreement} /></span></TD>
                <TD className="text-center">
                  <div className="inline-flex items-center gap-1.5">
                    <button type="button" aria-expanded={isExpanded} onClick={() => setExpandedId(isExpanded ? null : item.id)} className="rounded-sm border border-mf-bright bg-mf-container px-1.5 py-0.5 text-mf-9 text-mf-muted hover:border-mf-secondary hover:text-mf-ink">{isExpanded ? "Hide" : "Details"}</button>
                    {confirmingId === item.id ? (
                      <>
                        <button
                          type="button"
                          disabled={busyId === item.id}
                          aria-label={`Confirm remove ${item.home_team} vs ${item.away_team} from ${day}`}
                          onClick={() => void confirmDismiss(item)}
                          className="rounded-sm border border-mf-error/60 bg-rose-950/30 px-1.5 py-0.5 text-mf-9 font-semibold text-mf-error hover:bg-rose-950/50 disabled:opacity-50"
                        >
                          {busyId === item.id ? "Removing…" : "Confirm"}
                        </button>
                        <button
                          type="button"
                          disabled={busyId === item.id}
                          onClick={() => setConfirmingId(null)}
                          className="rounded-sm border border-mf-high bg-mf-low px-1.5 py-0.5 text-mf-9 text-mf-muted hover:text-mf-ink"
                        >
                          Cancel
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        aria-label={`Remove ${item.home_team} vs ${item.away_team} from ${day}`}
                        title={`Hide this external prediction from ${day} without deleting the canonical fixture or historical records`}
                        onClick={() => setConfirmingId(item.id)}
                        className="rounded-sm border border-mf-high bg-mf-low px-1.5 py-0.5 text-mf-9 text-mf-muted hover:border-mf-error/60 hover:text-mf-error"
                      >
                        Remove from this day
                      </button>
                    )}
                  </div>
                </TD>
              </tr>
              {isExpanded && (
                <tr data-detail-for={item.id} className="border-b border-mf-high/50 bg-[#121622] text-mf-10 text-mf-muted">
                  <td colSpan={12} className="px-4 py-2">
                    <div className="flex flex-wrap gap-x-6 gap-y-1">
                      <span><strong className="text-mf-outline">Date text:</strong> {item.original_date_text || "—"}</span>
                      <span><strong className="text-mf-outline">Match status:</strong> {item.match_status}</span>
                      <span><strong className="text-mf-outline">Result provider:</strong> {item.result_provider ?? "—"}</span>
                      <span><strong className="text-mf-outline">Score basis:</strong> {item.result_score_basis ?? "—"}</span>
                      {item.source_published_at && <span><strong className="text-mf-outline">Published:</strong> {collected(item.source_published_at)}</span>}
                      {item.source_odds !== null && item.source_odds !== undefined && <span><strong className="text-mf-outline">Provider odds:</strong> {item.source_odds.toFixed(2)}{item.source_bookmaker ? ` (${item.source_bookmaker})` : ""}</span>}
                      {typeof item.provider_metadata?.rationale === "string" && <span><strong className="text-mf-outline">Rationale:</strong> {item.provider_metadata.rationale}</span>}
                      {item.provider_metadata?.provenance === "SCORELINE_DERIVED" && (
                        <span>
                          <strong className="text-mf-outline">Provenance:</strong> Scoreline-derived
                          {typeof item.provider_metadata?.predicted_scoreline === "string" ? ` (from ${item.provider_metadata.predicted_scoreline})` : ""}
                        </span>
                      )}
                      {Array.isArray(item.provider_metadata?.derived_conflicts) && item.provider_metadata.derived_conflicts.length > 0 && (
                        <span><strong className="text-mf-outline">Native conflicts preserved:</strong> {item.provider_metadata.derived_conflicts.length}</span>
                      )}
                      {item.comparison_reason && <span><strong className="text-mf-outline">Comparison note:</strong> {item.comparison_reason.replaceAll("_", " ")}</span>}
                    </div>
                  </td>
                </tr>
              )}
              </Fragment>
              );
            })}
            {rows.after > 0 && <tr aria-hidden="true" style={{ height: rows.after }}><td colSpan={12} /></tr>}
          </tbody>
        </table>
      </div>
      <div className={`flex flex-col items-center justify-between gap-2 border-t border-mf-high bg-mf-low px-4 py-1.5 text-mf-9 text-mf-outline sm:flex-row ${mono}`}>
        <span role="status"><strong className="text-mf-ink">{fmt(count)}</strong> matching selections{complete ? "" : ` · ${fmt(items.length)} loaded${loadingMore ? ", loading more…" : ""}`}</span>
        {error && <span role="alert" className="text-mf-error">{predictions.failedOperation === "refresh" ? "Refreshing selections failed" : "Loading more selections failed"}: {error} <button type="button" onClick={predictions.retry} className="underline">Retry</button></span>}
        {hasMore && !loadingMore && !error && <button type="button" onClick={() => void predictions.loadMore()} className="underline">Load more now</button>}
        {(rows.windowed || showAll) && <label className="flex items-center gap-1"><input type="checkbox" checked={showAll} onChange={(event) => setShowAll(event.target.checked)} /> Show every loaded row (for screen readers and printing)</label>}
      </div>
    </div>
  );
}

function DismissedPredictionsPanel({
  day,
  open,
  loading,
  error,
  items,
  restoringId,
  onToggle,
  onRestore,
}: {
  day: string;
  open: boolean;
  loading: boolean;
  error: string | null;
  items: DismissedPrediction[];
  restoringId: string | null;
  onToggle: (open: boolean) => void;
  onRestore: (item: DismissedPrediction) => void;
}) {
  return (
    <section className="w-full bg-mf-surface px-4 pb-4" aria-label="Removed external predictions">
      <div className="mx-auto max-w-[1720px] rounded-sm border border-mf-high bg-mf-lowest px-3 py-2">
        <details open={open} onToggle={(event) => onToggle((event.currentTarget as HTMLDetailsElement).open)}>
          <summary className={`cursor-pointer select-none text-mf-10 font-semibold text-mf-muted hover:text-mf-ink ${mono}`}>
            Removed from this day ({day}){open && !loading ? ` · ${items.length}` : ""}
          </summary>
          <div className="mt-2 space-y-1.5 text-mf-10">
            {loading && <p className="text-mf-muted">Loading removed entries…</p>}
            {error && <p className="text-mf-error">{error}</p>}
            {!loading && !error && items.length === 0 && (
              <p className="text-mf-muted">No external predictions have been removed from {day}.</p>
            )}
            {!loading && !error && items.length > 0 && (
              <ul className="divide-y divide-mf-high/50">
                {items.map((item) => (
                  <li key={item.prediction_id} className="flex flex-wrap items-center justify-between gap-2 py-1.5">
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5">
                      <span className={`font-semibold text-mf-ink ${mono}`}>{item.home_team} vs {item.away_team}</span>
                      <span className="text-mf-muted">{item.source_name} · {item.competition || "No competition"} · {market(item.market)} ({item.selection})</span>
                      <span className="text-mf-outline">{item.reason}</span>
                    </div>
                    <button
                      type="button"
                      disabled={restoringId === item.prediction_id}
                      aria-label={`Restore ${item.home_team} vs ${item.away_team} to ${day}`}
                      onClick={() => onRestore(item)}
                      className={`rounded-sm border border-mf-primary/50 bg-mf-primary/15 px-2 py-0.5 text-mf-9 font-semibold text-mf-primary hover:bg-mf-primary/25 disabled:opacity-50 ${mono}`}
                    >
                      {restoringId === item.prediction_id ? "Restoring…" : "Restore"}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </details>
      </div>
    </section>
  );
}

function PredictionsFooter() {
  return <footer className={`flex w-full flex-col items-center justify-between gap-1 border-t border-mf-high bg-mf-lowest px-4 py-2 text-mf-9 text-mf-outline sm:flex-row ${mono}`}><span>MatchForge Quantitative Football Engine. Institutional Analytical Terminal.</span><span className="flex items-center gap-1"><span className="h-1.5 w-1.5 rounded-full bg-mf-primary" />External evidence isolated</span></footer>;
}

function Badge({ value }: { value: ExternalPrediction["agreement"] | NonNullable<ExternalPrediction["comparison_status"]> }) {
  const classes = value === "AGREES" ? "border-mf-primary/35 bg-emerald-950/30 text-mf-primary" : value === "WEAK_SUPPORT" ? "border-amber-400/35 bg-amber-950/20 text-amber-300" : value === "DISAGREES" ? "border-mf-error/35 bg-rose-950/20 text-mf-error" : "border-mf-outline/40 bg-mf-high text-mf-muted";
  return <span className={`inline-flex whitespace-nowrap rounded-full border px-2.5 py-0.5 text-mf-9 font-semibold ${classes} ${mono}`}><span aria-hidden="true">●</span>&nbsp;{agreement(value)}</span>;
}

function TH({ children, className = "" }: { children: ReactNode; className?: string }) {
  return <th scope="col" className={`whitespace-nowrap border-r border-mf-high/60 px-3 py-2 ${className}`}>{children}</th>;
}

function TD({ children, className = "", title }: { children: ReactNode; className?: string; title?: string }) {
  return <td title={title} className={`whitespace-nowrap border-r border-mf-high/40 px-3 py-2 ${className}`}>{children}</td>;
}

function ErrorState({ label, message, retry }: { label: string; message: string; retry: () => void }) {
  return <div role="alert" className="mx-auto flex max-w-[1720px] items-start justify-between gap-3 rounded-sm border border-mf-error/30 bg-rose-950/15 p-3"><div><strong className="text-mf-error">{label}</strong><p className="text-mf-muted">{message}</p></div><button type="button" onClick={retry} className="rounded-sm bg-mf-high px-3 py-1.5">Retry</button></div>;
}

function Loading() {
  return <div role="status" className="space-y-3 overflow-hidden rounded-sm border border-mf-high bg-mf-lowest p-3"><span className="sr-only">Loading external selections</span><div className="flex justify-between border-b border-mf-high pb-2"><span className="h-4 w-48 animate-pulse rounded-sm bg-mf-high" /><span className="h-4 w-24 animate-pulse rounded-sm bg-mf-high" /></div>{Array.from({ length: 7 }, (_, index) => <div key={index} className="h-8 animate-pulse rounded-sm bg-mf-low" />)}</div>;
}

function EmptyState({ day, reset }: { day: string; reset: () => void }) {
  return <div className="flex min-h-80 flex-col items-center justify-center rounded-sm border border-mf-high bg-mf-lowest p-12 text-center"><span className="grid h-12 w-12 place-items-center rounded-full bg-mf-high"><Icon name="search" className="h-7 w-7 text-mf-outline" /></span><h2 className="mt-3 text-lg font-semibold">No approved external selections</h2><p className="mt-1 max-w-lg text-mf-muted">No external selections match the filters for {day}.</p><div className="mt-4 flex items-center gap-1.5"><button type="button" onClick={reset} className="rounded-sm bg-mf-primary px-3 py-1.5 font-semibold text-mf-on-primary">Reset All Filters</button></div></div>;
}

function buildPredictionQuery(day: string, filters: FacetFilters, omitSource: boolean) {
  const query = new URLSearchParams({ date: day });
  appendFilters(query, filters, omitSource);
  return query.toString();
}

function appendFilters(query: URLSearchParams, filters: FacetFilters, omitSource: boolean) {
  Object.entries(filters).forEach(([key, value]) => {
    if (omitSource && key === "source") return;
    if (value) query.set(key, value);
  });
}


function addDays(value: string, amount: number) {
  const date = new Date(`${value}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + amount);
  return date.toISOString().slice(0, 10);
}

function fmt(value: number) {
  return new Intl.NumberFormat("en-GB").format(value);
}

function probability(value: number | null) {
  return value === null ? "—" : `${(value * 100).toFixed(1)}%`;
}

const captureFormatter = new Intl.DateTimeFormat("en-CA", {
  timeZone: DISPLAY_TIME_ZONE, year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", hour12: false,
});

function collected(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return value;
  return captureFormatter.format(date).replace(",", "");
}

function kickoff(value: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return value;
  return new Intl.DateTimeFormat("en-GB", { timeZone: DISPLAY_TIME_ZONE, day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false }).format(date);
}

const kickoffTimeFormatter = new Intl.DateTimeFormat("en-GB", { timeZone: DISPLAY_TIME_ZONE, hour: "2-digit", minute: "2-digit", hour12: false });

function kickoffTime(value: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return value;
  return kickoffTimeFormatter.format(date);
}

function agreement(value: ExternalPrediction["agreement"] | NonNullable<ExternalPrediction["comparison_status"]>) {
  return value === "UNABLE_TO_EVALUATE" ? "Unable to eval" : status(value);
}

function market(value: string) {
  return ({
    RESULT_1X2: "1X2 Match Result",
    DOUBLE_CHANCE: "Double Chance",
    DRAW_NO_BET: "Draw No Bet",
    TOTAL_GOALS: "Total Goals O/U",
    TEAM_GOALS: "Team Goals O/U",
    BTTS: "Both Teams to Score",
    TEAM_TO_SCORE: "Team to Score",
    CORRECT_SCORE: "Correct Score",
    ODD_EVEN_GOALS: "Odd/Even Goals",
    EXACT_TOTAL_GOALS: "Exact Total Goals",
    EXCLUDED_TOTAL_GOALS: "Excluded Number of Goals",
    EXCLUDED_HOME_GOALS: "Excluded Number of Goals - Home",
    EXCLUDED_AWAY_GOALS: "Excluded Number of Goals - Away",
    GOAL_RANGE: "Goal Range",
    WINNING_MARGIN: "Winning Margin",
    WIN_EITHER_HALF: "Win Either Half",
    WIN_BOTH_HALVES: "Win Both Halves",
    HT_FT: "Half-Time / Full-Time",
    FIRST_HALF_RESULT: "First-Half Result",
    SECOND_HALF_RESULT: "Second-Half Result",
    ASIAN_GOAL_HANDICAP: "Asian Handicap",
    EUROPEAN_GOAL_HANDICAP: "European Handicap",
    CORNERS_TOTAL: "Total Corners",
    CARDS_TOTAL: "Total Cards",
    YELLOW_CARDS: "Yellow Cards",
    RED_CARDS: "Red Cards",
    CLEAN_SHEET: "Clean Sheet",
    WIN_TO_NIL: "Win to Nil",
    RESULT_BTTS: "Result & BTTS",
    RESULT_GOALS: "Result & Total Goals",
    DOUBLE_CHANCE_BTTS: "Double Chance & BTTS",
    DOUBLE_CHANCE_GOALS: "Double Chance & Total Goals",
    GOALS_BTTS: "Total Goals & BTTS",
    UNMAPPED: "Unmapped Provider Market",
  } as Record<string, string>)[value] ?? status(value);
}

function filterDisplay(key: keyof FacetFilters, value: string) {
  if (key === "market") return market(value);
  if (key === "agreement") return agreement(value as ExternalPrediction["agreement"]);
  if (key === "min_probability") return formatMinProbability(value);
  if (key === "rivalry") return RIVALRY_FILTER_OPTIONS.find((option) => option.value === value)?.label ?? value;
  return value;
}

function status(value: string) {
  return value.toLowerCase().replaceAll("_", " ").replace(/^./, (character) => character.toUpperCase());
}

function tone(value: ExternalPrediction["agreement"]) {
  if (value === "AGREES") return "text-mf-primary";
  if (value === "WEAK_SUPPORT") return "text-amber-300";
  if (value === "DISAGREES") return "text-mf-error";
  return "text-mf-outline";
}

function requestState(resource: { loading: boolean; refreshing: boolean; error: string | null; items?: unknown[] }): string {
  if (resource.error) return resource.items?.length ? "Partial" : "Unavailable";
  if (resource.loading) return "Loading";
  return resource.refreshing ? "Refreshing" : "Loaded";
}
