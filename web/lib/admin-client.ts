// Shared same-origin /admin/api JSON request mechanics for client admin flows.
// Domain modules retain their own error classes, messages, and response parsers.

type AdminJsonRequestOptions<T, E extends Error> = {
  init?: RequestInit;
  parse: (body: unknown) => T;
  fallbackError: string | ((status: number) => string);
  createError: (message: string, code?: string, status?: number) => E;
  networkError?: string;
};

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
    throw options.createError(
      options.networkError ?? "The local API could not be reached. Check that it is running.",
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
