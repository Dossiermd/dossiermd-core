import { defineConfig, devices } from "@playwright/test";

// Separate from the assembled Maya fixture: this consumes a freshly restored real archive.
export default defineConfig({
  testDir: "./drill",
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: "list",
  timeout: 30_000,
  expect: { timeout: 10_000 },
  use: { ...devices["Desktop Chrome"], trace: "off", screenshot: "off", video: "off" },
  projects: [{ name: "restored-archive", use: { ...devices["Desktop Chrome"] } }],
});
