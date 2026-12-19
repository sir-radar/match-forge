"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError } from "@/lib/api";
import type { ProviderCoverageResponse } from "@/lib/contracts";
import { defaultProviderCoverageFromDate } from "@/lib/display-date";
import { useCoalesced, useLiveScope } from "@/hooks/use-live-events";
import { countLabel, formatTime, PROVIDER_LABELS, STATUS_LABELS } from "@/lib/sync-labels";

export type ProviderCoverageTabId = "overview" | "gaps" | "activity" | "improvements";

export type ProviderCoverageInitialFilters = {
  gapType?: string;
  status?: string;
  competition?: string;
  country?: string;
  sort?: string;
  page?: number;
};

type Props = {
  initialDate: string;
  initialData?: ProviderCoverageResponse;
  initialTab?: ProviderCoverageTabId;
  initialFilters?: ProviderCoverageInitialFilters;
};

export function ProviderCoverageCenter({
  initialDate,
  initialData,
  initialTab = "overview",
  initialFilters,
}: Props) {
  const [provider, setProvider] = useState(initialData?.scope.provider ?? "all");
  const [fromDate, setFromDate] = useState(initialData?.scope.from_date ?? defaultProviderCoverageFromDate(initialDate));
  const [toDate, setToDate] = useState(initialData?.scope.to_date ?? initialDate);
  const [gapType, setGapType] = useState(initialFilters?.gapType ?? "");
  const [status, setStatus] = useState(initialFilters?.status ?? "");
  const [competition, setCompetition] = useState(initialFilters?.competition ?? "");
  const [country, setCountry] = useState(initialFilters?.country ?? "");
  const [sort, setSort] = useState(initialFilters?.sort ?? "last_seen_desc");
  const [page, setPage] = useState(initialFilters?.page ?? 1);
  const [tab, setTab] = useState<ProviderCoverageTabId>(initialTab);
  const [data, setData] = useState<ProviderCoverageResponse | null>(initialData ?? null);
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [expandedGap, setExpandedGap] = useState<string | null>(null);
  const skipInitialLoad = useRef(Boolean(initialData));

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const query = new URLSearchParams({
        provider,
        from_date: fromDate,
        to_date: toDate,
        sort,
        page: String(page),
        page_size: "25",
      });
      if (gapType) query.set("gap_type", gapType);
      if (status) query.set("status", status);
      if (competition.trim()) query.set("competition", competition.trim());
      if (country.trim()) query.set("country", country.trim());
      const next = await api.providerCoverage(query);
      setData(next);
      setError(null);
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.message : "Coverage data could not be loaded.");
    } finally {
      setLoading(false);
    }
  }, [provider, fromDate, toDate, gapType, status, competition, country, sort, page]);

  useEffect(() => {
    if (skipInitialLoad.current) {
      skipInitialLoad.current = false;
      return;
    }
    void load();
  }, [load]);

  const reload = useCoalesced(() => {
    void load();
  }, 4000);

  useLiveScope("admin:sync", data?.checkpoint ?? "", {
    onChange: (event) => {
      if (event.entity_type === "sync_run") reload();
    },
    onReset: () => reload(),
    onResume: () => {
      void load();
    },
  });

  const selectedProvider = useMemo(
    () => data?.providers.find((item) => item.code === provider) ?? null,
    [data, provider],
  );
  const { auditDisabledReason, repairDisabledReason, retryDisabledReason } = getDisabledReasons(provider, selectedProvider);

  const triggerAction = async (kind: "audit" | "repair" | "retry") => {
    setSubmitting(kind);
    setActionNotice(null);
    setError(null);
    const body: Record<string, string> = {
      provider,
      from_date: fromDate,
      date: toDate,
    };
    if (kind === "audit") {
      if (country.trim()) body.country = country.trim();
      if (competition.trim()) body.competition = competition.trim();
    }
    try {
      const run =
        kind === "audit"
          ? await api.runCoverageAudit(body)
          : kind === "repair"
            ? await api.repairCoverageGaps(body)
            : await api.retryRecoverableMappings(body);
      setActionNotice(`Queued ${run.sync_type} (${run.run_id}, ${STATUS_LABELS[run.status]}).`);
      void load();
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.message : "Operation could not be started.");
    } finally {
      setSubmitting(null);
    }
  };

  const resetFilters = () => {
    setGapType("");
    setStatus("");
    setCompetition("");
    setCountry("");
    setSort("last_seen_desc");
    setPage(1);
  };

  const totalPages = data ? Math.max(1, Math.ceil(data.gaps.total / data.gaps.page_size)) : 1;

  return (
    <section className="coverage-panel" aria-labelledby="provider-coverage-center-heading">
      <CoverageHeader
        data={data}
        loading={loading}
        submitting={submitting}
        auditDisabledReason={auditDisabledReason}
        repairDisabledReason={repairDisabledReason}
        retryDisabledReason={retryDisabledReason}
        onTrigger={(kind) => void triggerAction(kind)}
        onRefresh={() => void load()}
      />

      <CoverageFilterStrip
        providers={data?.providers ?? []}
        provider={provider}
        fromDate={fromDate}
        toDate={toDate}
        gapType={gapType}
        status={status}
        competition={competition}
        country={country}
        onProviderChange={(v) => { setProvider(v); setPage(1); }}
        onFromDateChange={(v) => { setFromDate(v); setPage(1); }}
        onToDateChange={(v) => { setToDate(v); setPage(1); }}
        onGapTypeChange={(v) => { setGapType(v); setPage(1); }}
        onStatusChange={(v) => { setStatus(v); setPage(1); }}
        onCompetitionChange={(v) => { setCompetition(v); setPage(1); }}
        onCountryChange={(v) => { setCountry(v); setPage(1); }}
        onReset={resetFilters}
      />

      {(repairDisabledReason || retryDisabledReason || auditDisabledReason) && selectedProvider && (
        <p className="px-3 pb-2 text-xs text-muted-foreground">
          {auditDisabledReason ?? repairDisabledReason ?? retryDisabledReason}
        </p>
      )}
      {actionNotice && <p role="status" className="px-3 pb-2 text-xs font-medium">{actionNotice}</p>}
      {error && <p role="alert" className="px-3 pb-2 text-xs text-red-700">{error}</p>}

      <div className="flex flex-wrap gap-2 border-y px-3 py-2 text-xs" role="tablist">
        {(
          [
            ["overview", "A. Coverage Overview"],
            ["gaps", `B. Coverage Gaps (${data?.gaps.total ?? 0})`],
            ["activity", "C. Live Activity"],
            ["improvements", `D. Improvements (${data?.improvements.length ?? 0})`],
          ] as [ProviderCoverageTabId, string][]
        ).map(([id, label]) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={tab === id}
            className={`border px-3 py-1 ${tab === id ? "font-semibold underline" : ""}`}
            onClick={() => setTab(id)}
          >
            {label}
          </button>
        ))}
      </div>

      {data && tab === "overview" && <CoverageOverviewTab overview={data.overview} />}
      {data && tab === "gaps" && (
        <CoverageGapsTab
          gaps={data.gaps}
          page={page}
          totalPages={totalPages}
          expandedGap={expandedGap}
          onToggleGap={(gapId) => setExpandedGap(expandedGap === gapId ? null : gapId)}
          onPageChange={setPage}
        />
      )}
      {data && tab === "activity" && <CoverageActivityTab activity={data.activity} />}
      {data && tab === "improvements" && <CoverageImprovementsTab improvements={data.improvements} />}
    </section>
  );
}

type ProviderInfo = ProviderCoverageResponse["providers"][number];

function getDisabledReasons(provider: string, selectedProvider: ProviderInfo | null) {
  const auditDisabledReason =
    provider !== "all" && selectedProvider && selectedProvider.capabilities.coverage_audit === false
      ? `Coverage audit is unsupported for ${selectedProvider.name}.`
      : undefined;

  const restrictedText = selectedProvider && !selectedProvider.permitted
    ? `${selectedProvider.name} is restricted (${selectedProvider.fetch_permission}/${selectedProvider.canonical_permission}).`
    : undefined;

  const repairDisabledReason =
    provider === "all"
      ? "Select a specific permitted provider (e.g. Soccerway) to run gap repair."
      : restrictedText ?? (selectedProvider && selectedProvider.capabilities.gap_repair === false
          ? `Gap repair is not yet supported for ${selectedProvider.name}.`
          : undefined);

  const retryDisabledReason =
    provider === "all"
      ? "Select a specific permitted provider to retry recoverable mappings."
      : restrictedText ?? (selectedProvider && selectedProvider.capabilities.retry_mappings === false
          ? `Mapping retry is unsupported for ${selectedProvider.name}.`
          : undefined);

  return { auditDisabledReason, repairDisabledReason, retryDisabledReason };
}

function CoverageHeader({
  data,
  loading,
  submitting,
  auditDisabledReason,
  repairDisabledReason,
  retryDisabledReason,
  onTrigger,
  onRefresh,
}: {
  data: ProviderCoverageResponse | null;
  loading: boolean;
  submitting: string | null;
  auditDisabledReason?: string;
  repairDisabledReason?: string;
  retryDisabledReason?: string;
  onTrigger: (kind: "audit" | "repair" | "retry") => void;
  onRefresh: () => void;
}) {
  const actions: Array<{ kind: "audit" | "repair" | "retry"; busy: string; idle: string; disabledReason?: string }> = [
    { kind: "audit", busy: "Starting audit…", idle: "Run Coverage Audit", disabledReason: auditDisabledReason },
    { kind: "repair", busy: "Starting repair…", idle: "Repair Coverage Gaps", disabledReason: repairDisabledReason },
    { kind: "retry", busy: "Starting retry…", idle: "Retry Recoverable Mappings", disabledReason: retryDisabledReason },
  ];
  return (
    <header className="flex flex-wrap items-center justify-between gap-2">
      <div>
        <h2 id="provider-coverage-center-heading">Coverage Integrity Center</h2>
        <p className="text-xs text-muted-foreground">
          {data ? `Snapshot ${formatTime(data.scope.snapshot_at)} (${data.scope.timezone})` : "Loading coverage state…"}
        </p>
      </div>
      <div className="flex flex-wrap gap-2">
        {actions.map((action) => (
          <button
            key={action.kind}
            type="button"
            className="min-h-8 border px-3 text-xs font-semibold disabled:opacity-40"
            disabled={loading || submitting !== null || Boolean(action.disabledReason)}
            title={action.disabledReason}
            onClick={() => onTrigger(action.kind)}
          >
            {submitting === action.kind ? action.busy : action.idle}
          </button>
        ))}
        <button type="button" className="min-h-8 border px-3 text-xs" disabled={loading} onClick={onRefresh}>
          {loading ? "Refreshing…" : "Refresh"}
        </button>
      </div>
    </header>
  );
}

function CoverageFilterStrip({
  providers,
  provider,
  fromDate,
  toDate,
  gapType,
  status,
  competition,
  country,
  onProviderChange,
  onFromDateChange,
  onToDateChange,
  onGapTypeChange,
  onStatusChange,
  onCompetitionChange,
  onCountryChange,
  onReset,
}: {
  providers: ProviderInfo[];
  provider: string;
  fromDate: string;
  toDate: string;
  gapType: string;
  status: string;
  competition: string;
  country: string;
  onProviderChange: (value: string) => void;
  onFromDateChange: (value: string) => void;
  onToDateChange: (value: string) => void;
  onGapTypeChange: (value: string) => void;
  onStatusChange: (value: string) => void;
  onCompetitionChange: (value: string) => void;
  onCountryChange: (value: string) => void;
  onReset: () => void;
}) {
  return (
    <div className="filter-strip items-end px-3 pb-2" role="group" aria-label="Coverage scope and filters">
      <label>
        Provider
        <select aria-label="Provider" value={provider} onChange={(e) => onProviderChange(e.target.value)}>
          <option value="all">All Providers</option>
          {providers.map((p) => (
            <option key={p.code} value={p.code}>
              {PROVIDER_LABELS[p.code] ?? p.name}
              {!p.permitted ? ` (${p.fetch_permission === "NONE" ? "Suspended/Disabled" : p.canonical_permission})` : ""}
            </option>
          ))}
        </select>
      </label>
      <label>
        From
        <input aria-label="From date" type="date" value={fromDate} onChange={(e) => onFromDateChange(e.target.value)} />
      </label>
      <label>
        To
        <input aria-label="To date" type="date" value={toDate} onChange={(e) => onToDateChange(e.target.value)} />
      </label>
      <label>
        Gap type
        <select aria-label="Gap type" value={gapType} onChange={(e) => onGapTypeChange(e.target.value)}>
          <option value="">All types</option>
          <option value="CANONICAL_MISSING_PROVIDER">Canonical missing provider</option>
          <option value="HELD_RECONCILIATION">Held reconciliation</option>
          <option value="INCORRECT_MAPPING">Incorrect mapping</option>
          <option value="MISSING_COMPETITION">Missing competition</option>
          <option value="LISTED_NOT_ACQUIRED">Listed not acquired</option>
        </select>
      </label>
      <label>
        Status
        <select aria-label="Gap status" value={status} onChange={(e) => onStatusChange(e.target.value)}>
          <option value="">All statuses</option>
          <option value="QUEUED">Queued</option>
          <option value="INVESTIGATING">Investigating</option>
          <option value="RETRYING">Retrying</option>
          <option value="AWAITING_EVIDENCE">Awaiting evidence</option>
          <option value="BLOCKED">Blocked</option>
          <option value="RECOVERED">Recovered</option>
          <option value="COVERAGE_UNKNOWN">Coverage unknown</option>
          <option value="CONFIRMED_NOT_COVERED">Confirmed not covered</option>
        </select>
      </label>
      <label>
        Competition
        <input
          aria-label="Competition"
          type="text"
          placeholder="Filter competition…"
          value={competition}
          onChange={(e) => onCompetitionChange(e.target.value)}
        />
      </label>
      <label>
        Country
        <input
          aria-label="Country"
          type="text"
          placeholder="Filter country…"
          value={country}
          onChange={(e) => onCountryChange(e.target.value)}
        />
      </label>
      <button type="button" className="min-h-8 border px-3 text-xs" onClick={onReset}>
        Reset filters
      </button>
    </div>
  );
}

function CoverageOverviewTab({ overview }: { overview: ProviderCoverageResponse["overview"] }) {
  return (
    <div className="space-y-3 p-3 text-xs">
      <dl className="grid grid-cols-2 gap-2 md:grid-cols-6">
        <div><dt>Reference canonical</dt><dd>{countLabel(overview.all_providers.reference_canonical_count)}</dd></div>
        <div><dt>Any provider mapped</dt><dd>{countLabel(overview.all_providers.any_provider_mapped_count)}{overview.all_providers.reference_coverage_pct != null ? ` (${overview.all_providers.reference_coverage_pct.toFixed(1)}%)` : ""}</dd></div>
        <div><dt>Unmapped canonical</dt><dd>{countLabel(overview.all_providers.unmapped_canonical_count)}</dd></div>
        <div><dt>Open gaps</dt><dd>{countLabel(overview.all_providers.open_gaps_count)}</dd></div>
        <div><dt>Verified recovered</dt><dd>{countLabel(overview.all_providers.recovered_count)}</dd></div>
        <div><dt>Registered providers</dt><dd>{countLabel(overview.all_providers.providers_count)}</dd></div>
      </dl>

      {overview.providers.length === 0 ? (
        <p className="text-muted-foreground">No coverage records are available for the selected scope.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left">
            <thead>
              <tr className="border-b">
                <th className="py-1.5 pr-3">Provider</th>
                <th className="py-1.5 pr-3">Permission</th>
                <th className="py-1.5 pr-3">Source</th>
                <th className="py-1.5 pr-3">Acquired</th>
                <th className="py-1.5 pr-3">Mapped (of acquired)</th>
                <th className="py-1.5 pr-3">Canonical coverage</th>
                <th className="py-1.5 pr-3">Competitions</th>
                <th className="py-1.5 pr-3">Recoverable</th>
                <th className="py-1.5 pr-3">Blocked / Unknown</th>
                <th className="py-1.5 pr-3">Incorrect</th>
                <th className="py-1.5">Last audit</th>
              </tr>
            </thead>
            <tbody>
              {overview.providers.map((row) => (
                <tr key={row.provider} className="border-b last:border-b-0">
                  <td className="py-1.5 pr-3 font-medium">{PROVIDER_LABELS[row.provider] ?? row.name}</td>
                  <td className="py-1.5 pr-3">{row.permitted ? "Permitted" : `${row.fetch_permission}/${row.canonical_permission}`}</td>
                  <td className="py-1.5 pr-3">{row.source_count === null ? "Unknown" : countLabel(row.source_count)}</td>
                  <td className="py-1.5 pr-3">{countLabel(row.acquired_count)}{row.acquisition_pct != null ? ` (${row.acquisition_pct.toFixed(1)}%)` : ""}</td>
                  <td className="py-1.5 pr-3">{countLabel(row.mapped_count)}{row.mapping_pct != null ? ` (${row.mapping_pct.toFixed(1)}% of ${countLabel(row.acquired_count)})` : " (N/A)"}</td>
                  <td className="py-1.5 pr-3">{countLabel(row.canonical_mapped_count)} / {countLabel(row.reference_canonical_count)}{row.reference_coverage_pct != null ? ` (${row.reference_coverage_pct.toFixed(1)}%)` : ""}</td>
                  <td className="py-1.5 pr-3">{countLabel(row.competition_mapped)} / {countLabel(row.competition_total)}</td>
                  <td className="py-1.5 pr-3">{countLabel(row.recoverable_gaps)}</td>
                  <td className="py-1.5 pr-3">{countLabel(row.blocked_count)} / {countLabel(row.unknown_count)}</td>
                  <td className="py-1.5 pr-3">{countLabel(row.incorrect_mapping_count)}</td>
                  <td className="py-1.5">{row.last_audit_at ? `${formatTime(row.last_audit_at)} (${row.last_duration_seconds?.toFixed(1) ?? "?"}s)` : "Never"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function CoverageGapsTab({
  gaps,
  page,
  totalPages,
  expandedGap,
  onToggleGap,
  onPageChange,
}: {
  gaps: ProviderCoverageResponse["gaps"];
  page: number;
  totalPages: number;
  expandedGap: string | null;
  onToggleGap: (gapId: string) => void;
  onPageChange: (updater: (p: number) => number) => void;
}) {
  return (
    <div className="space-y-2 p-3 text-xs">
      {gaps.items.length === 0 ? (
        <p>No coverage gaps match the current filters.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left">
            <thead>
              <tr className="border-b">
                <th className="py-1.5 pr-3">Matchday</th>
                <th className="py-1.5 pr-3">Provider</th>
                <th className="py-1.5 pr-3">Type</th>
                <th className="py-1.5 pr-3">Competition</th>
                <th className="py-1.5 pr-3">Status</th>
                <th className="py-1.5 pr-3">Failure reason</th>
                <th className="py-1.5 pr-3">Next action</th>
                <th className="py-1.5">Attempts</th>
              </tr>
            </thead>
            <tbody>
              {gaps.items.map((gap) => (
                <tr key={gap.gap_id} className="border-b last:border-b-0">
                  <td className="py-1.5 pr-3 font-mono">{gap.matchday ?? "—"}</td>
                  <td className="py-1.5 pr-3">{PROVIDER_LABELS[gap.provider_code] ?? gap.provider_code}</td>
                  <td className="py-1.5 pr-3">{gap.gap_type}</td>
                  <td className="py-1.5 pr-3">{gap.competition_name ?? "—"}</td>
                  <td className="py-1.5 pr-3">{gap.status}</td>
                  <td className="py-1.5 pr-3">{gap.failure_reason}</td>
                  <td className="py-1.5 pr-3">{gap.next_action}</td>
                  <td className="py-1.5">
                    <button type="button" className="underline" onClick={() => onToggleGap(gap.gap_id)}>
                      {gap.attempt_count} ({expandedGap === gap.gap_id ? "hide" : "evidence"})
                    </button>
                    {expandedGap === gap.gap_id && (
                      <pre className="mt-1 max-w-md overflow-auto border p-1 text-[11px]">
                        {JSON.stringify({ methods: gap.attempted_methods, next_attempt_at: gap.next_attempt_at, evidence: gap.evidence }, null, 2)}
                      </pre>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="flex items-center justify-between pt-2">
        <span>Page {gaps.page} of {totalPages} ({countLabel(gaps.total)} total)</span>
        <div className="flex gap-2">
          <button type="button" className="border px-2 py-1 disabled:opacity-40" disabled={page <= 1} onClick={() => onPageChange((p) => Math.max(1, p - 1))}>Previous</button>
          <button type="button" className="border px-2 py-1 disabled:opacity-40" disabled={page >= totalPages} onClick={() => onPageChange((p) => p + 1)}>Next</button>
        </div>
      </div>
    </div>
  );
}

function CoverageActivityTab({ activity }: { activity: ProviderCoverageResponse["activity"] }) {
  return (
    <div className="space-y-3 p-3 text-xs">
      <div className="flex flex-wrap gap-3">
        {Object.entries(activity.status_counts).map(([st, cnt]) => (
          <span key={st} className="border px-2 py-1">{st}: {countLabel(cnt)}</span>
        ))}
      </div>
      {activity.recent_runs.length === 0 ? (
        <p>No coverage audit or recovery runs recorded yet.</p>
      ) : (
        <ul className="space-y-1">
          {activity.recent_runs.map((run) => (
            <li key={run.run_id} className="border-b pb-1">
              <strong>{run.sync_type}</strong> · {STATUS_LABELS[run.status]} · <span className="font-mono">{run.run_id}</span> · requested {formatTime(run.requested_at)}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function CoverageImprovementsTab({ improvements }: { improvements: ProviderCoverageResponse["improvements"] }) {
  return (
    <div className="space-y-2 p-3 text-xs">
      {improvements.length === 0 ? (
        <p>No discovery improvements or recurring diagnostics recorded yet.</p>
      ) : (
        <table className="w-full text-left">
          <thead>
            <tr className="border-b">
              <th className="py-1.5 pr-3">Provider</th>
              <th className="py-1.5 pr-3">Kind</th>
              <th className="py-1.5 pr-3">Scope</th>
              <th className="py-1.5 pr-3">Requalified</th>
              <th className="py-1.5 pr-3">Recovered</th>
              <th className="py-1.5">Updated</th>
            </tr>
          </thead>
          <tbody>
            {improvements.map((item) => (
              <tr key={item.knowledge_id} className="border-b last:border-b-0">
                <td className="py-1.5 pr-3">{PROVIDER_LABELS[item.provider_code] ?? item.provider_code}</td>
                <td className="py-1.5 pr-3">{item.kind}</td>
                <td className="py-1.5 pr-3 font-mono">{item.scope_key}</td>
                <td className="py-1.5 pr-3">{countLabel(item.requalified_count)}</td>
                <td className="py-1.5 pr-3">{countLabel(item.recovered_count)}</td>
                <td className="py-1.5">{formatTime(item.updated_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
