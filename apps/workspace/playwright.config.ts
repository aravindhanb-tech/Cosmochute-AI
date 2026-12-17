// Real end-to-end tests: Microsoft Edge (installed with Windows) drives the Vite app, which talks to the real Cosmo
// HTTP server started by eval/live/backend_harness.py (strict sign-in, Cedar + OpenFGA, kernel, approvals, SSE).
// No Docker and no model calls. Set COSMO_E2E_BROWSER=chromium to use Playwright's own Chromium instead.
import { defineConfig } from "@playwright/test";

export const API_PORT = Number(process.env.COSMO_E2E_API_PORT ?? 18011);
export const WEB_PORT = Number(process.env.COSMO_E2E_WEB_PORT ?? 1421);
const channel = process.env.COSMO_E2E_BROWSER === "chromium" ? undefined : "msedge";

export default defineConfig({
  testDir: "e2e",
  fullyParallel: false,
  workers: 1,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: [["list"]],
  globalSetup: "./e2e/global-setup.ts",
  use: {
    baseURL: `http://127.0.0.1:${WEB_PORT}`,
    ...(channel ? { channel } : {}),
    permissions: ["microphone", "notifications"],
    launchOptions: { args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"] },
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  webServer: {
    command: "npx vite",
    url: `http://127.0.0.1:${WEB_PORT}`,
    reuseExistingServer: false,
    timeout: 120_000,
    env: { COSMO_WORKSPACE_PORT: String(WEB_PORT), COSMO_API_URL: `http://127.0.0.1:${API_PORT}` },
  },
});
