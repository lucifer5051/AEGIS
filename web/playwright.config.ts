import { defineConfig, devices } from "@playwright/test";

/**
 * End-to-end checks for the SAGE workstation.
 *
 * The app binds a random loopback port and mints a per-launch token, so the
 * suite runs against a live instance instead of starting one itself:
 *
 *   SAGE_E2E_URL=http://127.0.0.1:<port> SAGE_E2E_TOKEN=<token> npm run e2e
 *
 * Both values are in %LOCALAPPDATA%\SAGE\sage.lock.
 */
export default defineConfig({
  testDir: "./tests/e2e",
  timeout: 180_000,
  expect: { timeout: 30_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [["list"]],
  use: {
    baseURL: process.env.SAGE_E2E_URL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    launchOptions: process.env.SAGE_E2E_CHROME
      ? { executablePath: process.env.SAGE_E2E_CHROME }
      : undefined,
  },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 900 } } },
    { name: "phone", use: { ...devices["Pixel 7"] } },
  ],
});
