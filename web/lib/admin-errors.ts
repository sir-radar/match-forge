// Shared by server rendering and browser islands: one plain-language reading of
// every Admin API failure, keyed by the stable codes the Go API returns.

export type AdminFailureKind =
  | "invalid" | "not_found" | "conflict" | "stale" | "unsupported" | "unauthorized"
  | "busy" | "timeout" | "unavailable" | "server" | "incompatible" | "network" | "cancelled";

export type AdminFailure = {
  kind: AdminFailureKind;
  code: string;
  status: number;
  title: string;
  message: string;
  retryable: boolean;
  reference?: string;
};

const TITLES: Record<AdminFailureKind, string> = {
  invalid: "The request was not accepted",
  not_found: "This case no longer exists",
  conflict: "The action is blocked",
  stale: "The evidence changed",
  unsupported: "Not available for this scope",
  unauthorized: "Admin access was denied",
  busy: "The service is busy",
  timeout: "The request took too long",
  unavailable: "The service is unavailable",
  server: "Something went wrong",
  incompatible: "The API and web releases do not match",
  network: "The API could not be reached",
  cancelled: "The request was cancelled",
};

const CODE_KINDS: Record<string, AdminFailureKind> = {
  invalid_request: "invalid",
  case_not_found: "not_found",
  decision_blocked: "conflict",
  integrity_conflict: "conflict",
  stale_decision: "stale",
  unsupported_scope: "unsupported",
  owner_approval_required: "unauthorized",
  service_busy: "busy",
  database_unavailable: "unavailable",
  evidence_unavailable: "unavailable",
  service_unavailable: "unavailable",
  timeout: "timeout",
  server_error: "server",
  cancelled: "cancelled",
};

function statusKind(status: number): AdminFailureKind {
  if (status === 400) return "invalid";
  if (status === 401 || status === 403) return "unauthorized";
  if (status === 404) return "incompatible"; // An unknown route means the API predates this page.
  if (status === 408 || status === 504) return "timeout";
  if (status === 409) return "conflict";
  if (status === 422) return "unsupported";
  if (status === 503) return "unavailable";
  return "server";
}

const FALLBACK: Record<AdminFailureKind, string> = {
  invalid: "Check the highlighted fields and try again.",
  not_found: "It may have been resolved by another decision. Return to the list.",
  conflict: "Recheck the case; the backend explains what blocks this action.",
  stale: "The case changed since you previewed it. Preview again before approving.",
  unsupported: "Clear the filters that do not apply to this view.",
  unauthorized: "Open MatchForge at its configured Admin address, or check the owner credential.",
  busy: "Another operation is using this data. The last loaded results are still shown.",
  timeout: "Narrow the filters or retry. The last loaded results are still shown.",
  unavailable: "Check that the local API and database are running, then retry.",
  server: "Retry, and quote the reference if it happens again.",
  incompatible: "Restart the API and web app from the same MatchForge release.",
  network: "Check that the local API is running, then retry.",
  cancelled: "Retry when ready.",
};

export type AdminResult<T> = { ok: true; data: T; fetchedAt: string } | { ok: false; error: AdminFailure };

export function failureFromResponse(status: number, body: unknown): AdminFailure {
  const record = body !== null && typeof body === "object" ? body as Record<string, unknown> : {};
  const code = typeof record.code === "string" ? record.code : "";
  const kind = CODE_KINDS[code] ?? statusKind(status);
  const message = typeof record.error === "string" && record.error.trim() && kind !== "incompatible" ? record.error : FALLBACK[kind];
  const retryable = typeof record.retryable === "boolean" ? record.retryable : ["busy", "timeout", "unavailable", "network", "cancelled"].includes(kind);
  const reference = typeof record.reference === "string" ? record.reference : undefined;
  return { kind, code: code || kind, status, title: TITLES[kind], message, retryable, reference };
}

export function failureFromException(error: unknown): AdminFailure {
  if (error instanceof AdminRequestError) return error.failure;
  if (error instanceof DOMException && error.name === "TimeoutError") return failureFromResponse(504, { code: "timeout", error: FALLBACK.timeout });
  if (error instanceof DOMException && error.name === "AbortError") return { kind: "cancelled", code: "cancelled", status: 0, title: TITLES.cancelled, message: FALLBACK.cancelled, retryable: true };
  if (error instanceof ContractError) return { kind: "incompatible", code: "invalid_response", status: 200, title: TITLES.incompatible, message: `${FALLBACK.incompatible} (${error.message})`, retryable: false };
  return { kind: "network", code: "network", status: 0, title: TITLES.network, message: FALLBACK.network, retryable: true };
}

export class AdminRequestError extends Error {
  constructor(readonly failure: AdminFailure) { super(failure.message); }
  get status() { return this.failure.status; }
}

// A response whose shape breaks the contract: never shown as an empty result.
export class ContractError extends Error {}
