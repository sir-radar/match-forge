import type { FixtureRivalry } from "@/lib/contracts";

/** Compact Derby/Rivalry label. Context only: it never describes forecast reliability. */
export function RivalryBadge({ rivalry }: { rivalry: FixtureRivalry }) {
  const label = rivalry.kind === "DERBY" ? "Derby" : "Rivalry";
  return <span className="rivalry-badge" title={`${label}: ${rivalry.name}`}>
    <span aria-hidden="true" className="rivalry-dot" />{label}<span className="sr-only">: {rivalry.name}</span>
  </span>;
}

/** The established name and a short explanation for the expanded fixture. */
export function RivalryNote({ rivalry }: { rivalry: FixtureRivalry }) {
  return <p className="rivalry-note"><RivalryBadge rivalry={rivalry} /><b>{rivalry.name}</b><span>{rivalry.summary} Shown for context only; it does not change the forecast.</span></p>;
}
