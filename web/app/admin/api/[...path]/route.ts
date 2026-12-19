import { NextResponse, type NextRequest } from "next/server";
import { ADMIN_ORIGIN, adminRequest } from "@/lib/admin-server";
import { OWNER_SESSION_COOKIE } from "@/lib/owner-session";

// Same-origin bridge for browser islands. The browser never calls the private
// API directly; this route admits only same-origin requests to an allowlist and
// forwards them with the trusted Admin origin. The owner credential is passed
// through only for approval endpoints and is never stored or logged. Source
// actions also forward the HttpOnly owner session, which the API verifies.

const UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
const GETS = [new RegExp("^resolution/(identity|fixtures|external|missing|results|parity|cutover|history|detail|overview|deletions)$"), /^sync-runs$/, new RegExp(`^sync-runs/${UUID}$`), /^external-settlement\/preview$/, /^rivalries$/, /^market-thresholds(?:\/history)?$/,
  /^official-sources\/competitions$/, /^fixture-duplicates\/(search|submissions)$/, new RegExp(`^duplicate-resolution/${UUID}$`), new RegExp(`^fixture-date-correction/${UUID}$`), /^official-sources\/[a-z][a-z0-9_]{0,62}\/[a-z][a-z0-9_]{0,62}$/, /^provider-coverage$/,
  /^external-predictions\/dismissed$/,
  /^providers(?:\/[a-z][a-z0-9_]{0,62}(?:\/(?:metrics|findings|history|reinstatement))?)?$/,
  /^provider-(?:conflicts|remediation)$/,
  /^provider-integrity\/alerts$/,
  new RegExp(`^provider-incidents(?:/${UUID}(?:/impact)?)?$`),
  new RegExp(`^backup/jobs(?:/${UUID}(?:/log)?)?$`)];
const POSTS = new Map<string, string>([
  ["releases/deployment-pause", "/v1/admin/releases/deployment-pause"],
  ["releases/retry", "/v1/admin/releases/retry"],
  ["releases/exemptions", "/v1/admin/releases/exemptions"],
  ["releases/operations/retry", "/v1/admin/releases/operations/retry"],
  ["releases/operations/resume-review", "/v1/admin/releases/operations/resume-review"],
  ["releases/operations/pause", "/v1/admin/releases/operations/pause"],
  ["resolution/preview", "/v1/admin/resolution/preview"],
  ["resolution/batch-preview", "/v1/admin/resolution/batch-preview"],
  ["resolution/apply", "/v1/admin/resolution/apply"],
  ["resolution/batch-apply", "/v1/admin/resolution/batch-apply"],
  ["sync/result-recovery", "/v1/admin/sync/result-recovery"],
  ["sync/settle-external-predictions", "/v1/admin/sync/settle-external-predictions"],
  ["sync/recover-external-fixture-reviews", "/v1/admin/sync/recover-external-fixture-reviews"],
  ["sync/coverage-audit", "/v1/admin/sync/coverage-audit"],
  ["sync/repair-coverage-gaps", "/v1/admin/sync/repair-coverage-gaps"],
  ["sync/retry-recoverable-mappings", "/v1/admin/sync/retry-recoverable-mappings"],
  ["sync/rivalry-maintenance", "/v1/admin/sync/rivalry-maintenance"],
  ["rivalry-bindings", "/v1/admin/rivalry-bindings"],
  ["rivalries/bulk", "/v1/admin/rivalries/bulk"],
  ["official-sources/proposals", "/v1/admin/official-sources/proposals"],
  ["fixture-duplicates/preview", "/v1/admin/fixture-duplicates/preview"],
  ["fixture-duplicates/submit", "/v1/admin/fixture-duplicates/submit"],
  ["fixture-duplicates/reverse", "/v1/admin/fixture-duplicates/reverse"],
  ["duplicate-resolution", "/v1/admin/duplicate-resolution"],
  ["fixture-date-correction", "/v1/admin/fixture-date-correction"],
  ["owner-confirmations", "/v1/admin/owner-confirmations"],
  ["external-sources/predictz/import-html", "/v1/admin/external-sources/predictz/import-html"],
]);
// Mark as Duplicate writes carry the owner session; the API verifies it.
// Owner confirmations need the owner session; the API refuses the bearer credential there.
const DUPLICATE_WRITES = new Set(["fixture-duplicates/submit", "fixture-duplicates/reverse", "owner-confirmations"]);
const APPROVALS = new Set(["resolution/apply", "resolution/batch-apply", "rivalry-bindings", "rivalries/bulk"]);
const RIVALRY_ACTION = /^rivalries\/[a-z0-9][a-z0-9-]{0,159}\/actions$/;
const EXTERNAL_DISMISSAL = new RegExp(`^external-predictions/${UUID}/(dismiss|restore)$`);
const SOURCE_ACTION = /^external-sources\/(?:(?:[a-z][a-z0-9_]{0,62}\/)?actions|retry-failed)$/;
// Official source lifecycle, edit and discovery actions carry owner approval like source actions.
const OFFICIAL_ACTION = /^official-sources\/(?:discovery|[a-z][a-z0-9_]{0,62}\/[a-z][a-z0-9_]{0,62}\/(?:actions|edit))$/;
// Backup controls. The API asks for the owner session before anything that can lead to a deletion.
const BACKUP_ACTION = new RegExp(`^backup(?:/(?:preview|schedule|retention(?:/preview)?|destination/check|jobs/${UUID}/(?:pause|resume|cancel|retry|protection)))?$`);
const SOURCE_CONTROL = new RegExp(`^external-sources/runs/${UUID}/(stop|retry)$`);
const MARKET_THRESHOLD_ACTION = /^market-thresholds\/(?:global|recommended-min-odds|reset-all|restore|markets\/[A-Z0-9_]{1,80}(?:\/reset)?)$/;
const PROVIDER_INTEGRITY_ACTION = new RegExp(`^(?:providers/[a-z][a-z0-9_]{0,62}/actions(?:/preview)?|provider-incidents/${UUID}/actions)$`);
const MAX_BODY = 128 * 1024;
// A batch of up to 100 external association approvals carries a reason per case.
const MAX_BATCH_BODY = 512 * 1024;
const MAX_HTML_IMPORT_BODY = 4 * 1024 * 1024;
const BATCHES = new Set(["resolution/batch-preview", "resolution/batch-apply"]);

function sameOrigin(request: NextRequest, write: boolean) {
  const origin = request.headers.get("origin");
  const allowed = origin !== null && (origin === ADMIN_ORIGIN || origin === request.nextUrl.origin);
  if (write) return allowed;
  return allowed || request.headers.get("sec-fetch-site") === "same-origin";
}

function denied(status: number, code: string, error: string) {
  return NextResponse.json({ error, code, retryable: false }, { status, headers: { "Cache-Control": "private, no-store" } });
}

async function forward(response: Response) {
  const body = await response.text();
  return new NextResponse(body, { status: response.status, headers: { "Content-Type": response.headers.get("Content-Type") ?? "application/json", "Cache-Control": "private, no-store" } });
}

type AdminMethod = "GET" | "POST";

function operationLabel(path: string, method: AdminMethod): string {
  const labels: Record<string, string> = {
    "backup": "queue the backup",
    "backup/preview": "check backup readiness",
    "backup/destination/check": "test the backup destination",
    "backup/schedule": "save the backup schedule",
    "backup/retention": "save the backup retention policy",
    "backup/retention/preview": "preview the backup retention changes",
    "backup/jobs": "load backup history",
    "external-sources/predictz/import-html": "import the PredictZ HTML upload",
    "external-settlement/preview": "preview external prediction settlement",
    "resolution/preview": "preview duplicate resolution",
    "resolution/batch-preview": "preview the duplicate-resolution batch",
    "resolution/apply": "apply duplicate resolution",
    "resolution/batch-apply": "apply the duplicate-resolution batch",
  };
  const exact = labels[path];
  if (exact) return exact;

  const jobAction = path.match(new RegExp(`^backup/jobs/${UUID}/(pause|resume|cancel|retry|protection)$`));
  if (jobAction) {
    return jobAction[1] === "protection"
      ? "update backup protection"
      : `${jobAction[1]} this backup`;
  }
  if (path.match(new RegExp(`^backup/jobs/${UUID}/log$`))) return "load the backup log";
  if (path.match(new RegExp(`^backup/jobs/${UUID}$`))) return "load backup details";

  const subject = path.split("/")
    .filter((segment) => segment !== "" && !new RegExp(`^${UUID}$`).test(segment))
    .map((segment) => segment.replaceAll("-", " ").replaceAll("_", " "))
    .join(" ");
  return method === "GET" ? `load ${subject}` : `complete the ${subject} request`;
}

function errorName(error: unknown): string {
  return error instanceof Error ? error.name : "UnknownError";
}

function errorCode(error: unknown): string | undefined {
  if (!error || typeof error !== "object") return undefined;
  const direct = (error as { code?: unknown }).code;
  if (typeof direct === "string") return direct;
  const cause = (error as { cause?: unknown }).cause;
  if (cause && typeof cause === "object") {
    const nested = (cause as { code?: unknown }).code;
    if (typeof nested === "string") return nested;
  }
  return undefined;
}

function backupTransportMessage(path: string, aborted: boolean, timeout: boolean, code?: string): string {
  if (aborted) {
    return path === "backup"
      ? "The connection was cancelled before the API confirmed the backup request. Refresh Backup & Recovery before submitting again; the request may already have been queued."
      : "The backup check was cancelled before the API returned a result. This does not establish whether the external drive is connected; keep Backup & Recovery open and retry.";
  }
  if (timeout || code === "ETIMEDOUT" || code === "UND_ERR_CONNECT_TIMEOUT") {
    return path === "backup/destination/check"
      ? "The connection to the Backup API timed out before the external-drive test returned a result. Check the API service logs, then test the destination again."
      : path === "backup"
        ? "The API connection timed out before confirming the backup request. Refresh Backup & Recovery before submitting again; the request may already have been queued."
        : "The connection to the Backup API timed out while checking the destination, recovery files and available space. The drive state is unknown; check the API service logs before retrying.";
  }
  if (code === "ECONNREFUSED") {
    return "The web server could not open a connection to the Backup API (connection refused). Check that the Go API process is running and reachable from the web server. The external-drive state has not been checked.";
  }
  if (code === "ECONNRESET" || code === "UND_ERR_SOCKET") {
    return "The Backup API connection closed before it returned a result. Check the Go API logs for a restart, panic or closed connection. The external-drive state has not been determined.";
  }
  if (code === "ENOTFOUND" || code === "EAI_AGAIN") {
    return "The web server could not resolve the configured Backup API host. Check the API address in the web server environment; the external-drive state has not been checked.";
  }
  return "The web server could not complete its connection to the Backup API. This is not a drive-detection result: the destination, recovery files and available space have not been checked. Inspect the Go API and web server logs, then retry.";
}

function backupFailureMessage(path: string, method: AdminMethod, error: unknown): string | null {
  const timeout = errorName(error) === "TimeoutError";
  const aborted = errorName(error) === "AbortError" || errorCode(error) === "ABORT_ERR";
  const code = errorCode(error);
  if (method === "POST" && path === "backup/preview") {
    return backupTransportMessage(path, aborted, timeout, code);
  }
  if (method === "POST" && path === "backup/destination/check") {
    return backupTransportMessage(path, aborted, timeout, code);
  }
  if (method === "POST" && path === "backup") {
    return backupTransportMessage(path, aborted, timeout, code);
  }
  const jobAction = path.match(new RegExp(`^backup/jobs/${UUID}/(pause|resume|cancel|retry|protection)$`));
  if (jobAction) {
    const verb = jobAction[1] === "protection" ? "update protection for" : jobAction[1];
    return timeout
      ? `The request to ${verb} this backup did not finish. Refresh its current status before trying again.`
      : `The Backup API could not be reached to ${verb} this backup. Refresh its current status before trying again.`;
  }
  return null;
}

function unreachable(error: unknown, path: string, method: AdminMethod) {
  const transportCode = errorCode(error);
  const timeout = errorName(error) === "TimeoutError" ||
    transportCode === "ETIMEDOUT" || transportCode === "UND_ERR_CONNECT_TIMEOUT";
  if (timeout && path === "external-sources/predictz/import-html") {
    return denied(504, "timeout", "PredictZ HTML import timed out before completing. Check the import status before retrying the upload.");
  }
  const backupMessage = backupFailureMessage(path, method, error);
  if (backupMessage) {
    const code = errorCode(error);
    console.error("[admin-api-bridge] Backup API request failed", {
      method,
      path,
      errorName: errorName(error),
      errorCode: code ?? null,
    });
    const aborted = errorName(error) === "AbortError" || code === "ABORT_ERR";
    return denied(timeout ? 504 : aborted ? 499 : 502, timeout ? "timeout" : aborted ? "cancelled" : "network", backupMessage);
  }
  const operation = operationLabel(path, method);
  return timeout
    ? denied(504, "timeout", `The Admin API did not respond while trying to ${operation}. Check this operation's status before retrying.`)
    : denied(502, "network", `The Admin API could not be reached while trying to ${operation}. Check that the local API is running, then retry.`);
}

export async function GET(request: NextRequest, { params }: { params: Promise<{ path: string[] }> }) {
  const path = (await params).path.join("/");
  if (!sameOrigin(request, false)) return denied(403, "forbidden", "Same-origin Admin requests only");
  if (!GETS.some((pattern) => pattern.test(path))) return denied(404, "not_found", "Unsupported Admin request");
  try {
    return await forward(await adminRequest(`/v1/admin/${path}${request.nextUrl.search}`, {
      signal: request.signal,
    }));
  } catch (error) {
    return unreachable(error, path, "GET");
  }
}

const UNBOUNDED_BACKUP_REQUESTS = new Set([
  "backup",
  "backup/preview",
  "backup/destination/check",
]);
const OWNER_SESSION_PATHS = new Set([
  ...DUPLICATE_WRITES,
  "releases/operations/resume-review",
  "releases/exemptions",
  "rivalry-bindings",
  "rivalries/bulk",
]);

function resolvePostRoute(path: string) {
  const sourceAction = SOURCE_ACTION.test(path) || SOURCE_CONTROL.test(path) || RIVALRY_ACTION.test(path) || OFFICIAL_ACTION.test(path);
  const externalDismissal = EXTERNAL_DISMISSAL.test(path);
  const marketThresholdAction = MARKET_THRESHOLD_ACTION.test(path);
  const providerIntegrityAction = PROVIDER_INTEGRITY_ACTION.test(path);
  const backup = BACKUP_ACTION.test(path);
  const target = sourceAction || externalDismissal || backup || marketThresholdAction || providerIntegrityAction ? `/v1/admin/${path}` : POSTS.get(path);
  if (!target) return null;
  const maxBody = path === "external-sources/predictz/import-html"
    ? MAX_HTML_IMPORT_BODY
    : BATCHES.has(path) ? MAX_BATCH_BODY : MAX_BODY;
  return {
    target,
    maxBody,
    forwardAuthorization: APPROVALS.has(path) || sourceAction || marketThresholdAction || providerIntegrityAction,
    forwardOwnerSession: sourceAction || backup || marketThresholdAction || providerIntegrityAction || OWNER_SESSION_PATHS.has(path),
  };
}

export async function POST(request: NextRequest, { params }: { params: Promise<{ path: string[] }> }) {
  const path = (await params).path.join("/");
  const route = resolvePostRoute(path);
  if (!sameOrigin(request, true)) return denied(403, "forbidden", "Same-origin Admin requests only");
  if (!route) return denied(404, "not_found", "Unsupported Admin request");
  if (!(request.headers.get("content-type") ?? "").startsWith("application/json")) return denied(415, "invalid_request", "Content-Type must be application/json");
  const body = await request.text();
  if (body.length > route.maxBody) return denied(413, "invalid_request", "Request is too large");
  const authorization = route.forwardAuthorization ? request.headers.get("authorization") ?? undefined : undefined;
  const ownerSession = route.forwardOwnerSession ? request.cookies.get(OWNER_SESSION_COOKIE)?.value : undefined;
  try {
    const unboundedBackupRequest = UNBOUNDED_BACKUP_REQUESTS.has(path);
    return await forward(await adminRequest(route.target, {
      method: "POST", body, authorization, ownerSession,
      ...(unboundedBackupRequest ? { timeoutMs: null } : { signal: request.signal }),
    }));
  } catch (error) {
    return unreachable(error, path, "POST");
  }
}
