import { expect, test } from "@playwright/test";
import { API_URL, addPerson, asUser, registerFreshUser, signIn } from "./helpers";

// Actual palette -> person/item route -> canonical read-only history selection.
test("search opens the exact private stopped medication from another person's page", async ({page, request}) => {
  await page.clock.setFixedTime(new Date("2026-09-07T12:00:00Z"));
  const user = await registerFreshUser(request, "Zinnia Sam Rivera");
  const other = await addPerson(request, user, "Zinnia Pat Rivera");
  const api = asUser(request, user);
  const base = `${API_URL}/families/${user.familyId}`;
  async function create(name: string) {
    const response = await api.post(`${base}/supplements`, { data: {
      member_id: user.selfMemberId, kind: "medication", name,
      exclude_from_processing: true, frequency: "daily", started_on: "2026-09-01",
    }});
    expect(response.status(), await response.text()).toBe(201);
    expect((await response.json()).active).toBe(true);
    return (await response.json()).id as string;
  }
  // Twin: tests/test_search.py browser fixture. Create is active-only; stop the first item
  // before creating its namesake so the real duplicate-review guard stays in force.
  const target = await create("Zinnia fixture medicine");
  const stopped = await api.patch(`${base}/supplements/${target}`, { data: {
    active: false, ended_on: "2026-09-06",
  }});
  expect(stopped.status(), await stopped.text()).toBe(200);
  expect(await stopped.json()).toMatchObject({id: target, active: false, ended_on: "2026-09-06"});
  const active = await create("Zinnia fixture medicine");
  expect(active).not.toBe(target);
  await signIn(page, user);
  await page.goto(`/medications/${other}`);
  const writes: string[] = [];
  page.on("request", req => {
    if (["POST", "PATCH", "DELETE"].includes(req.method()) && /supplements|supplement-intakes/.test(req.url())) writes.push(req.method());
  });
  await page.getByRole("button", {name: "Search or jump to", exact: true}).click();
  const searchResponse = page.waitForResponse(response => response.url().includes("/search?") && new URL(response.url()).searchParams.get("q") === "Zinnia fixture medicine");
  await page.getByRole("textbox", {name: "Search or jump to", exact: true}).fill("Zinnia fixture medicine");
  const palette = page.getByRole("dialog", {name: "Search or jump to", exact: true});
  // Select by the actual hit's opaque id through the response order, never by equal display names.
  const response = await searchResponse;
  expect(new URL(response.url()).searchParams.get("include_own_private_regimen")).toBe("true");
  expect(response.status()).toBe(200);
  const hits = (await response.json()).hits.filter((hit: {kind: string}) => hit.kind === "supplement");
  expect(hits.map((hit: {id: string}) => hit.id).sort()).toEqual([target, active].sort());
  const index = hits.findIndex((hit: {id: string}) => hit.id === target);
  expect(index).toBeGreaterThanOrEqual(0);
  await palette.getByRole("button", {name: /Zinnia fixture medicine/}).nth(index).click();
  await expect(page).toHaveURL(url => url.pathname === `/medications/${user.selfMemberId}` && url.searchParams.get("item") === target);
  await expect(page.locator(`[id="linked-${target}"]`)).toHaveAttribute("aria-current", "true");
  await expect(page.getByText("Zinnia fixture medicine · Intake", {exact: true})).toBeVisible();
  await page.getByLabel("Choose date", {exact: true}).fill("2026-09-06");
  const history = page.getByRole("dialog");
  await expect(history).toContainText(user.displayName);
  await page.keyboard.press("Escape");
  await expect(history).toBeHidden();
  expect(writes).toEqual([]);
});

for (const width of [390, 1440]) {
  test(`private self reminders stay local to the authorized display at ${width}px`, async ({ page, request }) => {
    await page.setViewportSize({ width, height: 1000 });
    await page.clock.setFixedTime(new Date("2026-09-07T07:00:00Z"));
    const user = await registerFreshUser(request, "Zinnia Display Self");
    const other = await addPerson(request, user, "Zinnia Display Other");
    const api = asUser(request, user);
    const base = `${API_URL}/families/${user.familyId}`;
    for (const [member, name] of [[user.selfMemberId, "Zinnia self private"], [other, "Zinnia other private"]]) {
      const response = await api.post(`${base}/supplements`, { data: {
        member_id: member, kind: "medication", name, dose: 7.5, dose_unit: "mg",
        frequency: "daily", exclude_from_processing: true, started_on: "2026-09-01",
        reminder_times: ["08:00"],
      } });
      expect(response.status(), await response.text()).toBe(201);
    }
    await signIn(page, user);
    const writes: string[] = [];
    page.on("request", req => {
      if (["POST", "PATCH", "DELETE"].includes(req.method()) && /supplements|supplement-intakes/.test(req.url())) writes.push(req.method());
    });
    await page.goto("/reminders");
    const selfRow = page.getByRole("button", { name: /Take Zinnia self private/ }).first();
    await expect(selfRow).toBeVisible();
    await expect(page.getByText("Kept private").first()).toBeVisible();
    await expect(page.locator("body")).not.toContainText("Zinnia other private");
    await selfRow.focus(); await page.keyboard.press("Enter");
    await expect(page.getByRole("dialog")).toContainText("Take Zinnia self private");
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toBeHidden();
    expect(writes).toEqual([]);
  });
}
