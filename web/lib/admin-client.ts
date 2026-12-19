// Shared same-origin /admin/api JSON request mechanics for client admin flows.
// Domain modules retain their own error classes, messages, and response parsers.

type AdminJsonRequestOptions<T, E extends Error> = {
  init?: RequestInit;
  parse: (body: unknown) => T;
  fallbackError: string | ((status: number) => string);
  createError: (message: string, code?: string, status?: number) => E;
  networkError?: string;
};

function describeAdminRequest(path: string, method: string): string {
  const subject = path.split("?")[0]!
    .split("/")
    .filter(Boolean)
    .map((part) => part.replaceAll("-", " ").replaceAll("_", " "))
    .join(" ");
  return method.toUpperCase() === "GET"
    ? `load ${subject}`
    : `complete the ${subject} request`;
}

export async function adminJsonRequest<T, E extends Error>(
  path: string,
  options: AdminJsonRequestOptions<T, E>,
): Promise<T> {
  if (path.startsWith("/") || path.includes("://") || /(^|\/)\.\.(\/|$)/.test(path)) {
    throw options.createError("Invalid Admin API path", "invalid_request", 400);
  }
  let response: Response;
  try {
    response = await fetch(`/admin/api/${path}`, {
      cache: "no-store",
      ...options.init,
      headers: { "Content-Type": "application/json", ...options.init?.headers },
    });
  } catch {
    const operation = describeAdminRequest(path, options.init?.method ?? "GET");
    throw options.createError(
      options.networkError ?? `The Admin API connection was interrupted while trying to ${operation}. Check that the Admin service is running, then retry.`,
      "network",
    );
  }
  const parsedBody: unknown = await response.json().catch(() => ({}));
  const record =
    typeof parsedBody === "object" && parsedBody !== null
      ? (parsedBody as Record<string, unknown>)
      : {};
  if (!response.ok) {
    const fallback =
      typeof options.fallbackError === "function"
        ? options.fallbackError(response.status)
        : options.fallbackError;
    throw options.createError(
      typeof record.error === "string" ? record.error : fallback,
      typeof record.code === "string" ? record.code : undefined,
      response.status,
    );
  }
  return options.parse(parsedBody);
}
