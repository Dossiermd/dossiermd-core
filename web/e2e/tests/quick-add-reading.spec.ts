import { expect, test } from "@playwright/test";
import { addPerson, asUser, quickAdd, registerFreshUser, signIn } from "./helpers";

// Sign-in checks the server's signed key epoch against this browser's clock (a skew of up to 15
// minutes is absorbed), so the browser clock is pinned to the real time, never a fixed date. The
// readings below are dated yesterday (UTC, the config's timezone): 08:00 on it is always past.
function yesterday() {
  const start = new Date(Date.now() - 86_400_000).toISOString().slice(0, 10);
  return { day: start, start: `${start}T00:00:00Z`, end: `${new Date().toISOString().slice(0, 10)}T00:00:00Z` };
}

// Issue 3: a quick-add reading always went on the caller's OWN chart while
// the page showed the header's person, so a custom "keytones" reading seemed to vanish. Quick
// add now logs for the header's active person, the toast says whose chart it went on, and
// "View" opens that chart on the new series.

test("a quick-add reading logs for the header's person and View opens its series", async ({
  page,
  request,
}) => {
  const user = await registerFreshUser(request);
  const second = "E2E Sam";
  const secondId = await addPerson(request, user, second);
  await signIn(page, user);

  await page.getByRole("button", { name: "Switch person and account menu" }).click();
  await page.getByRole("menuitem", { name: second }).click();
  await expect(page.getByRole("button", { name: "Switch person and account menu" })).toContainText(
    second,
  );

  await quickAdd(page, "Log a reading");
  const dialog = page.getByRole("dialog", { name: "Record a measurement" });
  const person = dialog.getByLabel("Person", { exact: true });
  await expect(person).toHaveValue(secondId);
  await expect(person.locator("option:checked")).toHaveText(second);

  await dialog.getByLabel("Measurement", { exact: true }).selectOption({ label: "Other" });
  await dialog.getByLabel("Measurement name", { exact: true }).fill("E2E ketones");
  await dialog.getByLabel("Value", { exact: true }).fill("1.2");
  await dialog.getByRole("button", { name: "Save", exact: true }).click();

  const toast = page.getByRole("listitem").filter({ hasText: `E2E ketones logged for ${second}` });
  await expect(toast).toBeVisible();
  await expect(page.getByRole("button", { name: "Quick add", exact: true })).toBeFocused();
  await toast.getByRole("button", { name: "View" }).click();

  await expect(page).toHaveURL((url) => url.pathname === `/measurements/${secondId}`);
  expect(new URL(page.url()).searchParams.get("metric")).toBe("other:E2E ketones");
  await expect(page.getByRole("tab", { name: "E2E ketones" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
});

for (const width of [390, 1280]) {
  test(`a committed reading survives response loss and launcher hide/reopen (${width}px)`, async ({ page, request }) => {
    const user = await registerFreshUser(request, "Fictional W2A");
    const memberId = await addPerson(request, user, "Fictional Sam");
    await page.setViewportSize({ width, height: 900 });
    const day = yesterday();
    await page.clock.setFixedTime(new Date());
    await signIn(page, user);
    const posted: { key: string; body: string }[] = [];
    let savedId = "";
    await page.route("**/families/*/measurements", async (route) => {
      const req = route.request();
      if (req.method() !== "POST") { await route.continue(); return; }
      posted.push({ key: req.headers()["idempotency-key"], body: req.postData()! });
      if (posted.length === 1) {
        const committed = await route.fetch();
        expect(committed.status()).toBe(201);
        savedId = (await committed.json()).id;
        await route.abort("failed");
      } else {
        await route.continue();
      }
    });
    await quickAdd(page, "Log a reading");
    const dialog = page.getByRole("dialog", { name: "Record a measurement" });
    await dialog.getByLabel("Person", { exact: true }).selectOption(memberId);
    await dialog.getByLabel("Measurement", { exact: true }).selectOption("weight");
    await dialog.getByLabel("Unit", { exact: true }).selectOption("kg");
    await dialog.getByLabel("Date", { exact: true }).fill(day.day);
    await dialog.getByLabel("Time", { exact: true }).fill("08:15");
    const marker = "Fictional W2A response-loss reading";
    await dialog.getByLabel("Notes", { exact: true }).fill(marker);
    await dialog.getByLabel("Value", { exact: true }).fill("83.2");
    await dialog.getByLabel("Value", { exact: true }).press("Enter");
    await page.keyboard.press("Enter");
    await expect(dialog.getByRole("alert")).toHaveText("We couldn't confirm whether this was saved. Your details are still here.");
    expect(posted).toHaveLength(1);
    await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
    const leave = page.getByRole("dialog", { name: "This save hasn't been confirmed. Leave this form?" });
    await leave.getByRole("button", { name: "Keep editing", exact: true }).click();
    await expect(dialog.getByRole("button", { name: "Cancel", exact: true })).toBeFocused();
    await expect(dialog.getByLabel("Notes", { exact: true })).toHaveValue(marker);
    expect(posted).toHaveLength(1);
    await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
    await leave.getByRole("button", { name: "Leave", exact: true }).click();
    await expect(dialog).toBeHidden();
    await expect(page.getByRole("button", { name: "Quick add", exact: true })).toBeFocused();
    expect(posted).toHaveLength(1);
    await quickAdd(page, "Log a reading");
    await expect(dialog.getByLabel("Notes", { exact: true })).toHaveValue(marker);
    await expect(dialog.getByLabel("Value", { exact: true })).toBeDisabled();
    const retry = dialog.getByRole("button", { name: "Retry", exact: true });
    await retry.scrollIntoViewIfNeeded();
    const rect = await retry.boundingBox();
    expect(rect).not.toBeNull();
    expect(rect!.width).toBeGreaterThanOrEqual(44);
    expect(rect!.height).toBeGreaterThanOrEqual(44);
    expect(rect!.x).toBeGreaterThanOrEqual(0);
    expect(rect!.x + rect!.width).toBeLessThanOrEqual(width);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    const retryReply = page.waitForResponse((r) => r.request().method() === "POST" && r.url().endsWith(`/families/${user.familyId}/measurements`));
    await retry.focus();
    await page.keyboard.press("Enter");
    const retryResponse = await retryReply;
    expect(posted).toHaveLength(2);
    expect(posted[1]).toEqual(posted[0]);
    expect(posted[0].key).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(retryResponse.status()).toBe(201);
    expect(await retryResponse.json()).toEqual({ id: savedId, idempotent_replay: true });
    const history = await asUser(request, user).get(`/families/${user.familyId}/measurements`, {
      // This endpoint takes instants: equal date-only bounds would select midnight alone.
      params: { member_id: memberId, start: day.start, end: day.end },
    });
    expect(history.status()).toBe(200);
    const rows: { id: string; notes: string | null }[] = await history.json();
    expect(rows.filter((r) => r.id === savedId)).toHaveLength(1);
    expect(rows.filter((r) => r.notes === marker)).toHaveLength(1);
    await expect(dialog).toBeHidden();
    await expect(page.getByRole("button", { name: "Quick add", exact: true })).toBeFocused();
  });
}


for (const closeWith of ["Escape", "Close", "Cancel"] as const) {
  test(`quick-add ${closeWith} returns to the persistent button without a write`, async ({ page, request }) => {
    const user = await registerFreshUser(request);
    await page.clock.setFixedTime(new Date());
    await signIn(page, user);
    const writes: string[] = [];
    page.on("request", req => { if (req.method() === "POST" && req.url().endsWith("/measurements")) writes.push(req.url()); });
    await quickAdd(page, "Log a reading");
    const dialog = page.getByRole("dialog", { name: "Record a measurement" });
    if (closeWith === "Escape") await page.keyboard.press("Escape");
    else await dialog.getByRole("button", { name: closeWith, exact: true }).click();
    await expect(dialog).toBeHidden();
    await expect(page.getByRole("button", { name: "Quick add", exact: true })).toBeFocused();
    expect(await page.evaluate(() => document.activeElement?.tagName)).not.toBe("BODY");
    expect(writes).toEqual([]);
  });
}

for (const source of ["click", "Control+k"] as const) {
  for (const closeWith of ["Escape", "Cancel", "Save"] as const) {
    test(`compact palette ${source} reading ${closeWith} returns to Search`, async ({ page, request }) => {
      const user = await registerFreshUser(request);
      await page.setViewportSize({ width: 390, height: 900 });
      await page.clock.setFixedTime(new Date());
      await signIn(page, user);
      const launcher = page.getByRole("button", { name: "Search or jump to", exact: true });
      await expect(launcher).toBeVisible();
      if (source === "click") await launcher.click(); else await page.keyboard.press(source);
      await page.getByRole("dialog", { name: "Search or jump to" }).getByRole("button", { name: "Log a reading", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Record a measurement" });
      if (closeWith === "Save") await dialog.getByLabel("Value", { exact: true }).fill("83.2");
      if (closeWith === "Escape") await page.keyboard.press("Escape");
      else await dialog.getByRole("button", { name: closeWith, exact: true }).click();
      await expect(dialog).toBeHidden(); await expect(launcher).toBeFocused();
    });
  }
}

// Ten readings in a row without re-choosing person, series or unit.
test("ten kept-open quick-add readings keep person, series and unit, each under its own key", async ({ page, request }) => {
  const user = await registerFreshUser(request, "Fictional W3D ten");
  const memberId = await addPerson(request, user, "Fictional Sam");
  const day = yesterday();
  await page.clock.setFixedTime(new Date());
  await signIn(page, user);
  const keys: string[] = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && new URL(r.url()).pathname === `/families/${user.familyId}/measurements`) keys.push(r.headers()["idempotency-key"]);
  });
  await quickAdd(page, "Log a reading");
  const dialog = page.getByRole("dialog", { name: "Record a measurement" });
  await dialog.getByLabel("Person", { exact: true }).selectOption(memberId);
  await dialog.getByLabel("Measurement", { exact: true }).selectOption({ label: "Other" });
  await dialog.getByLabel("Measurement name", { exact: true }).fill("E2E ketones");
  await dialog.getByLabel("Unit", { exact: true }).fill("mmol/L");
  await dialog.getByLabel("Date", { exact: true }).fill(day.day);
  await dialog.getByLabel("Time", { exact: true }).fill("08:00");
  for (let i = 0; i < 10; i++) {
    await dialog.getByLabel("Value", { exact: true }).fill(`1.${i}`);
    await dialog.getByRole("button", { name: "Save & add another", exact: true }).click();
    await expect(dialog.getByLabel("Time", { exact: true })).toHaveValue(`08:${String(i + 1).padStart(2, "0")}`);
    await expect(dialog.getByLabel("Value", { exact: true })).toBeFocused();
  }
  await expect(dialog.getByLabel("Person", { exact: true })).toHaveValue(memberId);
  await expect(dialog.getByLabel("Measurement name", { exact: true })).toHaveValue("E2E ketones");
  await expect(dialog.getByLabel("Unit", { exact: true })).toHaveValue("mmol/L");
  await dialog.getByLabel("Value", { exact: true }).fill("2.0");
  await dialog.getByRole("button", { name: "Save", exact: true }).click();
  await expect(dialog).toBeHidden();
  expect(keys).toHaveLength(11);
  expect(new Set(keys).size).toBe(11);
  const res = await asUser(page.request, user).get(`/families/${user.familyId}/measurements`, {
    params: { member_id: memberId, metric_type: "other", start: day.start, end: day.end, limit: "50" },
  });
  expect((await res.json()).length).toBe(11);
});
