import { defineConfig, devices } from "@playwright/test";

/**
 * The archive opened the way a person opens it: a folder on disk, `file://`, one browser.
 *
 * There is deliberately **no `webServer` and no `baseURL`** — a dev server is precisely what
 * this suite exists to do without. Every test navigates to an absolute `file://` path into
 * `.e2e-archive/` (built by `scripts/assemble-fixture-archive.mjs`), so the bundle, the
 * stylesheet, the injected shard scripts and every document/photo/preview have to resolve as
 * relative references from an arbitrary directory — the one class of failure a served origin
 * cannot reproduce.
 *
 * Chromium only: the committed bundle is one classic script for exactly the reason that it
 * must run in *any* browser, and a second engine here would buy coverage of the engine rather
 * than of the archive. Serial (`workers: 1`) because the tests share one directory on disk and
 * one of them tampers with `boot.js` in place.
 */
export default defineConfig({
  testDir: "./e2e",
  // The real-archive clinical suite has its own config (playwright.clinical.config.ts).
  testIgnore: "**/clinical-archives.spec.ts",
  globalSetup: "./e2e/global-setup.ts",
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: process.env.CI ? "line" : [["list"]],
  timeout: 30_000,
  expect: { timeout: 10_000 },
  use: {
    ...devices["Desktop Chrome"],
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "off",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
