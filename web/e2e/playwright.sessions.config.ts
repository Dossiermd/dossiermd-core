import { defineConfig, chromium } from "./session-playwright";
import { existsSync } from "node:fs";

const profile = process.env.DM_SESSION_E2E_PROFILE ?? "adapter";
if (profile === "release" && process.env.DM_SESSION_E2E_LOOPBACK === "1") throw new Error("Release acceptance requires the full HTTPS matrix");
if (!["adapter", "release"].includes(profile)) throw new Error("Select adapter or release explicitly");
for (const name of ["DM_TEST_DATABASE_URL", "DM_TEST_REDIS_URL"]) {
  if (!process.env[name]) throw new Error(`Missing disposable ${name}; session browser gate was not executed`);
}
if (process.env.DM_SESSION_E2E_DISPOSABLE !== "1") throw new Error("Set DM_SESSION_E2E_DISPOSABLE=1");
const executablePath = process.env.E2E_CHROMIUM_PATH ?? chromium.executablePath();
if (!existsSync(executablePath)) throw new Error("Pinned viewer Chromium is not installed; no download fallback");

export default defineConfig({
  testDir: "./tests", testMatch: process.env.DM_SESSION_E2E_LOOPBACK === "1" ? ["session-loopback.spec.ts"] : ["session-boundaries.spec.ts", "operator-session.spec.ts"],
  globalSetup: "./sessions-setup.ts", reporter: [["./sessions-reporter.ts"]],
  workers: 1, fullyParallel: false, retries: 0, forbidOnly: true, timeout: 60000,
  expect: { timeout: 15000 }, outputDir: "/tmp/dossier-session-results",
  use: { browserName: "chromium", locale: "en-GB", timezoneId: "UTC", ignoreHTTPSErrors: true,
    // Failure artifacts are uploaded by the workflow; the stack is throwaway, so nothing here is sensitive.
    trace: "retain-on-failure", video: "off", screenshot: "only-on-failure", actionTimeout: 10000,
    launchOptions: { executablePath, ignoreDefaultArgs: ["--disable-back-forward-cache"], args: ["--host-resolver-rules=MAP *.dossiermd.test 127.0.0.1, MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1", "--no-proxy-server", "--enable-features=BackForwardCache"] },
  },
});
