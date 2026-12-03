import type { Fixture, ScoreAvailability } from "@/lib/contracts";

const missingScoreLabels: Partial<Record<ScoreAvailability, string>> = {
  AWAITING_PROVIDER_UPDATE: "Awaiting score",
  IDENTITY_REVIEW_REQUIRED: "Score held for identity review",
  SOURCE_FRESHNESS_UNKNOWN: "Update unconfirmed",
  SOURCE_NOT_COVERED: "Coverage unverified",
};

export function MissingLiveScore({ fixture, status = fixture.status, fallback = null }: {
  fixture: Fixture;
  status?: Fixture["status"];
  fallback?: string | null;
}) {
  const inPlay = fixture.lifecycle_state === "LIVE" && (status === "LIVE" || status === "HALF_TIME");
  const paused = fixture.lifecycle_state === "AWAITING_RESULT"
    && (status === "SUSPENDED" || status === "INTERRUPTED")
    && fixture.score_availability !== undefined;
  if (!inPlay && !paused) return fallback;
  const availability = fixture.score_availability;
  const label = availability ? missingScoreLabels[availability] : undefined;

  return <span className="inline-block max-w-full text-[10px] leading-tight font-medium">{label ?? "Score unavailable"}</span>;
}
