import { defineConfig, devices } from "@playwright/test";

// These require the isolated session runtime, scratch stores and private proxy setup.
const sessionSuites = ["**/session-boundaries.spec.ts", "**/operator-session.spec.ts", "**/session-loopback.spec.ts"];
// The decimal key-event evidence runs only from decimal.playwright.config.ts, which disables page artifacts.
// capability-transport runs only from capability.playwright.config.ts (no traces/video/screenshots).
const excludedSuites = [...sessionSuites, "**/onboarding-locale.spec.ts", "**/capability-transport.spec.ts"];
// The clinical journey needs its own isolated synthetic stack (docker-compose.clinical.yml,
// API :27400, built preview :27401), so it runs only in its own project, never in "chromium".
const clinicalSpec = "clinical-correctness.spec.ts";
// The sharing/portability journeys run only in their own project (artifacts off: the recent-auth
// prompt types a password), never also in "chromium". The doctor-sharing journey runs there too.
const portabilitySpecs = ["**/your-data-plan.spec.ts", "**/doctor-sharing.spec.ts"];

/**
 * The reported regimen / quick-add journeys, end to end, against a RUNNING stack (the
 * regimen schedules design). There is
 * deliberately no `webServer`: the SPA alone proves nothing without the API, worker and
 * database behind it, so the stack is brought up first (see README.md) and these tests only
 * point a browser at it.
 *
 * Serial (`workers: 1`): every test registers its own account, and `/auth/register` allows
 * ten sign-ups per IP per hour — running them side by side buys nothing but 429s.
 *
 * `timezoneId: "UTC"` because the API container's "today" is the UTC date: a dose logged for
 * the browser's today must land on the day the server counts, or "1 of 1 today" flakes in the
 * hour around local midnight. `locale` is pinned so the clock the app formats is the same on
 * every machine (en-US → 12-hour).
 */
export default defineConfig({
  // The root directory, so the root-level clinical spec is discovered without moving journeys.
  testDir: ".",
  testMatch: ["tests/**/*.spec.ts", clinicalSpec],
  testIgnore: excludedSuites,
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: process.env.CI ? "list" : [["list"], ["html", { open: "never" }]],
  timeout: 90_000,
  expect: { timeout: 15_000 },
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:7401",
    // A control that isn't there fails in seconds, not after the whole test timeout.
    actionTimeout: 15_000,
    locale: "en-US",
    timezoneId: "UTC",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "off",
  },
  projects: [
    {
      name: "chromium",
      // Project values replace root values; keep the session exclusions here too.
      testIgnore: [...excludedSuites, ...portabilitySpecs, `**/${clinicalSpec}`],
      use: {
        ...devices["Desktop Chrome"],
        // An already-installed Chromium instead of `npx playwright install chromium` — for
        // machines that must not download browsers. It must be the revision the pinned
        // Playwright expects (see README.md); any other build is unsupported.
        launchOptions: process.env.E2E_CHROMIUM_PATH
          ? { executablePath: process.env.E2E_CHROMIUM_PATH }
          : {},
      },
    },
    {
      // Run by .github/scripts/clinical-browser-gate.sh against the isolated clinical stack.
      // Traces, screenshots and video stay off: the journey types a password.
      name: "clinical-correctness",
      testMatch: clinicalSpec,
      use: {
        ...devices["Desktop Chrome"],
        baseURL: process.env.E2E_BASE_URL ?? "http://localhost:27401",
        trace: "off",
        screenshot: "off",
        video: "off",
        launchOptions: process.env.E2E_CHROMIUM_PATH
          ? { executablePath: process.env.E2E_CHROMIUM_PATH }
          : {},
      },
    },
    {
      name: "sharing-portability-browser",
      testMatch: portabilitySpecs,
      use: {
        ...devices["Desktop Chrome"],
        // A failing journey keeps its trace: the users, passwords
        // and tokens it records are fictional and die with the disposable stack, and an
        // intermittent failure is otherwise undiagnosable. The workflow uploads only trace.zip.
        trace: "retain-on-failure",
        screenshot: "off",
        video: "off",
      },
    },
  ],
});
