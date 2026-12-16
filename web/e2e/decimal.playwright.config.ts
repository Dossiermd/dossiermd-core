import { defineConfig } from "@playwright/test";
import base from "./playwright.config";

// Key-event evidence must never acquire auth/recovery page snapshots on failure.
// A standalone config, NOT defineConfig(base, …): that merges projects by name, so the base
// chromium project's testIgnore (which excludes this spec) and the portability project would
// survive and the decimal suite would never be discovered.
process.env.PLAYWRIGHT_NO_COPY_PROMPT = "1";

const ARTIFACTS = { trace: "off", video: "off", screenshot: "off" } as const;
const chromiumLaunch = process.env.E2E_CHROMIUM_PATH ? { executablePath: process.env.E2E_CHROMIUM_PATH } : {};

export default defineConfig({
  testDir: "./tests",
  testMatch: "onboarding-locale.spec.ts",
  testIgnore: [],
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: !!process.env.CI,
  reporter: "list",
  timeout: base.timeout,
  expect: base.expect,
  use: {
    ...base.use,
    locale: "de-DE",
    timezoneId: "Europe/Berlin",
    ...ARTIFACTS,
  },
  projects: [
    { name: "chromium", metadata: { artifacts: ARTIFACTS }, use: { browserName: "chromium", ...ARTIFACTS, launchOptions: chromiumLaunch } },
    { name: "firefox", metadata: { artifacts: ARTIFACTS }, use: { browserName: "firefox", ...ARTIFACTS } },
    { name: "webkit", metadata: { artifacts: ARTIFACTS }, use: { browserName: "webkit", ...ARTIFACTS } },
  ],
});
