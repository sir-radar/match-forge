// The owner session token is signed by the API and kept in an HttpOnly cookie
// scoped to Admin. The browser never reads it; pages only learn its expiry.
export const OWNER_SESSION_COOKIE = "mf_owner_session";
export const OWNER_SESSION_HEADER = "X-MatchForge-Owner-Session";

const TOKEN = /^(\d{1,12})\.[A-Za-z0-9_-]{1,64}\.[0-9a-f]{64}$/;

// Reads the expiry the token claims. The API verifies the signature on every
// action; this only decides whether the page shows owner actions as unlocked.
export function ownerSessionExpiry(token: string | undefined, now = Date.now()): string | null {
  const match = token ? TOKEN.exec(token) : null;
  if (!match) return null;
  const expires = Number(match[1]) * 1000;
  return expires > now ? new Date(expires).toISOString() : null;
}
