import { defineConfig, devices } from "@playwright/test";

/**
 * The production Compose file, end to end: compose.selfhost.yml brought up as a server would run
 * it (.github/scripts/selfhost-gate.sh), with the browser reaching the edge by its host names over HTTPS.
 * Traces and video stay off: the journeys type passwords. first-use.spec.ts keeps its own picture
 * of each step in screenshots/.
 */
export default defineConfig({
  testDir: "selfhost",
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: "list",
  timeout: 120_000,
  expect: { timeout: 20_000 },
  use: {
    ...devices["Desktop Chrome"],
    baseURL: "https://app.dossier.test",
    // The edge's certificate comes from Caddy's own local CA in this stack.
    ignoreHTTPSErrors: true,
    actionTimeout: 20_000,
    locale: "en-US",
    timezoneId: "UTC",
    trace: "off",
    screenshot: "off",
    video: "off",
    launchOptions: {
      // The test host names point at this machine's edge, without touching /etc/hosts.
      args: ["--host-resolver-rules=MAP *.dossier.test 127.0.0.1"],
      ...(process.env.E2E_CHROMIUM_PATH ? { executablePath: process.env.E2E_CHROMIUM_PATH } : {}),
    },
  },
});
