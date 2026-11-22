import { defineConfig, devices } from "@playwright/test";

// Admin pages fetch on the server, so the web server is pointed at an API:
// the real backend when a harness provides one, otherwise a deterministic mock.
const port = Number(process.env.PLAYWRIGHT_WEB_PORT ?? 3009);
const origin = `http://127.0.0.1:${port}`;
const backend = process.env.MATCHFORGE_REMEDIATION_BACKEND;
const wsEndpoint = backend && process.env.MATCHFORGE_CI_PLAYWRIGHT_WS;
const mockPort = Number(process.env.MOCK_ADMIN_PORT ?? 58097);

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  use: {
    baseURL: origin,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    ...(wsEndpoint ? { connectOptions: { wsEndpoint } } : {}),
  },
  webServer: [
    ...(backend ? [] : [{
      command: "node e2e/mock-admin-api.mjs",
      url: `http://127.0.0.1:${mockPort}/healthz`,
      env: { MOCK_ADMIN_PORT: String(mockPort), MOCK_ADMIN_ORIGIN: origin },
      reuseExistingServer: false,
      timeout: 15_000,
    }]),
    {
      command: `pnpm next start --hostname 127.0.0.1 --port ${port}`,
      url: origin,
      env: { MATCHFORGE_API_URL: backend ?? `http://127.0.0.1:${mockPort}`, WEB_ORIGIN: origin },
      reuseExistingServer: false,
      gracefulShutdown: { signal: "SIGTERM", timeout: 5_000 },
      timeout: 60_000,
    },
  ],
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 1000 } } },
    { name: "mobile", use: { ...devices["iPhone 13"] } },
  ],
});
