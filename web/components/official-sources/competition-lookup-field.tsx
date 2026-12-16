"use client";

import { useEffect, useRef, useState } from "react";
import { Input } from "@/components/ui/input";
import { formatCompetitionDisplayName } from "@/lib/competition-display";

type CompetitionOption = {
  competition_id: string;
  name: string;
  country: string;
  season_label: string;
};

type CompetitionLookupFieldProps = {
  value: string;
  onChange: (value: string) => void;
  searchLabel: string;
  selectLabel: string;
  fallbackOptionLabel?: string;
};

export function CompetitionLookupField({
  value,
  onChange,
  searchLabel,
  selectLabel,
  fallbackOptionLabel,
}: CompetitionLookupFieldProps) {
  const [query, setQuery] = useState("");
  const [options, setOptions] = useState<CompetitionOption[]>([]);
  const [error, setError] = useState("");
  const [searching, setSearching] = useState(false);
  const controller = useRef<AbortController | null>(null);

  useEffect(() => () => controller.current?.abort(), []);

  async function search() {
    controller.current?.abort();
    const next = new AbortController();
    controller.current = next;
    setError("");
    setSearching(true);
    try {
      const response = await fetch(
        `/admin/api/official-sources/competitions?${new URLSearchParams({ q: query })}`,
        { cache: "no-store", signal: next.signal },
      );
      const body = await response.json().catch(() => ({}));
      if (next.signal.aborted) return;
      if (!response.ok || !Array.isArray(body.competitions)) {
        setError(typeof body.error === "string" ? body.error : "Search failed");
        return;
      }
      setOptions(body.competitions as CompetitionOption[]);
    } catch (cause) {
      if (next.signal.aborted) return;
      setError(cause instanceof Error ? cause.message : "Search failed");
    } finally {
      if (!next.signal.aborted) setSearching(false);
    }
  }

  return (
    <>
      <div className="flex flex-wrap items-end gap-2">
        <label className="grid gap-1 text-sm">
          {searchLabel}
          <Input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            maxLength={100}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                if (!searching && query.trim().length >= 2) void search();
              }
            }}
          />
        </label>
        <button
          type="button"
          className="mf-button"
          disabled={searching || query.trim().length < 2}
          onClick={() => void search()}
        >
          {searching ? "Searching…" : "Search"}
        </button>
      </div>
      {error && <span role="alert" className="text-sm text-mf-error">{error}</span>}
      <label className="grid gap-1 text-sm">
        {selectLabel}
        <select value={value} onChange={(event) => onChange(event.target.value)}>
          <option value="">Not mapped</option>
          {value && !options.some((item) => item.competition_id === value) && (
            <option value={value}>{fallbackOptionLabel ?? value}</option>
          )}
          {options.map((item) => (
            <option key={item.competition_id} value={item.competition_id}>
              {formatCompetitionDisplayName(item.country, item.name)} · {item.season_label}
            </option>
          ))}
        </select>
      </label>
    </>
  );
}
