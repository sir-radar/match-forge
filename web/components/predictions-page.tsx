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
import { useResource } from "@/hooks/use-resource";
import { usePredictionChunks } from "@/hooks/use-prediction-chunks";
import { useWindowedRows } from "@/hooks/use-windowed-rows";
import { DISPLAY_TIME_ZONE } from "@/lib/display-date";
import { api } from "@/lib/api";
import { safeHttpUrl } from "@/lib/url";
import { useCoalesced, useLiveScope } from "@/hooks/use-live-events";
import type { ExternalPrediction, ExternalSource, ExternalConsensus, ExternalPredictionChunk } from "@/lib/contracts";
import { AssociationSummary } from "@/components/external-association";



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
const control = "h-8 w-full min-w-0 rounded-sm border border-[#262a34] bg-[#1c1f29] px-2 text-[10px] text-[#dfe2ef] outline-none focus:border-[#7bd0ff]";
const OVERVIEW_EXCLUDED_SOURCES = "soccervital,predictz";

export function PredictionsPage({
  initialDate,
  initialArchive,
  lockedSource,
  pageTitle,
  pageSubtitle,
}: {
  initialDate: string;
  initialArchive?: ExternalPredictionChunk;
  lockedSource?: "soccervital" | "predictz";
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
  const excludeOverviewSources = !lockedSource;
  const predictionQuery = useMemo(() => buildPredictionQuery(day, filters, excludeOverviewSources), [day, filters, excludeOverviewSources]);
  const sourceQuery = useMemo(() => buildSourceQuery(day, filters, excludeOverviewSources), [day, filters, excludeOverviewSources]);
  const loadSources = useCallback(
    (signal: AbortSignal) => api.sources(new URLSearchParams(sourceQuery), signal),
    [sourceQuery],
  );
  const sources = useResource(`external-sources-${sourceQuery}`, loadSources);
  const initialQuery = buildPredictionQuery(
    initialDate,
    { ...EMPTY_FILTERS, source: lockedSource ?? "" },
    excludeOverviewSources,
  );
  // The whole selected scope, read in bounded chunks without page controls.
  const predictions = usePredictionChunks(predictionQuery, initialArchive, initialQuery);
  const { retry: retrySources } = sources;
  const { refresh: refreshPredictions } = predictions;
  const refresh = useCallback(() => {
    retrySources();
    refreshPredictions();
  }, [retrySources, refreshPredictions]);

  // Captures, settlement revisions and comparison reports arrive as committed
  // changes; a burst reloads the archive and sources once. Settlement does not
  // depend on any MatchForge forecast.
  const reload = useCoalesced(refresh, 1000);
  useLiveScope("predictions", predictions.checkpoint, { onChange: reload, onReset: reload });

  const sourceItems = sources.data ?? [];
  const consensus = predictions.consensus;
  const totalSelections = predictions.total ?? predictions.items.length;
  const reviewed = sourceItems.length;
  const tracked = sourceItems.reduce((sum, item) => sum + item.tracked_selections, 0);

  const updateFilter = (key: keyof FacetFilters, value: string) => {
    if (key === "source" && lockedSource) return;
    if (key === "rivalry") setRivalry(parseRivalryFilter(value));
    else setFilters((current) => ({ ...current, [key]: value }));
  };
  const resetFilters = () => {
    setFilters({ ...EMPTY_FILTERS, source: lockedSource ?? "" });
    setRivalry("");
  };

  return (
    <div className="min-h-screen bg-[#0f131c] text-[#dfe2ef] antialiased">
      <PredictionsHeader status={requestState(predictions)} />
      <main id="main" tabIndex={-1} className="min-h-[calc(100vh-3.5rem)] pt-14">
        <Intro
          day={day}
          lockedSource={lockedSource}
          title={pageTitle}
          subtitle={pageSubtitle}
          onImported={lockedSource === "predictz" ? (importedDate) => {
            setDay(importedDate);
            refresh();
          } : undefined}
        />
        <MetricStrip reviewed={reviewed} tracked={tracked} count={totalSelections} />
        <ExternalSettlementControl day={day} source={filters.source} />
        <FiltersBar
          day={day}
          today={initialDate}
          filters={filters}
          lockedSource={lockedSource}
          sources={sourceItems}
          count={totalSelections}
          refreshing={sources.refreshing || predictions.refreshing}
          status={requestState(predictions)}
          onDayChange={setDay}
          onFilterChange={updateFilter}
          onReset={resetFilters}
          onRefresh={refresh}
        />

        <SourceFailure error={sources.error} retry={sources.retry} />
        <ConsensusResource loading={predictions.loading} rows={consensus} />

        <PredictionTableResource day={day} predictions={predictions} reset={resetFilters} />

      </main>
      <PredictionsFooter />
    </div>
  );
}

function SourceFailure({ error, retry }: { error: string | null; retry: () => void }) {
  if (!error) return null;
  return <div className="px-4 pt-3"><ErrorState label="Source registry unavailable" message={error} retry={retry} /></div>;
}

function ConsensusResource({ loading, rows }: {
  loading: boolean;
  rows: ExternalConsensus[];
}) {
  if (loading || rows.length === 0) return null;
  return <Consensus rows={rows} />;
}

type Predictions = ReturnType<typeof usePredictionChunks>;

function PredictionTableResource({ day, predictions, reset }: { day: string; predictions: Predictions; reset: () => void }) {
  const { loading, error, items } = predictions;
  let content: ReactNode;
  if (loading) {
    content = <Loading />;
  } else if (error && items.length === 0) {
    content = <ErrorState label="External selections unavailable" message={error} retry={predictions.retry} />;
  } else if (items.length === 0) {
    content = <EmptyState day={day} reset={reset} />;
  } else {
    content = <Results predictions={predictions} />;
  }
  return <section className="w-full bg-[#0f131c] px-4 py-3" aria-label="External prediction records"><div className="mx-auto max-w-[1720px]">{content}</div></section>;
}

function PredictionsHeader({ status }: { status: string }) {
  return (
    <header className="fixed inset-x-0 top-0 z-50 h-14 border-b border-[#262a34] bg-[#0a0e17]">
      <div className="flex h-full w-full items-center justify-between px-4">
        <div className="flex min-w-0 items-center gap-5">
          <div className="flex shrink-0 items-center gap-1.5">
            <Link href="/" aria-label="MatchForge home" className="flex items-center"><Logo /></Link>
            <span className={`${mono} hidden rounded-sm border border-[#3c4a42] bg-[#1c1f29] px-1 py-0.5 text-[9px] text-[#86948a] sm:inline`}>CORE.v4</span>
          </div>
          <nav aria-label="Primary navigation" className="hidden h-14 items-stretch md:flex">
            <HeaderLink href="/">Matches</HeaderLink>
            <HeaderLink href="/performance">Performance</HeaderLink>
            <HeaderLink href="/predictions" current>External Predictions</HeaderLink>
            <HeaderLink href="/admin/data-sync">Admin</HeaderLink>
          </nav>
        </div>

        <div className="flex shrink-0 items-center gap-3">
          <div className={`hidden items-center gap-2 rounded-sm border border-[#3c4a42] bg-[#1c1f29] px-2 py-1 text-[9px] uppercase tracking-wider sm:flex ${mono}`}>Selections: {status}</div>
          <div className={`hidden items-center gap-1 text-[10px] text-[#bbcabf] lg:flex ${mono}`}><span aria-hidden="true">◷</span> {DISPLAY_TIME_ZONE}</div>
          <div className="hidden h-4 w-px bg-[#262a34] lg:block" />
          <span className="grid h-8 w-8 place-items-center rounded-full bg-[#4edea3] text-[#003824]"><Icon name="person" className="h-[18px] w-[18px]" /><span className="sr-only">Operator profile</span></span>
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
      className={`grid place-items-center border-b-2 px-3 font-['Space_Grotesk',system-ui,sans-serif] text-[13px] font-semibold transition-colors ${current ? "border-[#4edea3] bg-[#262a34] text-[#4edea3]" : "border-transparent text-[#bbcabf] hover:bg-[#1c1f29] hover:text-[#dfe2ef]"}`}
    >
      {children}
    </Link>
  );
}

function Intro({
  day,
  lockedSource,
  title,
  subtitle,
  onImported,
}: {
  day: string;
  lockedSource?: "soccervital" | "predictz";
  title?: string;
  subtitle?: string;
  onImported?: (importedDate: string) => void;
}) {
  const tabs: Array<{ href: string; label: string; active: boolean }> = [
    { href: "/predictions", label: "Overview", active: !lockedSource },
    { href: "/predictions/soccervital", label: "SoccerVital", active: lockedSource === "soccervital" },
    { href: "/predictions/predictz", label: "PredictZ", active: lockedSource === "predictz" },
  ];
  return (
    <section className="w-full border-b border-[#262a34] bg-[#0a0e17] px-4 py-3">
      <div className="mx-auto grid max-w-[1720px] gap-3 lg:grid-cols-[minmax(0,1fr)_520px] lg:items-center">
        <div>
          <div className={`mb-1 flex flex-wrap items-center gap-1 text-[10px] font-semibold tracking-wider ${mono}`}>
            <span className="h-1.5 w-1.5 rounded-full bg-[#7bd0ff]" />
            <span className="uppercase text-[#7bd0ff]">Independent comparison archive</span>
            <span className="text-[#86948a]">/</span>
            <span className="text-[#bbcabf]">VERIFIED_EXTERNAL_EVID_V2</span>
          </div>
          <div className="flex items-baseline gap-3">
            <h1 className="text-2xl font-semibold tracking-tight">{title ?? "External predictions"}</h1>
            <span className={`hidden text-[10px] text-[#86948a] md:inline ${mono}`}>{day}</span>
          </div>
          <p className="mt-1 max-w-3xl text-[12px] leading-5 text-[#bbcabf]">{subtitle ?? "Public selections are cataloged strictly as immutable empirical evidence. They never calibrate, feed, weight, or overwrite MatchForge Poisson goal models or probability densities."}</p>
          <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2">
            <nav aria-label="External prediction sources" className="flex flex-wrap items-center gap-1.5">
              {tabs.map((tab) => (
                <Link
                  key={tab.href}
                  href={tab.href}
                  aria-current={tab.active ? "page" : undefined}
                  className={`rounded-sm border px-2.5 py-1 text-[11px] font-semibold transition-colors ${mono} ${
                    tab.active
                      ? "border-[#4edea3] bg-[#4edea3]/15 text-[#4edea3]"
                      : "border-[#262a34] bg-[#181b25] text-[#bbcabf] hover:border-[#3c4a42] hover:text-[#dfe2ef]"
                  }`}
                >
                  {tab.label}
                </Link>
              ))}
            </nav>
            {lockedSource === "predictz" && onImported && <PredictZHtmlImport onImported={onImported} />}
          </div>
        </div>

        <div className="flex items-center gap-2 rounded-sm border border-[#4edea3]/25 bg-[#181b25] px-3 py-2">
          <Icon name="verified" className="h-5 w-5 text-[#4edea3]" />
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <strong className={`text-[10px] uppercase tracking-wide text-[#4edea3] ${mono}`}>Model influence: 0.00%</strong>
              <span className={`rounded-sm border border-[#4edea3]/30 bg-[#4edea3]/10 px-1.5 py-0.5 text-[9px] uppercase text-[#4edea3] ${mono}`}>Air-gapped</span>
            </div>
            <p className={`mt-0.5 text-[9px] text-[#86948a] ${mono}`}>Strict isolation: external evidence does not alter model probabilities.</p>
          </div>
          <button type="button" disabled title="Proof log is not exposed by the current API" className={`ml-auto flex shrink-0 items-center gap-1 rounded-sm bg-[#262a34] px-2 py-1 text-[9px] text-[#bbcabf] ${mono}`}><Icon name="verified" className="h-3.5 w-3.5 text-[#7bd0ff]" />Proof Log</button>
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
      setStatus({
        kind: "ok",
        text: `Imported ${count} predictions (${comps} leagues) for ${dateLabel}`,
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
        className={`rounded-sm border border-[#4edea3]/60 bg-[#4edea3]/15 px-3 py-1 text-[11px] font-semibold text-[#4edea3] transition-colors hover:bg-[#4edea3]/25 disabled:opacity-50 ${mono}`}
      >
        {busy ? "Importing…" : "Import HTML"}
      </button>
      {status && (
        <span className={`text-[11px] ${mono} ${status.kind === "error" ? "text-[#ffb4ab]" : "text-[#4edea3]"}`}>
          {status.text}
        </span>
      )}
    </div>
  );
}

function MetricStrip({ reviewed, tracked, count }: { reviewed: number; tracked: number; count: number }) {
  return (
    <section className="w-full border-b border-[#262a34] bg-[#0f131c] px-4 py-3" aria-label="External prediction summary">
      <div className="mx-auto grid max-w-[1720px] grid-cols-1 gap-3 sm:grid-cols-3">
        <Metric icon="monitoring" label="Prediction sources" value={fmt(reviewed)} detail="Available filters" footerLabel="Source directory" footerValue={`${fmt(reviewed)} sources`} />
        <Metric icon="table" label="Stored selections" value={fmt(tracked)} detail="Recorded records" footerLabel="Current filters" footerValue={`${fmt(count)} selections`} />
        <Metric icon="verified" label="Model influence" value="0.0%" detail="Immutable isolation" footerLabel="Feedback prevention" footerValue="Zero weight" accent />
      </div>
    </section>
  );
}

function Metric({ icon, label, value, detail, footerLabel, footerValue, accent = false }: {
  icon: "monitoring" | "verified" | "table";
  label: string;
  value: string;
  detail: string;
  footerLabel: string;
  footerValue: string;
  accent?: boolean;
}) {
  return (
    <article className={`flex min-h-28 flex-col justify-between rounded-sm border bg-[#181b25] p-3 ${accent ? "border-[#4edea3]/25" : "border-[#262a34]"}`}>
      <div className={`flex items-center justify-between text-[9px] uppercase tracking-wider ${accent ? "text-[#4edea3]" : "text-[#bbcabf]"} ${mono}`}><span>{label}</span><Icon name={icon} className={`h-[18px] w-[18px] ${accent ? "text-[#4edea3]" : "text-[#7bd0ff]"}`} /></div>
      <div className="mt-2 flex flex-wrap items-baseline gap-1.5"><strong className={`text-2xl font-bold ${accent ? "text-[#4edea3]" : "text-[#dfe2ef]"} ${mono}`}>{value}</strong><span className={`text-[9px] font-semibold ${accent ? "text-[#4edea3]" : "text-[#bbcabf]"} ${mono}`}>{detail}</span></div>
      <div className={`mt-2 flex items-center justify-between border-t border-[#262a34] pt-2 text-[9px] text-[#86948a] ${mono}`}><span>{footerLabel}</span><span className={accent ? "text-[#4edea3]" : "text-[#bbcabf]"}>{footerValue}</span></div>
    </article>
  );
}

function FiltersBar({ day, today, filters, lockedSource, sources, count, refreshing, status, onDayChange, onFilterChange, onReset, onRefresh }: {
  day: string;
  today: string;
  filters: FacetFilters;
  lockedSource?: "soccervital" | "predictz";
  sources: ExternalSource[];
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
    <section className="sticky top-14 z-30 w-full border-b border-[#262a34] bg-[#0a0e17]/95 px-4 py-2 backdrop-blur" aria-label="Prediction filters">
      <div className="mx-auto flex max-w-[1720px] flex-col gap-1.5">
        <div className="grid grid-cols-2 items-center gap-1.5 sm:grid-cols-4 md:grid-cols-8 lg:grid-cols-9">
          <div className="col-span-2 flex h-8 min-w-0 items-center rounded-sm border border-[#262a34] bg-[#1c1f29] focus-within:border-[#7bd0ff]">
            <button type="button" onClick={() => onDayChange(addDays(day, -1))} aria-label="Previous day" className="grid h-full w-8 shrink-0 place-items-center border-r border-[#262a34] text-[#bbcabf] hover:bg-[#262a34] hover:text-[#dfe2ef]"><Icon name="chevron-left" className="h-4 w-4" /></button>
            <Icon name="calendar" className="ml-2 h-4 w-4 shrink-0 text-[#86948a]" />
            <label className="min-w-0 flex-1">
              <span className="sr-only">Prediction day</span>
              <input aria-label="Prediction day" type="date" value={day} max={today} onChange={(event) => event.target.value && onDayChange(event.target.value)} className={`h-[30px] w-full min-w-0 border-0 bg-transparent px-2 text-[10px] text-[#dfe2ef] outline-none ${mono}`} />
            </label>
            <button type="button" onClick={() => onDayChange(addDays(day, 1))} aria-label="Next day" disabled={day >= today} className="grid h-full w-8 shrink-0 place-items-center border-l border-[#262a34] text-[#bbcabf] hover:bg-[#262a34] hover:text-[#dfe2ef] disabled:cursor-not-allowed disabled:opacity-35"><Icon name="chevron-right" className="h-4 w-4" /></button>
          </div>

          <select aria-label="Source" className={control} disabled={Boolean(lockedSource)} value={filters.source} onChange={(event) => onFilterChange("source", event.target.value)}>
            {lockedSource ? <option value={lockedSource}>{lockedSource === "soccervital" ? "SoccerVital" : "PredictZ"}</option> : <><option value="">All Sources ({sources.length})</option>{sources.map((source) => <option key={source.code} value={source.code}>{source.name}</option>)}</>}
          </select>
          <input aria-label="Continent" className={control} placeholder="All continents" value={filters.continent} onChange={(event) => onFilterChange("continent", event.target.value)} />
          <input aria-label="Country" className={control} placeholder="All countries" value={filters.country} onChange={(event) => onFilterChange("country", event.target.value)} />
          <input aria-label="Competition" className={control} placeholder="All competitions" value={filters.competition} onChange={(event) => onFilterChange("competition", event.target.value)} />
          <select aria-label="Market" className={control} value={filters.market} onChange={(event) => onFilterChange("market", event.target.value)}><option value="">All Markets</option><option value="RESULT_1X2">1X2 Match Result</option><option value="TOTAL_GOALS">Total Goals O/U</option><option value="BTTS">Both Teams To Score</option><option value="DOUBLE_CHANCE">Double Chance</option><option value="CORRECT_SCORE">Correct Score</option><option value="UNMAPPED">Unmapped Provider Market</option></select>
          <select aria-label="Agreement" className={control} value={filters.agreement} onChange={(event) => onFilterChange("agreement", event.target.value)}><option value="">All Statuses</option><option value="AGREES">Agrees</option><option value="WEAK_SUPPORT">Weak support</option><option value="DISAGREES">Disagrees</option><option value="UNABLE_TO_EVALUATE">Unable to evaluate</option></select>
          <div className="col-span-2 flex items-center gap-1 sm:col-span-1">
            <button type="button" aria-label="Reset filters" onClick={onReset} className={`flex h-8 flex-1 items-center justify-center gap-1 rounded-sm bg-[#262a34] px-2 text-[10px] text-[#bbcabf] hover:bg-[#353943] ${mono}`}><span aria-hidden="true">↻</span> Reset</button>
            <button type="button" aria-label="Refresh filtered data" onClick={onRefresh} className="grid h-8 w-8 shrink-0 place-items-center rounded-sm bg-[#4edea3] text-[#003824] hover:bg-[#6ffbbe]"><span aria-hidden="true">↻</span></button>
          </div>
        </div>

        <div className="grid grid-cols-2 items-center gap-1.5 sm:grid-cols-4">
          <input type="search" aria-label="Search predictions" placeholder="Search teams, leagues or picks" className={control} maxLength={80} value={filters.search} onChange={(event) => onFilterChange("search", event.target.value)} />
          <select aria-label="Settlement" className={control} value={filters.settlement} onChange={(event) => onFilterChange("settlement", event.target.value)}><option value="">All settlements</option><option value="PENDING">Pending</option><option value="WON">Won</option><option value="LOST">Lost</option><option value="VOID">Void</option></select>
          <select aria-label="Derbies and rivalries" className={control} value={filters.rivalry} onChange={(event) => onFilterChange("rivalry", event.target.value)}>{RIVALRY_FILTER_OPTIONS.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}</select>
        </div>
        <ModelAgreementFilter value={filters.min_probability} onChange={(value) => onFilterChange("min_probability", value)} />
        <div className={`flex flex-wrap items-center justify-between gap-1.5 border-t border-[#262a34]/50 pt-1.5 text-[9px] ${mono}`}>
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="mr-1 uppercase tracking-wider text-[#86948a]">Active filters:</span>
            <FilterPill label="Date" value={day} onRemove={null} />
            {active.map(([key, value]) => <FilterPill key={key} label={FILTER_LABELS[key]} value={filterDisplay(key, value)} onRemove={() => onFilterChange(key, "")} />)}
            <span className="inline-flex items-center gap-1 rounded-sm border border-[#3c4a42] bg-[#1c1f29] px-2 py-0.5"><span>Isolation:</span><strong className="text-[#4edea3]">Zero Weight</strong><span aria-hidden="true">▣</span></span>
            {active.length > 0 && <button type="button" onClick={onReset} className="ml-1 text-[#86948a] underline hover:text-[#dfe2ef]">Clear all</button>}
          </div>
          <div className="ml-auto flex items-center gap-3">
            <span className="rounded-sm border border-[#3c4a42] bg-[#1c1f29] px-2 py-0.5">Showing <strong className="text-[#4edea3]">{fmt(count)}</strong> selections for {day}</span>
            <span className="flex items-center gap-1 text-[#86948a]" aria-live="polite"><span className={`h-2 w-2 rounded-full ${refreshing ? "bg-[#7bd0ff]" : "bg-[#4edea3]"}`} />Records: {status}</span>
          </div>
        </div>
      </div>
    </section>
  );
}

function FilterPill({ label, value, onRemove }: { label: string; value: string; onRemove: (() => void) | null }) {
  return (
    <span className="inline-flex items-center gap-1 rounded-sm border border-[#3c4a42] bg-[#1c1f29] px-2 py-0.5">
      <span>{label}:</span><strong className={label === "Date" ? "text-[#dfe2ef]" : "text-[#7bd0ff]"}>{value}</strong>
      {onRemove && <button type="button" onClick={onRemove} aria-label={`Remove ${label} filter`} className="ml-1 hover:text-[#ffb4ab]">×</button>}
    </span>
  );
}

function Consensus({ rows }: { rows: ExternalConsensus[] }) {
  return (
    <section className="w-full border-b border-[#262a34] bg-[#0f131c] px-4 py-3" aria-labelledby="consensus-title">
      <div className="mx-auto max-w-[1720px]">
        <header className="mb-1.5 flex flex-col justify-between gap-2 border-b border-[#262a34] pb-1 sm:flex-row sm:items-center">
          <div>
            <div className="flex items-center gap-2"><h2 id="consensus-title" className="text-[15px] font-semibold">Multi-Source External Consensus</h2><span className={`rounded-sm border border-[#353943] bg-[#262a34] px-1.5 py-0.5 text-[9px] uppercase text-[#7bd0ff] ${mono}`}>Cluster Evaluation</span></div>
            <p className="mt-0.5 text-[11px] text-[#bbcabf]">Informational only · Source concurrence never increments or calibrates MatchForge generative Poisson matrices.</p>
          </div>
          <span className={`text-[9px] text-[#86948a] ${mono}`}>Threshold: 2+ eligible sources · strict majority</span>
        </header>

        <div className="grid grid-cols-1 gap-1.5 lg:grid-cols-3">
          {rows.map((row) => {
            const ratio = Math.round((row.count / row.total) * 100);
            return (
              <article key={row.id} className="rounded-sm border border-[#262a34] bg-[#181b25] p-1.5 hover:border-[#86948a]/40">
                <div className="mb-2 flex items-center justify-between gap-2 border-b border-[#262a34]/60 pb-1"><h3 className="text-[15px] font-semibold">{row.fixture}</h3><span className={`text-[9px] text-[#86948a] ${mono}`}>{kickoff(row.kickoff)} {DISPLAY_TIME_ZONE}</span></div>
                <dl className="space-y-1.5 text-[11px]">
                  <div className="flex items-center justify-between gap-2"><dt className="text-[#bbcabf]">{market(row.market)} pick:</dt><dd className={`rounded-sm bg-[#1c1f29] px-1.5 py-0.5 font-semibold text-[#7bd0ff] ${mono}`}>{row.selection}</dd></div>
                  <div className="flex items-center justify-between gap-2"><dt className="text-[#bbcabf]">Consensus Ratio:</dt><dd className={`flex items-center gap-1.5 ${mono}`}><span className="h-1.5 w-16 overflow-hidden rounded-full bg-[#1c1f29]"><span className={`block h-full ${row.agreement === "AGREES" ? "bg-[#4edea3]" : "bg-amber-400"}`} style={{ width: `${ratio}%` }} /></span>{row.count} of {row.total} sources ({ratio}%){row.conflicting_sources > 0 && ` · ${row.conflicting_sources} excluded for contradictory picks`}</dd></div>
                  <div className="flex items-center justify-between gap-2 border-t border-[#262a34]/40 pt-1"><dt className="text-[#bbcabf]">MatchForge Audit:</dt><dd><Badge value={row.agreement} /></dd></div>
                </dl>
              </article>
            );
          })}
        </div>
      </div>
    </section>
  );
}

function Results({ predictions }: { predictions: Predictions }) {
  const { items, total, refreshing, loadingMore, hasMore, error, complete } = predictions;
  const body = useRef<HTMLTableSectionElement>(null);
  const [showAll, setShowAll] = useState(false);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const { loadMore } = predictions;
  const nearEnd = useCallback(() => { if (hasMore && !error) void loadMore(); }, [hasMore, error, loadMore]);
  const rows = useWindowedRows(items.length, body, showAll, nearEnd);
  const count = total ?? items.length;
  return (
    <div className="overflow-hidden rounded-sm border border-[#262a34] bg-[#0a0e17]" aria-busy={refreshing || loadingMore}>
      <div className="overflow-x-auto" tabIndex={0} aria-label="External selection records table">
        <table aria-rowcount={count + 1} className={`w-full min-w-[1180px] border-collapse text-left text-[10px] ${mono}`}>
          <thead><tr className="h-10 border-b border-[#262a34] bg-[#181b25] text-[9px] font-semibold uppercase tracking-wider text-[#bbcabf]"><TH><span className="flex items-center justify-between">First capture ({DISPLAY_TIME_ZONE})<span aria-hidden="true">↓</span></span></TH><TH>Source Provider</TH><TH>Competition</TH><TH>Fixture / Match</TH><TH className="text-center">Kickoff ({DISPLAY_TIME_ZONE})</TH><TH>Target Market</TH><TH>External Pick</TH><TH className="text-center">Result</TH><TH className="text-center">Settlement</TH><TH className="text-right">MF Prob. (%)</TH><TH className="text-center">Consensus Status</TH><TH className="text-center">Info</TH></tr></thead>
          <tbody ref={body}>
            {rows.before > 0 && <tr aria-hidden="true" style={{ height: rows.before }}><td colSpan={12} /></tr>}
            {items.slice(rows.start, rows.end).map((item, offset) => ({ item, index: rows.start + offset })).map(({ item, index }) => {
              const sourceHref = safeHttpUrl(item.source_page);
              const isExpanded = expandedId === item.id;
              return (
              <Fragment key={item.id}>
              <tr data-row aria-rowindex={index + 2} className={`h-11 border-b border-[#262a34]/50 transition-colors hover:bg-[#262a34]/60 ${index % 2 ? "bg-[#181b25]/40" : "bg-[#0a0e17]"}`}>
                <TD className="text-[#86948a]">{collected(item.collected_at)}</TD>
                <TD>{sourceHref
                  ? <a href={sourceHref} target="_blank" rel="noreferrer" className="font-['Space_Grotesk',system-ui,sans-serif] font-semibold hover:text-[#7bd0ff]">{item.source}<span aria-hidden="true" className="ml-1 text-[#86948a]">↗</span><span className="sr-only"> (opens in new tab)</span></a>
                  : <span className="font-['Space_Grotesk',system-ui,sans-serif] font-semibold">{item.source}</span>}</TD>
                <TD className="text-[#bbcabf]">{item.competition || "Not provided"}</TD>
                <TD><strong className="font-['Space_Grotesk',system-ui,sans-serif] text-[15px] font-semibold">{item.home_team} <span className="font-normal text-[#86948a]">vs</span> {item.away_team}</strong>{item.rivalry && <> <RivalryBadge rivalry={item.rivalry} /></>}{item.source_revision_conflict && <p className="text-amber-300">Conflicting picks at the same capture time</p>}{item.fixture_association === "VERIFIED_PROVIDER_ONLY"
                  ? <p className="text-[#bbcabf]">Verified provider fixture</p>
                  : <AssociationSummary item={item} />}</TD>
                <TD className="text-center text-[#86948a]">{kickoffTime(item.kickoff_at)}</TD>
                <TD className="text-[#bbcabf]">{market(item.market)}</TD>
                <TD><span className={`rounded-sm border border-[#353943] bg-[#1c1f29] px-2 py-0.5 font-semibold ${tone(item.agreement)}`}>{item.selection}</span></TD>
                <TD className="text-center"><span title={item.result_score_basis ? `Score basis: ${item.result_score_basis}` : undefined}>{item.actual_home_score === null ? "—" : `${item.actual_home_score}–${item.actual_away_score}`}</span></TD>
                <TD className="text-center"><SettlementBadge state={item.settlement_state} title={item.result_provider && item.result_updated_at ? `${item.result_provider} · ${item.result_updated_at}` : undefined} />
                  {item.settlement_verification_reason && <small className="mt-0.5 block text-[#bbcabf]" title={item.settlement_verification_reason}>Verification needed</small>}</TD>
                <TD className={`text-right font-bold ${tone(item.agreement)}`}>{probability(item.matchforge_probability)}</TD>
                <TD className="text-center"><span title={item.comparison_reason?.replaceAll("_", " ").toLowerCase()}><Badge value={item.comparison_status && item.comparison_status !== "READY" ? item.comparison_status : item.agreement} /></span></TD>
                <TD className="text-center"><button type="button" aria-expanded={isExpanded} onClick={() => setExpandedId(isExpanded ? null : item.id)} className="rounded-sm border border-[#353943] bg-[#1c1f29] px-1.5 py-0.5 text-[9px] text-[#bbcabf] hover:border-[#7bd0ff] hover:text-[#dfe2ef]">{isExpanded ? "Hide" : "Details"}</button></TD>
              </tr>
              {isExpanded && (
                <tr data-detail-for={item.id} className="border-b border-[#262a34]/50 bg-[#121622] text-[10px] text-[#bbcabf]">
                  <td colSpan={12} className="px-4 py-2">
                    <div className="flex flex-wrap gap-x-6 gap-y-1">
                      <span><strong className="text-[#86948a]">Date text:</strong> {item.original_date_text || "—"}</span>
                      <span><strong className="text-[#86948a]">Match status:</strong> {item.match_status}</span>
                      <span><strong className="text-[#86948a]">Result provider:</strong> {item.result_provider ?? "—"}</span>
                      <span><strong className="text-[#86948a]">Score basis:</strong> {item.result_score_basis ?? "—"}</span>
                      {item.comparison_reason && <span><strong className="text-[#86948a]">Comparison note:</strong> {item.comparison_reason.replaceAll("_", " ")}</span>}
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
      <div className={`flex flex-col items-center justify-between gap-2 border-t border-[#262a34] bg-[#181b25] px-4 py-1.5 text-[9px] text-[#86948a] sm:flex-row ${mono}`}>
        <span role="status"><strong className="text-[#dfe2ef]">{fmt(count)}</strong> matching selections{complete ? "" : ` · ${fmt(items.length)} loaded${loadingMore ? ", loading more…" : ""}`}</span>
        {error && <span role="alert" className="text-[#ffb4ab]">{predictions.failedOperation === "refresh" ? "Refreshing selections failed" : "Loading more selections failed"}: {error} <button type="button" onClick={predictions.retry} className="underline">Retry</button></span>}
        {hasMore && !loadingMore && !error && <button type="button" onClick={() => void predictions.loadMore()} className="underline">Load more now</button>}
        {(rows.windowed || showAll) && <label className="flex items-center gap-1"><input type="checkbox" checked={showAll} onChange={(event) => setShowAll(event.target.checked)} /> Show every loaded row (for screen readers and printing)</label>}
      </div>
    </div>
  );
}

function PredictionsFooter() {
  return <footer className={`flex w-full flex-col items-center justify-between gap-1 border-t border-[#262a34] bg-[#0a0e17] px-4 py-2 text-[9px] text-[#86948a] sm:flex-row ${mono}`}><span>MatchForge Quantitative Football Engine. Institutional Analytical Terminal.</span><span className="flex items-center gap-1"><span className="h-1.5 w-1.5 rounded-full bg-[#4edea3]" />External evidence isolated</span></footer>;
}

function Badge({ value }: { value: ExternalPrediction["agreement"] | NonNullable<ExternalPrediction["comparison_status"]> }) {
  const classes = value === "AGREES" ? "border-[#4edea3]/35 bg-emerald-950/30 text-[#4edea3]" : value === "WEAK_SUPPORT" ? "border-amber-400/35 bg-amber-950/20 text-amber-300" : value === "DISAGREES" ? "border-[#ffb4ab]/35 bg-rose-950/20 text-[#ffb4ab]" : "border-[#86948a]/40 bg-[#262a34] text-[#bbcabf]";
  return <span className={`inline-flex whitespace-nowrap rounded-full border px-2.5 py-0.5 text-[9px] font-semibold ${classes} ${mono}`}><span aria-hidden="true">●</span>&nbsp;{agreement(value)}</span>;
}

function TH({ children, className = "" }: { children: ReactNode; className?: string }) {
  return <th scope="col" className={`whitespace-nowrap border-r border-[#262a34]/60 px-3 py-2 ${className}`}>{children}</th>;
}

function TD({ children, className = "", title }: { children: ReactNode; className?: string; title?: string }) {
  return <td title={title} className={`whitespace-nowrap border-r border-[#262a34]/40 px-3 py-2 ${className}`}>{children}</td>;
}

function ErrorState({ label, message, retry }: { label: string; message: string; retry: () => void }) {
  return <div role="alert" className="mx-auto flex max-w-[1720px] items-start justify-between gap-3 rounded-sm border border-[#ffb4ab]/30 bg-rose-950/15 p-3"><div><strong className="text-[#ffb4ab]">{label}</strong><p className="text-[#bbcabf]">{message}</p></div><button type="button" onClick={retry} className="rounded-sm bg-[#262a34] px-3 py-1.5">Retry</button></div>;
}

function Loading() {
  return <div role="status" className="space-y-3 overflow-hidden rounded-sm border border-[#262a34] bg-[#0a0e17] p-3"><span className="sr-only">Loading external selections</span><div className="flex justify-between border-b border-[#262a34] pb-2"><span className="h-4 w-48 animate-pulse rounded-sm bg-[#262a34]" /><span className="h-4 w-24 animate-pulse rounded-sm bg-[#262a34]" /></div>{Array.from({ length: 7 }, (_, index) => <div key={index} className="h-8 animate-pulse rounded-sm bg-[#181b25]" />)}</div>;
}

function EmptyState({ day, reset }: { day: string; reset: () => void }) {
  return <div className="flex min-h-80 flex-col items-center justify-center rounded-sm border border-[#262a34] bg-[#0a0e17] p-12 text-center"><span className="grid h-12 w-12 place-items-center rounded-full bg-[#262a34]"><Icon name="search" className="h-7 w-7 text-[#86948a]" /></span><h2 className="mt-3 text-lg font-semibold">No approved external selections</h2><p className="mt-1 max-w-lg text-[#bbcabf]">No external selections match the filters for {day}.</p><div className="mt-4 flex items-center gap-1.5"><button type="button" onClick={reset} className="rounded-sm bg-[#4edea3] px-3 py-1.5 font-semibold text-[#003824]">Reset All Filters</button></div></div>;
}

function buildPredictionQuery(day: string, filters: FacetFilters, excludeOverviewSources: boolean) {
  const query = new URLSearchParams({ date: day });
  if (excludeOverviewSources) query.set("exclude_sources", OVERVIEW_EXCLUDED_SOURCES);
  appendFilters(query, filters);
  return query.toString();
}

function buildSourceQuery(day: string, filters: FacetFilters, excludeOverviewSources: boolean) {
  const query = new URLSearchParams({ date_from: day, date_to: day });
  if (excludeOverviewSources) query.set("exclude_sources", OVERVIEW_EXCLUDED_SOURCES);
  appendFilters(query, filters);
  return query.toString();
}

function appendFilters(query: URLSearchParams, filters: FacetFilters) {
  Object.entries(filters).forEach(([key, value]) => {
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
  return ({ RESULT_1X2: "1X2 Match Result", DOUBLE_CHANCE: "Double Chance", TOTAL_GOALS: "Total Goals O/U", BTTS: "Both Teams to Score", CORRECT_SCORE: "Correct Score", UNMAPPED: "Unmapped Provider Market" } as Record<string, string>)[value] ?? status(value);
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
  if (value === "AGREES") return "text-[#4edea3]";
  if (value === "WEAK_SUPPORT") return "text-amber-300";
  if (value === "DISAGREES") return "text-[#ffb4ab]";
  return "text-[#86948a]";
}

function requestState(resource: { loading: boolean; refreshing: boolean; error: string | null; items?: unknown[] }): string {
  if (resource.error) return resource.items?.length ? "Partial" : "Unavailable";
  if (resource.loading) return "Loading";
  return resource.refreshing ? "Refreshing" : "Loaded";
}
