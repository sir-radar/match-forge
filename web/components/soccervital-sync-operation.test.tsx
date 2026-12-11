import { render, screen, fireEvent } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { SoccerVitalSyncOperation } from "./soccervital-sync-operation";

function mockSyncState(overrides: Record<string, unknown> = {}) {
  return {
    loading: false,
    accessDenied: false,
    runs: [],
    active: [],
    actionErrors: {},
    submitting: {},
    providerConfiguration: {
      fotmob_enabled: true,
      pitchapi_enabled: true,
      operational_sync_interval: "2m",
      soccervital_enabled: true,
      soccervital_live_enabled: true,
    },
    operation: () => undefined,
    laneBusy: () => false,
    retryBlocked: () => false,
    startSoccerVital: vi.fn().mockResolvedValue(undefined),
    stop: vi.fn().mockResolvedValue(undefined),
    retry: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  } as never;
}

describe("SoccerVitalSyncOperation", () => {
  it("submits selected mode, dates, and details limit for SOCCERVITAL_SYNC", () => {
    const sync = mockSyncState();
    render(<SoccerVitalSyncOperation sync={sync} type="SOCCERVITAL_SYNC" />);

    fireEvent.change(screen.getByLabelText(/Sync mode/i), { target: { value: "events" } });
    fireEvent.change(screen.getByLabelText(/SoccerVital from date/i), { target: { value: "2026-12-10" } });
    fireEvent.change(screen.getByLabelText(/SoccerVital through date/i), { target: { value: "2026-12-11" } });
    fireEvent.change(screen.getByLabelText(/Details limit/i), { target: { value: "15" } });
    fireEvent.click(screen.getByRole("button", { name: /Sync SoccerVital Now/i }));

    expect((sync as unknown as { startSoccerVital: ReturnType<typeof vi.fn> }).startSoccerVital).toHaveBeenCalledWith(
      "SOCCERVITAL_SYNC",
      {
        mode: "events",
        details_limit: 15,
        from_date: "2026-12-10",
        date: "2026-12-11",
      },
    );
  });

  it("allows manual SOCCERVITAL_LIVE when provider is enabled even if scheduled polling is off, and disables when provider is off", () => {
    const sync = mockSyncState({
      providerConfiguration: {
        fotmob_enabled: true,
        pitchapi_enabled: true,
        operational_sync_interval: "2m",
        soccervital_enabled: true,
        soccervital_live_enabled: false,
      },
    });
    const { rerender } = render(<SoccerVitalSyncOperation sync={sync} type="SOCCERVITAL_LIVE" />);
    expect(screen.getByRole("button", { name: /Sync SoccerVital Live Now/i })).toBeEnabled();

    rerender(
      <SoccerVitalSyncOperation
        sync={mockSyncState({
          providerConfiguration: {
            fotmob_enabled: true,
            pitchapi_enabled: true,
            operational_sync_interval: "2m",
            soccervital_enabled: false,
            soccervital_live_enabled: false,
          },
        })}
        type="SOCCERVITAL_LIVE"
      />,
    );
    expect(screen.getByRole("button", { name: /Sync SoccerVital Live Now/i })).toBeDisabled();
  });
});
