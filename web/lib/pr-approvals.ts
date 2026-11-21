export const APPROVAL_ORIGIN = "https://localhost:8443";
export const APPROVAL_REPOSITORY = "sir-radar/match-forge";

export const approvalStates = {
  pending: "Pending",
  approved: "Approved",
  stale: "Stale",
  denied: "Denied",
  "gate-failed": "Gate blocked",
  merged: "Merged",
  deploying: "Deploying",
  deployed: "Deployed",
  closed: "Closed",
} as const;
type State = keyof typeof approvalStates;

export type ApprovalReview = {
  number: number;
  title: string;
  author: string;
  head: string;
  state: State;
  base?: string;
  gate?: string;
  merge?: string;
  deployedAt?: string;
};

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new Error("Unexpected approval status format");
  }
  return value as Record<string, unknown>;
}

function requiredString(value: unknown): string {
  if (typeof value !== "string") throw new Error("Unexpected approval status format");
  return value;
}

function sha(value: unknown): string {
  const result = requiredString(value);
  if (!/^[a-f0-9]{40}$/.test(result)) throw new Error("Invalid release commit SHA");
  return result;
}

function optional<T>(value: unknown, parse: (value: unknown) => T): T | undefined {
  return value == null ? undefined : parse(value);
}

function parseReview(value: unknown): ApprovalReview {
  const review = record(value);
  const { number, state } = review;
  if (review.repository !== APPROVAL_REPOSITORY || review.risk !== "HIGH" ||
      typeof number !== "number" || !Number.isSafeInteger(number) || number < 1 ||
      typeof state !== "string" || !Object.hasOwn(approvalStates, state)) {
    throw new Error("Invalid approval status");
  }
  return {
    number, state: state as State,
    author: requiredString(review.author),
    title: requiredString(review.title),
    head: sha(review.head),
    base: optional(review.base, sha),
    gate: optional(review.gate, requiredString),
    merge: optional(review.merge, sha),
    deployedAt: optional(review.deployed_at, requiredString),
  };
}

export function parseApprovalStatus(value: unknown) {
  const status = record(value);
  if (!Array.isArray(status.reviews) || typeof status.shadow !== "boolean") {
    throw new Error("Unexpected approval status format");
  }
  const notice = typeof status.notice === "string" ? status.notice.slice(0, 300) : undefined;
  return { reviews: status.reviews.map(parseReview), shadow: status.shadow, notice };
}
