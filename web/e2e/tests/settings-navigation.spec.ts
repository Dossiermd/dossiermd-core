import {readFileSync} from "node:fs";
import {expect, test, type Page} from "@playwright/test";
import {API_URL, asUser, registerFreshUser, signIn} from "./helpers";
import {kathmanduTimezone} from "./settings-timezone";

// Real stack, real shell. One fictional account per viewport, reused for every journey.
// Keep credentials and recovery material out of browser artifacts.
test.use({trace: "off", screenshot: "off", video: "off"});
const fixture = JSON.parse(readFileSync(new URL("../../../tests/fixtures/settings_navigation_v1.json", import.meta.url), "utf8")) as {
  sections: {id: string; label: string}[];
  leaves: {id: string; web: string | null; web_steps?: string[]; web_destination?: string}[];
};
async function activate(page: Page, name: string, root = page.getByRole("main")) {
  const action = root.getByRole("link", {name, exact: true}).or(root.getByRole("button", {name, exact: true}));
  await expect(action).toHaveCount(1);
  await action.click();
}
async function openMenu(page: Page) {
  const button = page.getByRole("button", {name: "Open menu", exact: true});
  if (await button.isVisible()) await button.click();
}
async function settings(page: Page) {
  await openMenu(page);
  await page.getByRole("link", {name: "Settings", exact: true}).click();
}

async function walkSections(page: Page, width: number) {
  for (const section of fixture.sections) {
      if (await page.getByRole("button", {name: "Back to settings"}).isVisible()) await page.getByRole("button", {name: "Back to settings"}).click();
      const link = page.getByRole("navigation", {name: "Settings sections"}).getByRole("link", {name: section.label, exact: true});
      await link.focus();
      await page.keyboard.press("Tab");
      await page.keyboard.press("Shift+Tab");
      await expect(link).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(page.locator(`#${section.id}-heading`)).toBeFocused();
      if (width === 1280) await expect(link).toHaveAttribute("aria-current", "true");
    }
}

for (const width of [1280, 390]) {
  test(`settings and complete navigation at ${width}px`, async ({page, request}) => {
    test.setTimeout(300_000);
    // Sign-in checks the server's signed key epoch against this browser's clock (15 minutes of
    // skew are absorbed), so the frozen clock starts at the real time, never a fixed date.
    await page.clock.setFixedTime(new Date());
    await page.setViewportSize({width, height: 1000});
    const account = await registerFreshUser(request, "Fictional Settings Patient");
    const api = asUser(request, account);
    const preferences = await api.patch(`${API_URL}/me`, { data: {
      country: "GB", timezone: "Europe/London", hidden_features: ["future_key"],
    }});
    expect(preferences.ok()).toBe(true);
    // Account is family-capable for this inventory loop. Capability edge cases live in
    // real-provider Vitest/native tests; never treat a missing control as a skipped leaf.
    const usageReply = await api.get(`${API_URL}/families/${account.familyId}/usage`);
    expect(usageReply.ok()).toBe(true);
    const usage = await usageReply.json();
    expect((usage.member_seats == null || usage.member_seats > 1) &&
      (usage.user_seats == null || usage.user_seats > 1), "Inventory acceptance needs the synthetic family-capable stack").toBe(true);
    await signIn(page, account);
    const writes: string[] = [];
    page.on("request", r => { if (r.method() === "PATCH" && new URL(r.url()).pathname.endsWith("/me")) writes.push(r.postData() ?? ""); });
    await settings(page);
    await walkSections(page, width);
    await page.goBack();
    // The mobile Back control replaces each section with its index; desktop
    // anchors keep the preceding section in history.
    await expect(page).toHaveURL(width === 390 ? /\/settings$/ : /#security$/);
    await page.goForward();
    await expect(page).toHaveURL(/#advanced$/);
    expect(writes).toEqual([]);
    const before = await (await api.get(`${API_URL}/me`)).json();
    expect(before.hidden_features).toEqual(["future_key"]);

    await settings(page);
    await activate(page, "Profile", page.getByRole("navigation", {name: "Settings sections"}));
    await page.getByLabel("Display name", {exact: true}).fill("Unsaved fictional draft");
    if (width === 390) await page.getByRole("button", {name: "Back to settings"}).click();
    else await activate(page, "Appearance", page.getByRole("navigation", {name: "Settings sections"}));
    await page.getByRole("button", {name: "Keep editing"}).click();
    await expect(page.getByLabel("Display name", {exact: true})).toHaveValue("Unsaved fictional draft");
    if (width === 390) await page.getByRole("button", {name: "Back to settings"}).click();
    else await activate(page, "Appearance", page.getByRole("navigation", {name: "Settings sections"}));
    await page.getByRole("button", {name: "Discard changes"}).click();
    await settings(page);
    await activate(page, "Dates, times & units", page.getByRole("navigation", {name: "Settings sections"}));
    await page.route("**/me", async route => {
      if (route.request().method() === "PATCH") {
        await page.unroute("**/me");
        await route.fulfill({status: 503, contentType: "application/json", body: '{"detail":"Fictional retry"}'});
      } else await route.continue();
    });
    const dates = page.getByRole("group", {name: "Date format", exact: true});
    await dates.getByRole("combobox", {name: "Date format", exact: true}).selectOption("ymd");
    await dates.getByRole("button", {name: "Retry Date format: YYYY-MM-DD"}).click();
    await expect(dates.getByRole("status")).toHaveText("Saved");
    const timezone = kathmanduTimezone(await page.evaluate(() =>
      (Intl as unknown as {supportedValuesOf(key: string): string[]}).supportedValuesOf("timeZone")));
    await page.getByRole("combobox", {name: "Timezone", exact: true}).click();
    await page.getByRole("option", {name: timezone, exact: true}).click();
    // ProfileUpdate trims whitespace and preserves valid aliases (test_profile_unit_system.py).
    await expect.poll(async () => (await (await api.get(`${API_URL}/me`)).json()).timezone).toBe(timezone);

    // 200% text checks focus/section controls independently from the inventory loop.
    if (width === 390) await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
    if (width === 390) {
      await settings(page);
      await walkSections(page, width);
    }
    await openMenu(page);
    await page.getByRole("link", {name: "More features", exact: true}).click();
    await expect(page.locator("#features-heading")).toBeFocused();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({path: test.info().outputPath(`settings-chooser-${width}.png`), fullPage: true});
    await page.evaluate(() => { document.documentElement.style.fontSize = ""; });
    const navigationWrites = writes.length;
    for (const leaf of fixture.leaves.filter(row => row.web !== null)) {
      await settings(page);
      for (const step of leaf.web_steps!) {
        const separator = step.indexOf(":");
        const scope = separator < 0 ? "" : step.slice(0, separator);
        const label = separator < 0 ? step : step.slice(separator + 1);
        if (scope === "nav" || !scope) await openMenu(page);
        const root = scope === "nav" ? page.getByRole("navigation", {name: "Primary"}) :
          scope === "section" ? page.getByRole("navigation", {name: "Settings sections"}) :
          scope === "page" ? page.getByRole("main") : scope ? page.locator(`#${scope}`) : page.locator("body");
        await activate(page, label, root);
      }
      const expected = (leaf.web_destination ?? leaf.web!).replace("mem_self", account.selfMemberId);
      await expect.poll(() => { const u = new URL(page.url()); return u.pathname + u.search + u.hash; }, {message: leaf.id}).toBe(expected);
      await expect(page.getByRole("heading", {name: "Something went wrong on this page"})).toHaveCount(0);
    }
    expect(writes).toHaveLength(navigationWrites);
    expect((await (await api.get(`${API_URL}/me`)).json()).hidden_features).toEqual(["future_key"]);
    await page.screenshot({path: test.info().outputPath(`settings-navigation-${width}.png`), fullPage: true});
  });
}
