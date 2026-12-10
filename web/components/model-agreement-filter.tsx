"use client";

const THRESHOLDS = [
  { label: "All", value: "" },
  { label: "50%+", value: "0.5" },
  { label: "60%+", value: "0.6" },
  { label: "70%+", value: "0.7" },
  { label: "80%+", value: "0.8" },
  { label: "90%+", value: "0.9" },
] as const;

export function formatMinProbability(value: string): string {
  if (!value) return "";
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return value;
  const pct = Math.round(numeric * 1000) / 10;
  return `${pct}%+`;
}

export function ModelAgreementFilter({
  value,
  onChange,
}: {
  value: string;
  onChange: (value: string) => void;
}) {
  const customPct = value === "" ? "" : String(Math.round(Number(value) * 1000) / 10);

  const handleCustomChange = (raw: string) => {
    const trimmed = raw.trim();
    if (trimmed === "") {
      onChange("");
      return;
    }
    const parsed = Number(trimmed);
    if (!Number.isFinite(parsed)) return;
    const clamped = Math.min(100, Math.max(0, parsed));
    onChange(String(Math.round(clamped * 10) / 1000));
  };

  return (
    <div
      role="group"
      aria-label="Model Agreement"
      className="flex flex-wrap items-center gap-1 rounded-sm border border-[#262a34] bg-[#1c1f29] px-2 py-1 font-mono text-[10px] tabular-nums"
    >
      <span className="mr-1 text-[9px] uppercase tracking-wider text-[#86948a]">
        Model Agreement:
      </span>
      {THRESHOLDS.map((preset) => {
        const active = value === preset.value;
        return (
          <button
            key={preset.label}
            type="button"
            aria-pressed={active}
            onClick={() => onChange(preset.value)}
            className={`rounded-sm border px-1.5 py-0.5 text-[10px] transition-colors ${
              active
                ? "border-[#4edea3] bg-[#4edea3]/15 font-semibold text-[#4edea3]"
                : "border-[#262a34] bg-[#141821] text-[#bbcabf] hover:border-[#3c4a42] hover:text-[#dfe2ef]"
            }`}
          >
            {preset.label}
          </button>
        );
      })}
      <label className="ml-1 inline-flex items-center gap-1 text-[#86948a]">
        <span className="sr-only">Custom minimum model agreement (%)</span>
        <input
          type="number"
          min={0}
          max={100}
          step={1}
          aria-label="Custom minimum model agreement (%)"
          placeholder="0–100%"
          value={customPct}
          onChange={(event) => handleCustomChange(event.target.value)}
          className="h-6 w-16 rounded-sm border border-[#262a34] bg-[#0f131c] px-1.5 text-[10px] text-[#dfe2ef] outline-none focus:border-[#7bd0ff]"
        />
        <span>%</span>
      </label>
      {value !== "" && (
        <button
          type="button"
          onClick={() => onChange("")}
          aria-label="Clear model agreement filter"
          className="ml-1 text-[9px] text-[#86948a] underline hover:text-[#dfe2ef]"
        >
          Clear
        </button>
      )}
    </div>
  );
}
