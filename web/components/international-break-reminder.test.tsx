import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderToString } from "react-dom/server";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { InternationalBreakBanner } from "@/components/international-break-banner";
import { InternationalBreakReminder } from "@/components/international-break-reminder";
import { parseInternationalBreak } from "@/lib/international-break";

const calendar = { version: "2026-11-22", scope: "SENIOR_MEN", source_url: "https://inside.fifa.com/", checked_on: "2026-11-22", horizon_end: "2030-12-31", status: "CURRENT" };
const leagues = ["Premier League", "Bundesliga", "Serie A", "La Liga", "Ligue 1"].map((name, index) => ({ competition_id: `c${index}`, name, country: "Europe", fixtures: 9 }));
const november = { window_id: "fifa-men-imw-2026-11", window_start: "2026-11-09", window_end: "2026-11-17", show_from: "2026-11-20", show_until: "2026-11-22", expires_at: "2026-11-22T23:00:00Z", competitions: leagues };
const STORAGE_KEY = "matchforge.international-break-reminder.dismissed";

function memoryStorage() {
  const items = new Map<string, string>();
  return { getItem: (key: string) => items.get(key) ?? null, setItem: (key: string, value: string) => { items.set(key, value); } };
}

beforeEach(() => {
  vi.stubGlobal("localStorage", memoryStorage());
  vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-11-20T09:00:00Z") });
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

const respond = (reminder: unknown) => vi.stubGlobal("fetch", vi.fn(async () => Response.json({ calendar, reminder })));

it("reminds about Goals Markets for men's club football and asks the API in the display timezone", async () => {
  respond(november);
  render(await InternationalBreakReminder());
  const banner = screen.getByRole("region", { name: "International break reminder" });
  expect(banner).toHaveTextContent("Men's club football is returning after the international break.");
  expect(banner).toHaveTextContent("Goals Markets (Over/Under, BTTS and Team Goals)");
  expect(banner).toHaveTextContent("Men's leagues returning: Premier League (Europe), Bundesliga (Europe), Serie A (Europe), La Liga (Europe) and 1 more.");
  expect(banner).not.toHaveTextContent(/women/i);
  expect(vi.mocked(fetch).mock.calls[0][0]).toBe("http://127.0.0.1:8080/v1/international-break?timezone=Africa%2FLagos");
});

it("stays dismissed for the window across reloads and returns for a later break", async () => {
  respond(november);
  const { unmount } = render(await InternationalBreakReminder());
  screen.getByRole("button", { name: "Dismiss international break reminder" }).focus();
  await userEvent.keyboard("{Enter}");
  expect(screen.queryByRole("region")).not.toBeInTheDocument();
  expect(localStorage.getItem(STORAGE_KEY)).toBe("fifa-men-imw-2026-11");
  unmount();
  render(await InternationalBreakReminder());
  expect(screen.queryByRole("region")).not.toBeInTheDocument();
  vi.setSystemTime(new Date("2027-04-02T09:00:00Z"));
  respond({ ...november, window_id: "fifa-men-imw-2027-03", show_from: "2027-04-02", show_until: "2027-04-04", expires_at: "2027-04-04T23:00:00Z" });
  render(await InternationalBreakReminder());
  expect(screen.getByRole("region", { name: "International break reminder" })).toBeInTheDocument();
});

it("closes in other tabs when one tab dismisses", () => {
  const reminder = parseInternationalBreak({ calendar, reminder: november })!;
  render(<InternationalBreakBanner reminder={reminder} />);
  expect(screen.getByRole("region")).toBeInTheDocument();
  act(() => {
    localStorage.setItem(STORAGE_KEY, reminder.windowId);
    window.dispatchEvent(new StorageEvent("storage", { key: STORAGE_KEY }));
  });
  expect(screen.queryByRole("region")).not.toBeInTheDocument();
});

it("hides when the open tab passes Sunday midnight", async () => {
  const reminder = parseInternationalBreak({ calendar, reminder: november })!;
  vi.useRealTimers();
  vi.useFakeTimers({ now: new Date("2026-11-22T22:59:59Z") });
  render(<InternationalBreakBanner reminder={reminder} />);
  expect(screen.getByRole("region")).toBeInTheDocument();
  await act(async () => { vi.advanceTimersByTime(1_000); });
  expect(screen.queryByRole("region")).not.toBeInTheDocument();
});

it("renders nothing on the server so a dismissed reminder never flashes", () => {
  const reminder = parseInternationalBreak({ calendar, reminder: november })!;
  expect(renderToString(<InternationalBreakBanner reminder={reminder} />)).toBe("");
});

it("shows nothing without a verified men's reminder", async () => {
  respond(null);
  expect(render(await InternationalBreakReminder()).container).toBeEmptyDOMElement();
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({ calendar: { ...calendar, scope: "SENIOR_WOMEN" }, reminder: november })));
  expect(render(await InternationalBreakReminder()).container).toBeEmptyDOMElement();
  respond({ ...november, competitions: [] });
  expect(render(await InternationalBreakReminder()).container).toBeEmptyDOMElement();
  vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 503 })));
  expect(render(await InternationalBreakReminder()).container).toBeEmptyDOMElement();
  vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("network down"); }));
  expect(render(await InternationalBreakReminder()).container).toBeEmptyDOMElement();
});
