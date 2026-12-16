import { defineConfig } from "@playwright/test";
import base from "./playwright.config";

// Capability evidence must never retain a token, handle or password in a
// trace, video, screenshot or HAR. Runs against the fixture API.
// A standalone config, NOT defineConfig(base, …): that merges projects by name, so the base
// projects' testIgnore (which excludes this spec) and the portability project would survive.
process.env.PLAYWRIGHT_NO_COPY_PROMPT = "1";

const ARTIFACTS = { trace: "off", video: "off", screenshot: "off" } as const;

export default defineConfig({
  testDir: "./tests",
  testMatch: "capability-transport.spec.ts",
  testIgnore: [],
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: !!process.env.CI,
  reporter: "list",
  timeout: base.timeout,
  expect: base.expect,
  use: { ...base.use, ...ARTIFACTS },
  projects: [
    {
      name: "capability",
      // Reported in --list output so tests/discovery can prove the artifacts are off.
      metadata: { artifacts: ARTIFACTS },
      use: {
        browserName: "chromium",
        ...ARTIFACTS,
        launchOptions: process.env.E2E_CHROMIUM_PATH ? { executablePath: process.env.E2E_CHROMIUM_PATH } : {},
      },
    },
  ],
});
