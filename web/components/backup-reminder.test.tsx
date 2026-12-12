import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { BackupReminder } from "@/components/backup-reminder";
import fixture from "@/test-fixtures/backup-status.json";

const disconnected = {
  ...fixture, active: null, reminder_due: true,
  destination: { ...fixture.destination, check: { ...fixture.destination.check, state: "DISCONNECTED", message: "Connect the enrolled backup drive.", drive: null } },
};

function memoryStorage() {
  const items = new Map<string, string>();
  return { getItem: (key: string) => items.get(key) ?? null, setItem: (key: string, value: string) => { items.set(key, value); } };
}

beforeEach(() => vi.stubGlobal("localStorage", memoryStorage()));
afterEach(() => vi.unstubAllGlobals());

it("asks for the drive on the landing page and stays closed after dismissal", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => Response.json(disconnected)));
  const { unmount } = render(await BackupReminder({ now: new Date("2026-12-31T09:00:00Z") }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Connect the backup drive.");
  expect(screen.getByRole("link", { name: "Backup & Recovery" })).toHaveAttribute("href", "/admin/backup");
  await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  unmount();
  render(await BackupReminder({ now: new Date("2026-12-31T10:00:00Z") }));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("shows nothing when backup status is unavailable", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 503 })));
  const { container } = render(await BackupReminder({}));
  expect(container).toBeEmptyDOMElement();
});
