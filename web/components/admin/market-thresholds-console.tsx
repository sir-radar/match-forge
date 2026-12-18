"use client";

import { useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import type { MarketThresholdAuditEvent, MarketThresholdItem, MarketThresholdsView } from "@/lib/contracts";
import { parseMarketThresholdsView } from "@/lib/contracts";
import { ActionButton } from "@/components/external-sources/owner-actions";
import { Input } from "@/components/ui/input";
import { TableScroll } from "@/components/table-scroll";

function validateMinOddsInput(raw: string): { valid: true; value: number } | { valid: false; error: string } {
  const trimmed = raw.trim();
  if (trimmed === "") return { valid: false, error: "Enter minimum decimal odds between 1.01 and 100.00." };
  if (!/^\d+(?:\.\d{1,2})?$/.test(trimmed)) {
    return { valid: false, error: "Enter valid decimal odds (1.01–100.00, up to 2 decimal places)." };
  }
  const num = Number(trimmed);
  if (!Number.isFinite(num) || num < 1.01 || num > 100.0) {
    return { valid: false, error: "Minimum odds must be between 1.01 and 100.00." };
  }
  return { valid: true, value: num };
}

function validatePercentageInput(raw: string): { valid: true; value: number } | { valid: false; error: string } {
  const trimmed = raw.trim();
  if (trimmed === "") return { valid: false, error: "Enter a percentage between 0 and 100." };
  if (!/^\d+(?:\.\d{1,2})?$/.test(trimmed)) {
    return { valid: false, error: "Enter a valid percentage (0–100, up to 2 decimal places)." };
  }
  const num = Number(trimmed);
  if (!Number.isFinite(num) || num < 0 || num > 100) {
    return { valid: false, error: "Threshold must be between 0% and 100%." };
  }
  return { valid: true, value: num };
}

function formatDateTime(value: string | null) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("en-GB", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(value));
}

function supportBadge(item: MarketThresholdItem) {
  if (item.prediction_enabled) {
    return <span className="mf-badge bg-mf-primary/15 text-mf-primary">Prediction-enabled</span>;
  }
  return <span className="mf-badge bg-mf-high text-mf-muted">{item.support_status.replaceAll("_", " ")}</span>;
}

export function MarketThresholdsConsole({ initialData }: { initialData: MarketThresholdsView }) {
  const router = useRouter();
  const [data, setData] = useState<MarketThresholdsView>(initialData);

  const [globalInput, setGlobalInput] = useState(initialData.global.default_threshold_pct.toFixed(2));
  const [globalReason, setGlobalReason] = useState("");
  const [minOddsInput, setMinOddsInput] = useState((initialData.global.min_recommended_odds ?? 1.08).toFixed(2));
  const [minOddsReason, setMinOddsReason] = useState("");
  const [marketInputs, setMarketInputs] = useState<Record<string, string>>(() =>
    Object.fromEntries(initialData.markets.map((m) => [m.market_id, m.effective_threshold_pct.toFixed(2)])),
  );
  const [search, setSearch] = useState("");
  const [categoryFilter, setCategoryFilter] = useState("ALL");
  const [supportFilter, setSupportFilter] = useState<"ALL" | "ENABLED" | "RECOGNIZED">("ALL");
  const [sourceFilter, setSourceFilter] = useState<"ALL" | "OVERRIDDEN" | "INHERITED">("ALL");
  const [feedback, setFeedback] = useState<{ tone: "success" | "error"; message: string } | null>(null);

  const categories = useMemo(
    () => Array.from(new Set(data.markets.map((m) => m.category))).sort(),
    [data.markets],
  );

  const filteredMarkets = useMemo(() => {
    const q = search.trim().toLowerCase();
    return data.markets.filter((m) => {
      if (categoryFilter !== "ALL" && m.category !== categoryFilter) return false;
      if (supportFilter === "ENABLED" && !m.prediction_enabled) return false;
      if (supportFilter === "RECOGNIZED" && m.prediction_enabled) return false;
      if (sourceFilter === "OVERRIDDEN" && !m.is_overridden) return false;
      if (sourceFilter === "INHERITED" && m.is_overridden) return false;
      if (q) {
        const hay = `${m.display_name} ${m.market_id} ${m.category} ${m.aliases.join(" ")}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [data.markets, search, categoryFilter, supportFilter, sourceFilter]);

  const applyView = (next: MarketThresholdsView, message: string) => {
    setData(next);
    setGlobalInput(next.global.default_threshold_pct.toFixed(2));
    setMinOddsInput((next.global.min_recommended_odds ?? 1.08).toFixed(2));
    setMarketInputs(
      Object.fromEntries(next.markets.map((m) => [m.market_id, m.effective_threshold_pct.toFixed(2)])),
    );
    setFeedback({ tone: "success", message });
    router.refresh();
  };

  const postThresholdUpdate = async (
    path: string,
    body: Record<string, unknown>,
  ): Promise<{ ok: true; data: MarketThresholdsView } | { ok: false; error: string }> => {
    try {
      const response = await fetch(`/admin/api/${path}`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify(body),
      });
      const payload: unknown = await response.json().catch(() => null);
      if (!response.ok) {
        const msg =
          typeof payload === "object" && payload !== null && "error" in payload && typeof payload.error === "string"
            ? payload.error
            : `Request failed (${response.status})`;
        return { ok: false, error: msg };
      }
      return { ok: true, data: parseMarketThresholdsView(payload) };
    } catch {
      return { ok: false, error: "Unable to reach the Admin API. Check that the server is running." };
    }
  };

  const handleSaveGlobal = async (): Promise<void> => {
    const parsed = validatePercentageInput(globalInput);
    if (!parsed.valid) {
      setFeedback({ tone: "error", message: parsed.error });
      return;
    }
    const res = await postThresholdUpdate(
      "market-thresholds/global",
      {
        threshold_pct: parsed.value,
        expected_version: data.global.version,
        reason: globalReason.trim(),
      },
    );
    if (!res.ok) {
      setFeedback({ tone: "error", message: res.error });
      return;
    }
    setGlobalReason("");
    applyView(res.data, `Global default threshold updated to ${parsed.value.toFixed(2)}%.`);
  };

  const handleSaveMinOdds = async (): Promise<void> => {
    const parsed = validateMinOddsInput(minOddsInput);
    if (!parsed.valid) {
      setFeedback({ tone: "error", message: parsed.error });
      return;
    }
    const res = await postThresholdUpdate(
      "market-thresholds/recommended-min-odds",
      {
        min_odds: parsed.value,
        expected_version: data.global.version,
        reason: minOddsReason.trim(),
      },
    );
    if (!res.ok) {
      setFeedback({ tone: "error", message: res.error });
      return;
    }
    setMinOddsReason("");
    applyView(res.data, `Minimum odds for Recommended page updated to ${parsed.value.toFixed(2)}.`);
  };

  const handleBulkReset = async (): Promise<void> => {
    const res = await postThresholdUpdate(
      "market-thresholds/reset-all",
      {
        expected_global_version: data.global.version,
        reason: "Bulk reset all market overrides to global default",
      },
    );
    if (!res.ok) {
      setFeedback({ tone: "error", message: res.error });
      return;
    }
    applyView(res.data, "All individual market overrides reset to the global default.");
  };

  const handleSaveMarket = async (item: MarketThresholdItem): Promise<void> => {
    const raw = marketInputs[item.market_id] ?? item.effective_threshold_pct.toFixed(2);
    const parsed = validatePercentageInput(raw);
    if (!parsed.valid) {
      setFeedback({ tone: "error", message: `${item.display_name}: ${parsed.error}` });
      return;
    }
    const res = await postThresholdUpdate(
      `market-thresholds/markets/${encodeURIComponent(item.market_id)}`,
      {
        threshold_pct: parsed.value,
        expected_version: item.is_overridden ? item.override_version : 0,
        reason: "",
      },
    );
    if (!res.ok) {
      setFeedback({ tone: "error", message: res.error });
      return;
    }
    applyView(res.data, `${item.display_name} threshold saved at ${parsed.value.toFixed(2)}%.`);
  };

  const handleResetMarket = async (item: MarketThresholdItem): Promise<void> => {
    const res = await postThresholdUpdate(
      `market-thresholds/markets/${encodeURIComponent(item.market_id)}/reset`,
      {
        expected_version: item.override_version,
        reason: "Reset individual override to global default",
      },
    );
    if (!res.ok) {
      setFeedback({ tone: "error", message: res.error });
      return;
    }
    applyView(res.data, `${item.display_name} reset to global default (${res.data.global.default_threshold_pct.toFixed(2)}%).`);
  };

  const handleRestoreEvent = async (ev: MarketThresholdAuditEvent): Promise<void> => {
    const expectedVersion = ev.scope === "GLOBAL_DEFAULT" ? data.global.version : 0;
    const res = await postThresholdUpdate(
      "market-thresholds/restore",
      {
        event_id: ev.event_id,
        expected_version: expectedVersion,
        reason: `Restored from audit event ${ev.event_id.slice(0, 8)}`,
      },
    );
    if (!res.ok) {
      setFeedback({ tone: "error", message: res.error });
      return;
    }
    applyView(res.data, "Previous threshold configuration restored.");
  };

  const overriddenCount = data.markets.filter((m) => m.is_overridden).length;
  const enabledCount = data.markets.filter((m) => m.prediction_enabled).length;

  return (
    <div className="space-y-6">
      {feedback && (
        <div
          role={feedback.tone === "error" ? "alert" : "status"}
          className={`mf-notice ${feedback.tone === "error" ? "mf-notice-error" : "mf-notice-success"}`}
        >
          {feedback.message}
        </div>
      )}

      <section className="rounded border border-mf-high bg-mf-container p-4 space-y-3" aria-label="Global default threshold">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="text-base font-semibold text-mf-ink">Global Default Threshold</h2>
            <p className="text-xs text-mf-muted">
              Every market without an individual override inherits this threshold (an 80% default is a model-probability cutoff, not a guarantee of 80% historical accuracy). Current:{" "}
              <strong className="font-mono text-mf-primary">{data.global.default_threshold_pct.toFixed(2)}%</strong> ·{" "}
              Updated {formatDateTime(data.global.updated_at)} by {data.global.updated_by} ·{" "}
              {overriddenCount} {overriddenCount === 1 ? "override" : "overrides"} active across {data.markets.length} markets ({enabledCount} prediction-enabled)
            </p>
          </div>
          {overriddenCount > 0 && (
            <ActionButton
              owner
              label={`Reset all ${overriddenCount} overrides`}
              confirm={`Reset all ${overriddenCount} market overrides to the global default (${data.global.default_threshold_pct.toFixed(2)}%)?`}
              perform={handleBulkReset}
            />
          )}
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <label className="space-y-1 text-xs text-mf-muted">
            <span>Global default (%)</span>
            <Input
              aria-label="Global default threshold percentage"
              type="text"
              inputMode="decimal"
              value={globalInput}
              onChange={(e) => setGlobalInput(e.target.value)}
              className="w-28 font-mono"
            />
          </label>
          <label className="min-w-56 flex-1 space-y-1 text-xs text-mf-muted">
            <span>Change reason (optional)</span>
            <Input
              aria-label="Global change reason"
              type="text"
              placeholder="e.g. Raise default discovery bar"
              value={globalReason}
              onChange={(e) => setGlobalReason(e.target.value)}
            />
          </label>
          <ActionButton
            owner
            primary
            label="Save global default"
            perform={handleSaveGlobal}
          />
        </div>
      </section>

      <section className="rounded border border-mf-high bg-mf-container p-4 space-y-3" aria-label="Minimum odds for Recommended page">
        <div>
          <h2 className="text-base font-semibold text-mf-ink">Minimum Odds for Recommended Page</h2>
          <p className="text-xs text-mf-muted">
            Minimum decimal odds required for any selection (including Excluded Goals) to appear on the Recommended page. Current:{" "}
            <strong className="font-mono text-mf-primary">{(data.global.min_recommended_odds ?? 1.08).toFixed(2)}</strong> (inclusive; default 1.08)
          </p>
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <label className="space-y-1 text-xs text-mf-muted">
            <span>Minimum decimal odds</span>
            <Input
              aria-label="Minimum Odds for Recommended Page"
              type="text"
              inputMode="decimal"
              value={minOddsInput}
              onChange={(e) => setMinOddsInput(e.target.value)}
              className="w-28 font-mono"
            />
          </label>
          <label className="min-w-56 flex-1 space-y-1 text-xs text-mf-muted">
            <span>Change reason (optional)</span>
            <Input
              aria-label="Minimum odds change reason"
              type="text"
              placeholder="e.g. Raise minimum recommended odds floor"
              value={minOddsReason}
              onChange={(e) => setMinOddsReason(e.target.value)}
            />
          </label>
          <ActionButton
            owner
            primary
            label="Save minimum odds"
            perform={handleSaveMinOdds}
          />
        </div>
      </section>

      <section className="space-y-3" aria-label="Canonical market catalogue">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-base font-semibold text-mf-ink">Canonical Market Catalogue</h2>
          <span className="text-xs text-mf-muted">
            Showing {filteredMarkets.length} of {data.markets.length} markets
          </span>
        </div>

        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
          <Input
            aria-label="Search markets"
            placeholder="Search market name, ID, or alias…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          <select
            aria-label="Filter by category"
            value={categoryFilter}
            onChange={(e) => setCategoryFilter(e.target.value)}
            className="rounded border border-mf-high bg-mf-lowest px-2 py-1.5 text-sm text-mf-ink"
          >
            <option value="ALL">All categories</option>
            {categories.map((cat) => (
              <option key={cat} value={cat}>{cat}</option>
            ))}
          </select>
          <select
            aria-label="Filter by prediction support"
            value={supportFilter}
            onChange={(e) => setSupportFilter(e.target.value as "ALL" | "ENABLED" | "RECOGNIZED")}
            className="rounded border border-mf-high bg-mf-lowest px-2 py-1.5 text-sm text-mf-ink"
          >
            <option value="ALL">All support statuses</option>
            <option value="ENABLED">Prediction-enabled only</option>
            <option value="RECOGNIZED">Recognized / future only</option>
          </select>
          <select
            aria-label="Filter by threshold source"
            value={sourceFilter}
            onChange={(e) => setSourceFilter(e.target.value as "ALL" | "OVERRIDDEN" | "INHERITED")}
            className="rounded border border-mf-high bg-mf-lowest px-2 py-1.5 text-sm text-mf-ink"
          >
            <option value="ALL">All thresholds</option>
            <option value="OVERRIDDEN">Individual override</option>
            <option value="INHERITED">Inherited global default</option>
          </select>
        </div>

        <TableScroll label="Canonical market catalogue thresholds">
          <table className="w-full border-collapse text-left text-sm">
            <thead>
              <tr className="border-b border-mf-high text-xs text-mf-muted">
                <th className="py-2 pr-3">Market</th>
                <th className="py-2 pr-3">Category</th>
                <th className="py-2 pr-3">Support</th>
                <th className="py-2 pr-3">Source</th>
                <th className="py-2 pr-3">Threshold (%)</th>
                <th className="py-2 pr-3">Last updated</th>
                <th className="py-2 text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {filteredMarkets.length === 0 ? (
                <tr>
                  <td colSpan={7} className="py-6 text-center text-sm text-mf-muted">
                    No markets match the current filters.{" "}
                    <button
                      type="button"
                      className="underline text-mf-ink hover:text-mf-primary"
                      onClick={() => {
                        setSearch("");
                        setCategoryFilter("ALL");
                        setSupportFilter("ALL");
                        setSourceFilter("ALL");
                      }}
                    >
                      Clear filters
                    </button>
                  </td>
                </tr>
              ) : filteredMarkets.map((item) => (
                <tr key={item.market_id} className="border-b border-mf-high/60 align-middle">
                  <td className="py-2 pr-3">
                    <div className="font-medium text-mf-ink">{item.display_name}</div>
                    <div className="font-mono text-xs text-mf-muted">{item.market_id}</div>
                  </td>
                  <td className="py-2 pr-3 font-mono text-xs text-mf-muted">{item.category}</td>
                  <td className="py-2 pr-3">{supportBadge(item)}</td>
                  <td className="py-2 pr-3">
                    {item.is_overridden ? (
                      <span className="mf-badge bg-mf-secondary/15 text-mf-secondary">Override</span>
                    ) : (
                      <span className="mf-badge bg-mf-high text-mf-muted">Inherited</span>
                    )}
                  </td>
                  <td className="py-2 pr-3">
                    <Input
                      aria-label={`Threshold percentage for ${item.display_name}`}
                      type="text"
                      inputMode="decimal"
                      value={marketInputs[item.market_id] ?? item.effective_threshold_pct.toFixed(2)}
                      onChange={(e) =>
                        setMarketInputs((prev) => ({ ...prev, [item.market_id]: e.target.value }))
                      }
                      className="w-24 font-mono"
                    />
                  </td>
                  <td className="py-2 pr-3 text-xs text-mf-muted">
                    {formatDateTime(item.threshold_updated_at)}
                    {item.threshold_updated_by ? ` · ${item.threshold_updated_by}` : ""}
                  </td>
                  <td className="py-2 text-right">
                    <div className="inline-flex items-center gap-2">
                      <ActionButton
                        owner
                        primary
                        label="Save"
                        perform={() => handleSaveMarket(item)}
                      />
                      {item.is_overridden && (
                        <ActionButton
                          owner
                          label="Reset"
                          perform={() => handleResetMarket(item)}
                        />
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableScroll>
      </section>

      <section className="space-y-3" aria-label="Threshold audit history">
        <h2 className="text-base font-semibold text-mf-ink">Audit History</h2>
        {data.history.length === 0 ? (
          <p className="text-xs text-mf-muted">No threshold changes recorded yet.</p>
        ) : (
          <TableScroll label="Threshold audit history">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-mf-high text-mf-muted">
                  <th className="py-2 pr-3">When</th>
                  <th className="py-2 pr-3">Target</th>
                  <th className="py-2 pr-3">Action</th>
                  <th className="py-2 pr-3">Change</th>
                  <th className="py-2 pr-3">Administrator</th>
                  <th className="py-2 pr-3">Reason</th>
                  <th className="py-2 text-right">Recovery</th>
                </tr>
              </thead>
              <tbody>
                {data.history.map((ev) => (
                  <tr key={ev.event_id} className="border-b border-mf-high/60">
                    <td className="py-2 pr-3 font-mono">{formatDateTime(ev.created_at)}</td>
                    <td className="py-2 pr-3">
                      {ev.scope === "GLOBAL_DEFAULT"
                        ? "Global default"
                        : ev.scope === "BULK_RESET"
                          ? `All overrides (${ev.affected_markets_count})`
                          : ev.market_name ?? ev.market_id ?? "Market"}
                    </td>
                    <td className="py-2 pr-3 font-mono">{ev.action}</td>
                    <td className="py-2 pr-3 font-mono">
                      {ev.previous_effective_pct.toFixed(2)}% → {ev.new_effective_pct.toFixed(2)}%
                    </td>
                    <td className="py-2 pr-3">{ev.actor_id}</td>
                    <td className="py-2 pr-3 text-mf-muted">{ev.change_reason ?? "—"}</td>
                    <td className="py-2 text-right">
                      {(ev.scope === "GLOBAL_DEFAULT" || ev.scope === "MARKET_OVERRIDE") && (
                        <ActionButton
                          owner
                          label="Restore"
                          confirm={`Restore previous threshold (${ev.previous_effective_pct.toFixed(2)}%)?`}
                          perform={() => handleRestoreEvent(ev)}
                        />
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableScroll>
        )}
      </section>
    </div>
  );
}
