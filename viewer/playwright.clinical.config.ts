import { defineConfig, devices } from "@playwright/test";

/**
 * The viewer over the clinical fixture's PRODUCTION-EMITTED archives
 * (`DM_CLINICAL_ARCHIVE_DIR`/{rows,packed,live-rows,live-packed}), `file://`, no network.
 * A standalone config without the fixture-archive global setup (it never needs `.e2e-archive`),
 * and the spec itself fails when a required archive is missing.
 */
export default defineConfig({
  testDir: "./e2e",
  testMatch: "clinical-archives.spec.ts",
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: process.env.CI ? "line" : [["list"]],
  timeout: 30_000,
  expect: { timeout: 10_000 },
  use: { ...devices["Desktop Chrome"], trace: "off", screenshot: "off", video: "off" },
  projects: [{ name: "clinical-archives", use: { ...devices["Desktop Chrome"] } }],
});
