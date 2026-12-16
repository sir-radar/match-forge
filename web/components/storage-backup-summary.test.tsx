import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { StorageBackupSummary } from "@/components/storage-backup-summary";
import fixture from "@/test-fixtures/backup-status.json";

afterEach(() => vi.unstubAllGlobals());

it("shows the newest verified backup while the drive is disconnected", async () => {
  const check = { ...fixture.destination.check, state: "DISCONNECTED", drive: null };
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({ ...fixture, destination: { ...fixture.destination, check } })));
  render(await StorageBackupSummary());
  expect(screen.getByText("58.3 GB")).toBeVisible();
  expect(screen.getByText("External drive · MatchForge Backup")).toBeVisible();
  expect(screen.getByText("Not measured")).toBeVisible();
});

it("shows a status failure without implying a backup", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 503 })));
  render(await StorageBackupSummary());
  expect(screen.getByRole("alert")).toBeVisible();
  expect(screen.queryByText("Last verified backup")).not.toBeInTheDocument();
});
