import { validDay } from "@/lib/display-date";

// GET /v1/international-break. The API decides the reminder from FIFA's senior
// men's calendar and men's league fixtures; the web only renders it.
export type ReturningCompetition = { competitionId: string; name: string; country: string; fixtures: number };
export type InternationalBreakReminder = {
  windowId: string;
  showFrom: string;
  showUntil: string;
  expiresAt: string;
  competitions: ReturningCompetition[];
};

function object(value: unknown): Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) throw new Error("Invalid international break response");
  return value as Record<string, unknown>;
}
function text(value: unknown): string {
  if (typeof value !== "string" || value === "") throw new Error("Invalid international break text");
  return value;
}
function day(value: unknown): string {
  const parsed = text(value);
  if (!validDay(parsed)) throw new Error("Invalid international break date");
  return parsed;
}

function competition(value: unknown): ReturningCompetition {
  const item = object(value);
  const fixtures = item.fixtures;
  if (typeof fixtures !== "number" || !Number.isSafeInteger(fixtures) || fixtures < 1) throw new Error("Invalid returning fixtures");
  return { competitionId: text(item.competition_id), name: text(item.name), country: text(item.country), fixtures };
}

// Anything but a senior men's reminder with league evidence parses to null or throws.
export function parseInternationalBreak(value: unknown): InternationalBreakReminder | null {
  const response = object(value);
  if (object(response.calendar).scope !== "SENIOR_MEN") throw new Error("International break calendar is not senior men's");
  if (response.reminder === null) return null;
  const reminder = object(response.reminder);
  const windowId = text(reminder.window_id);
  const expiresAt = text(reminder.expires_at);
  if (!/^fifa-men-imw-\d{4}-\d{2}$/.test(windowId) || !Number.isFinite(Date.parse(expiresAt))) throw new Error("Invalid international break reminder");
  if (!Array.isArray(reminder.competitions) || reminder.competitions.length === 0) throw new Error("International break reminder without returning leagues");
  return { windowId, showFrom: day(reminder.show_from), showUntil: day(reminder.show_until), expiresAt, competitions: reminder.competitions.map(competition) };
}
