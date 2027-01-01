import { expect, test, type Locator } from "@playwright/test";
import { API_URL, asUser, clock, registerFreshUser, signIn } from "./helpers";

const NAME = "FictionalLongUnbreakableMedicationName".repeat(4);

/** Check actual glyph ranges, not just the presence of a node with clipped text. */
async function completeText(node: Locator) {
  await node.scrollIntoViewIfNeeded();
  expect(await node.evaluate(el => {
    const style = getComputedStyle(el);
    const range = document.createRange(); range.selectNodeContents(el);
    const box = el.getBoundingClientRect();
    return style.textOverflow !== "ellipsis" && style.webkitLineClamp !== "1" &&
      [...range.getClientRects()].every(r => r.left >= box.left - 1 && r.right <= box.right + 1 &&
        r.top >= box.top - 1 && r.bottom <= box.bottom + 1) && el.scrollWidth <= el.clientWidth + 1;
  })).toBe(true);
}

// Reduced viewports are layout checks. Genuine browser 200% zoom is a separate owner gate.
test("complete twelve-slot medication cards and actions at every supported width and theme", async ({page, request}) => {
  const user = await registerFreshUser(request);
  const response = await asUser(request, user).post(`/families/${user.familyId}/supplements`, {
    data: {member_id: user.selfMemberId, kind: "medication", name: NAME, dose: 10, dose_unit: "mg",
      started_on: "2026-09-07", schedule: {pattern: "weekdays", every: 1, weekdays: [0],
        anchor_date: "2026-09-07", slots: Array.from({length: 12}, (_, i) => ({time: `${String(i + 8).padStart(2, "0")}:00`, label: null})),
        remind: false, tz: "Europe/London"}},
  });
  expect(response.ok(), await response.text()).toBe(true);
  await signIn(page, user);
  await page.goto(`/medications/${user.selfMemberId}`);
  for (const width of [320, 390, 768, 1440]) {
    await page.setViewportSize({width, height: 1000});
    for (const dark of [false, true]) {
      await page.evaluate(on => document.documentElement.classList.toggle("dark", on), dark);
      const name = page.getByText(NAME, {exact: true});
      await expect(name).toBeVisible(); await completeText(name);
      const meta = page.getByText(/12 times a day/);
      await expect(meta).toContainText(await clock(page, "19:00")); await completeText(meta);
      await completeText(page.getByText(/^Next due:/));
      await expect(page.getByText(/^(0\/12 today|Not due today)$/)).toBeVisible();
      const actions = page.getByRole("button", {name: "Medication actions"});
      await actions.scrollIntoViewIfNeeded(); await actions.click();
      for (const action of ["Edit", "Stop taking", "Delete"]) {
        await completeText(page.getByRole("menuitem", {name: action, exact: true}));
      }
      await page.getByRole("menuitem", {name: "Edit", exact: true}).click();
      const dialog = page.getByRole("dialog", {name: "Edit medication"});
      await expect(dialog.getByLabel(/^Time \d+$/)).toHaveCount(12);
      for (const control of await dialog.getByLabel(/^Time \d+$|^When \d+$|^Remove (the \d\d:\d\d dose|dose \d+)$/).all()) {
        await control.scrollIntoViewIfNeeded();
        const box = await control.boundingBox();
        expect(box!.x).toBeGreaterThanOrEqual(0); expect(box!.x + box!.width).toBeLessThanOrEqual(width);
      }
      await page.keyboard.press("Escape");
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    }
  }
});

for (const mode of ["contrast", "motion"] as const) {
  test(`dated history inspection ${mode} opens and dismisses without writes`, async ({page, request}) => {
    await page.clock.install({time: new Date("2026-09-07T12:00:00Z")});
    const user = await registerFreshUser(request);
    const api = asUser(request, user);
    const created = await api.post(`${API_URL}/families/${user.familyId}/supplements`, {
      data: {member_id: user.selfMemberId, kind: "medication", name: "Example inspection medicine", frequency: "daily", started_on: "2026-09-01"}});
    expect(created.ok()).toBe(true);
    const row = await created.json();
    for (const data of [{taken_at: "2026-09-06T08:02:00Z", dose: "2.5 mg"}, {taken_on: "2026-09-06"}]) {
      const logged = await api.post(`${API_URL}/families/${user.familyId}/supplements/${row.id}/log`, {data});
      expect(logged.ok(), await logged.text()).toBe(true);
    }
    await signIn(page, user);
    await page.emulateMedia(mode === "contrast" ? {forcedColors: "active", contrast: "more"} : {reducedMotion: "reduce"});
    const writes: string[] = [];
    page.on("request", r => { if (["POST", "PATCH", "DELETE"].includes(r.method()) && /supplement/.test(r.url())) writes.push(r.method()); });
    await page.goto(`/medications/${user.selfMemberId}`);
    const day = page.getByRole("button", {name: /^Sunday, September 6 —/});
    await day.scrollIntoViewIfNeeded(); await day.focus();
    expect(await day.evaluate(el => getComputedStyle(el).outlineStyle)).not.toBe("none");
    await day.press("Enter");
    const card = page.getByRole("region", {name: "Sunday, September 6"});
    await expect(card.getByText("Time not recorded", {exact: true})).toBeVisible();
    await expect(card.getByText(/ · 2\.5 mg$/)).toBeVisible();
    await expect(card.getByText(/2 taken/)).toBeVisible();
    for (const button of await card.getByRole("button").all()) {
      await button.scrollIntoViewIfNeeded(); expect((await button.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    }
    await card.getByRole("button", {name: "Remove"}).first().click();
    const confirm = page.getByRole("dialog", {name: "Remove this entry?"});
    await expect(confirm).toContainText("Example inspection medicine");
    if (mode === "motion") expect(await confirm.evaluate(el => getComputedStyle(el).animationName)).toBe("none");
    await confirm.getByRole("button", {name: "Go back"}).click();
    expect(writes).toEqual([]);
    const grid = page.getByRole("grid", {name: "Dose history"});
    const on = (date: string) => grid.locator(`[data-history-date="${date}"]`);
    await expect(grid.getByRole("row")).toHaveCount(5);
    await expect(grid.locator('button[tabindex="0"]')).toHaveCount(1);
    await day.press("ArrowUp"); await expect(on("2026-08-30")).toBeFocused();
    await page.keyboard.press("Home"); await expect(on("2026-08-24")).toBeFocused();
    await page.keyboard.press("End"); await expect(on("2026-08-30")).toBeFocused();
    await page.keyboard.press("Space");
    await expect(page.getByRole("region", {name: "Sunday, August 30"})).toContainText("outside active period");
    await page.keyboard.press("Tab");
    expect(await grid.evaluate(el => el.contains(document.activeElement))).toBe(false);
    // The year opens on its newest week, moves by week and by day, and its month names never touch.
    await page.getByRole("tab", {name: "1 year", exact: true}).click();
    await expect(grid.getByRole("row")).toHaveCount(7);
    await expect(on("2026-09-07")).toBeInViewport();
    await on("2026-08-29").focus();
    await page.keyboard.press("ArrowUp"); await expect(on("2026-08-28")).toBeFocused();
    await page.keyboard.press("ArrowLeft"); await expect(on("2026-08-21")).toBeFocused();
    await page.keyboard.press("PageUp"); await expect(on("2026-07-21")).toBeFocused();
    await on("2026-03-01").focus();
    await page.getByRole("tab", {name: "5 weeks", exact: true}).click();
    await expect(grid.locator('button[tabindex="0"]')).toHaveAttribute("data-history-date", "2026-08-10");
    await expect(page.getByRole("status").filter({hasText: "Visible dates:"})).toContainText("Active date:");
    expect(writes).toEqual([]);
    await page.screenshot({path: test.info().outputPath(`history-${mode}.png`), fullPage: true});
  });
}
