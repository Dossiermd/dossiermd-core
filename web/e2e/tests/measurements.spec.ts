import { expect, test, type Page } from "@playwright/test";
import { registerFreshUser, signIn } from "./helpers";

// The 2026-09-26 Measurements quality remediation, end to end. Additive
// confidence over the vitest/pytest layers, which pin the same logic; these check the pieces
// compose in a real browser against a running stack.
//
// One fresh account for the whole file, shared by the journeys in order (serial): the sign-up
// limit (10 per IP per hour) is tight enough without spending one per journey. Each journey uses
// its own series, or builds on the previous one deliberately.

test.describe.configure({ mode: "serial" });

let page: Page;

test.beforeAll(async ({ browser, playwright }, testInfo) => {
  const request = await playwright.request.newContext();
  const user = await registerFreshUser(request, "E2E Measure");
  await request.dispose();
  // A page of our own (shared across the serial journeys) — so carry the project's `use`
  // options over by hand; `browser.newPage` doesn't apply them.
  const { baseURL, locale, timezoneId } = testInfo.project.use;
  page = await browser.newPage({ baseURL, locale, timezoneId });
  await signIn(page, user);
});

test.afterAll(async () => {
  await page?.close();
});

/** Open the Log dialog on the Measurements page and choose a metric. The dialog looks up the
 *  series' previous reading itself once the metric is chosen — let that land before typing. */
async function openLog(metric: string) {
  await page.getByRole("button", { name: "Log measurement" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Measurement").selectOption(metric);
  await page.waitForLoadState("networkidle");
  return dialog;
}

/** Log one weight reading; `confirm` goes through a soft prompt (the first "Save" only
 *  acknowledges it, and the button then reads "Save anyway", which commits). */
async function logWeight(value: string, confirm = false) {
  const dialog = await openLog("weight");
  await dialog.getByLabel("Value").fill(value);
  if (confirm) {
    await dialog.getByRole("button", { name: /^Save$/ }).click();
    await dialog.getByRole("button", { name: /Save anyway/ }).click();
  } else {
    await dialog.getByRole("button", { name: /^Save/ }).click();
  }
  await expect(page.getByRole("dialog")).toHaveCount(0);
}

test("A reversed blood pressure asks to confirm, then the tile reads High", async () => {
  await page.goto("/measurements", { waitUntil: "networkidle" });
  const dialog = await openLog("blood_pressure");
  await dialog.getByLabel("Systolic").fill("120");
  await dialog.getByLabel("Diastolic").fill("130"); // reversed

  // The swap concern is surfaced as it's typed. The first "Save" only acknowledges it — the
  // button then reads "Save anyway", and that click commits.
  await expect(page.getByText(/did you swap them/i)).toBeVisible();
  await dialog.getByRole("button", { name: /^Save$/ }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await dialog.getByRole("button", { name: /Save anyway/ }).click();

  // The blood-pressure tile itself shows the High verdict: 120 is inside the systolic band, so a
  // systolic-only status would have said Normal. Scoped to the tile holding this reading so a
  // "High" anywhere else on the page can't satisfy it.
  const tile = page.getByRole("button").filter({ hasText: "Blood pressure" }).filter({ hasText: "120/130" });
  await expect(tile.getByText("High", { exact: true })).toBeVisible();
});

test("An out-of-trend weight offers the alternate unit and does not save on the first click", async () => {
  await page.goto("/measurements", { waitUntil: "networkidle" });
  // First a normal weight, so the series has a previous reading to jump from.
  await logWeight("82.5");

  // Then a value that is really a lb reading typed as kg.
  const dialog = await openLog("weight");
  await dialog.getByLabel("Value").fill("181");
  await dialog.getByRole("button", { name: /^Save/ }).click();
  // The big-jump confirmation names the likely unit slip and nothing is committed yet.
  await expect(page.getByText(/Did you mean 181 lb\?/)).toBeVisible();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("One extreme weight can be focused away without dropping it from the chart", async () => {
  // Builds on the previous journey's 82.5 kg.
  await page.goto("/measurements", { waitUntil: "networkidle" });
  for (const v of ["82.0", "82.4", "82.6", "83.0"]) await logWeight(v);
  await logWeight("260", true); // a typo, confirmed through the big-jump prompt

  // The fitted axis is opt-in, and says what it leaves off.
  const focus = page.getByRole("button", { name: "Focus on usual readings" });
  await expect(focus).toHaveAttribute("aria-pressed", "false");
  await focus.click();
  await expect(focus).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByText("Focused on usual readings: 1 reading above the axis")).toBeVisible();

  // The analytics average is flagged as pulled up by it.
  await expect(page.getByText(/1 extreme reading pulls this average up/)).toBeVisible();
});

test("The Measurements page never scrolls sideways on a phone", async () => {
  // The page as the journeys above left it: several series, a chart, the analytics panel.
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/measurements", { waitUntil: "networkidle" });
  await expect(page.getByRole("button", { name: "Log measurement" })).toBeVisible();

  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
});
