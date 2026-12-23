import { expect, test, type Locator } from "@playwright/test";
import { registerFreshUser, signIn } from "./helpers";

// Issue 2: "Remind me" only offered once-daily-style frequencies. The dose
// schedule editor now takes specific weekdays, meal-anchored times and timed reminders; the
// card describes the saved schedule and the edit dialog opens on exactly what was saved.

const WEEK = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

/** Press exactly the named days in a "Days of the week" group, un-pressing the rest. */
async function pickDays(group: Locator, days: string[]) {
  for (const day of WEEK) {
    const chip = group.getByRole("button", { name: day, exact: true });
    const want = days.includes(day) ? "true" : "false";
    if ((await chip.getAttribute("aria-pressed")) !== want) await chip.click();
    await expect(chip).toHaveAttribute("aria-pressed", want);
  }
}

test("a Monday-only, with-meals medication with reminders round-trips through the editor", async ({
  page,
  request,
}) => {
  const user = await registerFreshUser(request);
  await signIn(page, user);
  await page.goto("/medications");

  await page.getByRole("button", { name: "Add medication", exact: true }).click();
  const add = page.getByRole("dialog", { name: "Add medication" });
  await add.getByRole("tab", { name: "Custom" }).click();
  await add.getByLabel("Name", { exact: true }).fill("E2E Methotrexate");
  await add.getByRole("checkbox", { name: "Dose not known" }).check();

  const howOften = add.getByRole("group", { name: "How often" });
  await howOften.getByRole("button", { name: "Specific days" }).click();
  await pickDays(add.getByRole("group", { name: "Days of the week" }), ["Monday"]);
  const quickPicks = add.getByRole("group", { name: "Quick picks" });
  await quickPicks.getByRole("button", { name: "With meals" }).click();
  const remind = add.getByRole("switch", { name: "Remind me" });
  await remind.click();
  await expect(remind).toBeChecked();
  await add.getByRole("button", { name: "Add medication", exact: true }).click();
  await expect(add).toBeHidden();

  // The account is British (registerFreshUser), so the app shows a 24-hour clock.
  const summary =
    "Mon · 3 times a day · with breakfast (08:00), with lunch (12:30) and with dinner (18:30)";
  await expect(page.getByText(summary, { exact: true })).toBeVisible();

  // The card's menu is labelled "Supplement actions" even on Medications today; accept a
  // kind-aware "Medication actions" too, so fixing that label doesn't break this journey.
  await page.getByRole("button", { name: /^(Supplement|Medication) actions$/ }).click();
  await page.getByRole("menuitem", { name: "Edit" }).click();
  const edit = page.getByRole("dialog", { name: "Edit medication" });
  const days = edit.getByRole("group", { name: "Days of the week" });
  await expect(days.getByRole("button", { name: "Monday", exact: true })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await expect(days.getByRole("button", { pressed: true })).toHaveCount(1);
  await expect(edit.getByLabel(/^Time \d+$/)).toHaveCount(3);
  await expect(edit.getByLabel("Time 1", { exact: true })).toHaveValue("08:00");
  await expect(edit.getByLabel("Time 2", { exact: true })).toHaveValue("12:30");
  await expect(edit.getByLabel("Time 3", { exact: true })).toHaveValue("18:30");
  await expect(edit.getByRole("switch", { name: "Remind me" })).toBeChecked();
});

// The calendar opens on the real current month (sign-in needs the real clock), so the dates come
// from it: the second Wednesday, with a week on either side inside the same month.
function secondWednesday(): (offsetDays: number, offsetMonths?: number) => string {
  const now = new Date();
  const first = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), 1));
  const day = 8 + ((3 - first.getUTCDay() + 7) % 7);
  return (offsetDays, offsetMonths = 0) =>
    new Date(Date.UTC(first.getUTCFullYear(), first.getUTCMonth() + offsetMonths, day + offsetDays))
      .toISOString().slice(0, 10);
}

for (const mode of ["contrast", "motion"] as const) {
  test(`calendar date keyboard and inspection ${mode}`, async ({page, request}) => {
    const user = await registerFreshUser(request);
    await signIn(page, user);
    await page.emulateMedia(mode === "contrast" ? {forcedColors: "active", contrast: "more"} : {reducedMotion: "reduce"});
    await page.goto(`/reminders?member=${user.selfMemberId}`);
    const calendarLink = page.getByRole("link", {name: "Go to calendar to add an event"});
    await expect(calendarLink).toHaveAttribute("href", `/calendar?member=${user.selfMemberId}`);
    await expect(page.getByRole("link", {name: "Go to medications to add an item"}))
      .toHaveAttribute("href", `/medications/${user.selfMemberId}?do=add-supplement`);
    const writes: string[] = [];
    page.on("request", r => { if (["POST", "PATCH", "DELETE"].includes(r.method()) && /\/events(?:\/|\?|$)/.test(r.url())) writes.push(r.method()); });
    await calendarLink.click();
    const grid = page.getByRole("grid");
    await expect(grid.getByRole("row")).toHaveCount(6);
    await expect(grid.getByRole("gridcell")).toHaveCount(42);
    await expect(grid.locator('button[tabindex="0"]')).toHaveCount(1);
    const iso = secondWednesday();
    const date = (offsetDays: number, offsetMonths = 0) => grid.locator(`[data-date="${iso(offsetDays, offsetMonths)}"]`);
    await date(0).focus();
    await page.keyboard.press("ArrowLeft"); await expect(date(-1)).toBeFocused();
    expect(await date(-1).evaluate(el => getComputedStyle(el).outlineStyle)).not.toBe("none");
    await page.keyboard.press("ArrowRight"); await expect(date(0)).toBeFocused();
    await page.keyboard.press("ArrowUp"); await expect(date(-7)).toBeFocused();
    await page.keyboard.press("ArrowDown"); await expect(date(0)).toBeFocused();
    await page.keyboard.press("Home"); await expect(date(-2)).toBeFocused();
    await page.keyboard.press("End"); await expect(date(4)).toBeFocused();
    await page.keyboard.press("PageDown"); await expect(date(4, 1)).toBeFocused();
    await page.keyboard.press("PageUp"); await expect(date(4)).toBeFocused();
    const sheet = page.getByRole("dialog");
    await page.keyboard.press("Enter");
    await expect(sheet.getByText("0 events", {exact: true})).toBeVisible();
    if (mode === "motion") expect(await sheet.evaluate(el => getComputedStyle(el).animationName)).toBe("none");
    await page.keyboard.press("Escape"); await expect(date(4)).toBeFocused();
    await page.keyboard.press("Space");
    await sheet.getByRole("button", {name: "Go back"}).click();
    await expect(date(4)).toBeFocused();
    await page.keyboard.press("Tab");
    expect(await grid.evaluate(el => el.contains(document.activeElement))).toBe(false);
    await date(4).focus(); await page.keyboard.press("Shift+Tab");
    expect(await grid.evaluate(el => el.contains(document.activeElement))).toBe(false);
    expect(writes).toEqual([]);
    await page.screenshot({path: test.info().outputPath(`calendar-${mode}.png`), fullPage: true});
  });
}
