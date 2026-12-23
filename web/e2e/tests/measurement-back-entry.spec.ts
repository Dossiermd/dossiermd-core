import { expect, test, type APIRequestContext, type Page, type Request, type Route } from "@playwright/test";
import { addPerson, asUser, registerFreshUser, signIn, type FreshUser } from "./helpers";

// Measurement back-entry against the BUILT SPA and a real API — keep-open
// saves on a reminder route, the bounded day sheet with partial response loss, chart-unit
// precedence over a remembered unit, and phone-width geometry. Fictional data only.

// Sign-in checks the server's signed key epoch against this browser's clock (a skew of up to 15
// minutes is absorbed), so the browser clock is the real time and the days are relative to it
// (UTC, the config's timezone): TODAY is the reminder's day, YESTERDAY the back-entry day.
const isoDay = (offsetDays: number) => new Date(Date.now() + offsetDays * 86_400_000).toISOString().slice(0, 10);
const TODAY = isoDay(0);
const YESTERDAY = isoDay(-1);

const isCreate = (r: Request, u: FreshUser) =>
  r.method() === "POST" && new URL(r.url()).pathname === `/families/${u.familyId}/measurements`;

/** Sends a create to the server and gives its answer. A 428 only asks this device for its family
 *  keys: the page seals them and sends the same request again, so that answer goes straight back and
 *  is null here. Which request is asked first depends on what the page has read, so no test counts it. */
async function answeredCreate(route: Route) {
  const res = await route.fetch();
  if (res.status() !== 428) return res;
  await route.fulfill({ response: res });
  return null;
}

/** "Skip for now" on the Measurements first-run card, as the app saves it: until then a person with
 *  no readings gets that card in place of the chart and its "Enter several readings" button. */
async function skipFirstRunCard(request: APIRequestContext, u: FreshUser) {
  const res = await asUser(request, u).patch("/me", { data: { onboarding: { measurements: "skipped" } } });
  expect(res.status(), await res.text()).toBe(200);
}

async function readingsOf(page: Page, u: FreshUser, memberId: string, metric: string) {
  const res = await asUser(page.request, u).get(`/families/${u.familyId}/measurements`, {
    params: { member_id: memberId, metric_type: metric, start: `${isoDay(-2)}T00:00:00Z`, end: `${isoDay(1)}T00:00:00Z`, limit: "200" },
  });
  expect(res.status()).toBe(200);
  return (await res.json()) as { id: string; value: number; unit: string | null; measured_at: string }[];
}

test("a reminder's keep-open save stays on the route; ordinary Save returns to the person's reminders", async ({ page, request }) => {
  const user = await registerFreshUser(request, "Fictional W3D");
  const secondId = await addPerson(request, user, "Fictional Sam");
  const event = await asUser(request, user).post(`/families/${user.familyId}/events`, {
    data: { member_id: secondId, title: "Weigh in", event_type: "measurement", metric_type: "weight", scheduled_for: TODAY },
  });
  expect(event.status(), await event.text()).toBe(201);
  const eventId = (await event.json()).id;
  await page.clock.setFixedTime(new Date());
  await signIn(page, user);
  const posts: { key: string; body: string }[] = [];
  let lost = false;
  await page.route("**/families/*/measurements", async (route) => {
    const req = route.request();
    if (!isCreate(req, user)) { await route.continue(); return; }
    const res = await answeredCreate(route);
    if (!res) return;
    posts.push({ key: req.headers()["idempotency-key"], body: req.postData()! });
    if (!lost) { // the first keep-open save commits, but its reply never arrives
      lost = true;
      expect(res.status()).toBe(201);
      await route.abort("failed");
      return;
    }
    await route.fulfill({ response: res });
  });
  await page.goto(`/log/${eventId}`);
  const dialog = page.getByRole("dialog", { name: "Record a measurement" });
  await dialog.getByLabel("Value", { exact: true }).fill("72.5");
  expect(posts).toHaveLength(0); // opening sends nothing
  await dialog.getByRole("button", { name: "Save & add another", exact: true }).click();
  await dialog.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(dialog.getByText("Reading saved. Add the next reading.")).toBeVisible();
  expect(posts[1]).toEqual(posts[0]);
  expect(new URL(page.url()).pathname).toBe(`/log/${eventId}`);
  await expect(dialog.getByLabel("Value", { exact: true })).toBeFocused();
  await expect(dialog.getByLabel("Value", { exact: true })).toHaveValue("");
  await dialog.getByLabel("Value", { exact: true }).fill("72.6");
  await dialog.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page).toHaveURL((url) => url.pathname === "/reminders" && url.searchParams.get("member") === secondId);
  expect(new Set(posts.map((p) => p.key)).size).toBe(2);
  const saved = await readingsOf(page, user, secondId, "weight");
  expect(saved.map((r) => r.value).sort()).toEqual([72.5, 72.6]);
  expect(new Set(saved.map((r) => r.id)).size).toBe(2);
});

test("the day sheet recovers a lost fourth reply without resending the first three", async ({ page, request }) => {
  const user = await registerFreshUser(request, "Fictional W3D day");
  await skipFirstRunCard(request, user);
  await page.clock.setFixedTime(new Date());
  await signIn(page, user);
  const posts: { key: string; body: string }[] = [];
  let batch = 0;
  await page.route("**/measurements/batch", async (route) => { batch++; await route.continue(); });
  await page.route("**/families/*/measurements", async (route) => {
    const req = route.request();
    if (!isCreate(req, user)) { await route.continue(); return; }
    const res = await answeredCreate(route);
    if (!res) return;
    posts.push({ key: req.headers()["idempotency-key"], body: req.postData()! });
    if (posts.length === 4) {
      expect(res.status()).toBe(201); // committed…
      await route.abort("failed"); // …and the reply is lost
      return;
    }
    await route.fulfill({ response: res });
  });
  await page.goto(`/measurements/${user.selfMemberId}?metric=heart_rate`);
  await page.getByRole("button", { name: "Enter several readings", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Enter several readings" });
  await dialog.getByLabel("Date", { exact: true }).fill(YESTERDAY);
  for (let i = 2; i <= 5; i++) await dialog.getByRole("button", { name: "Add row", exact: true }).click();
  for (let i = 1; i <= 5; i++) {
    const row = dialog.getByRole("group", { name: `Reading ${i}` });
    await row.getByLabel("Time", { exact: true }).fill(`08:0${i}`);
    await row.getByLabel("Value", { exact: true }).fill(String(70 + i));
  }
  await dialog.getByRole("button", { name: "Save readings", exact: true }).click();
  await expect(dialog.getByText("3 of 5 readings saved. Retry the remaining 2.")).toBeVisible();
  expect(posts).toHaveLength(4);
  await dialog.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(dialog.getByText("5 of 5 readings saved.")).toBeVisible();
  expect(posts).toHaveLength(6);
  expect(posts[4]).toEqual(posts[3]);
  expect(new Set(posts.map((p) => p.key)).size).toBe(5);
  expect(batch).toBe(0);
  const saved = await readingsOf(page, user, user.selfMemberId, "heart_rate");
  expect(new Set(saved.map((r) => r.id)).size).toBe(5);
  await dialog.getByRole("button", { name: "Done", exact: true }).click();
  await expect(dialog).toBeHidden();
});

test("a chart in lb opens both editors on lb even when this device remembers kg", async ({ page, request }) => {
  const user = await registerFreshUser(request, "Fictional W3D unit");
  expect((await asUser(request, user).patch(`/me`, { data: { unit_system: "imperial" } })).status()).toBe(200);
  const seeded = await asUser(request, user).post(`/families/${user.familyId}/measurements`, {
    headers: { "idempotency-key": `w3d-seed-${Date.now()}` },
    data: { member_id: user.selfMemberId, metric_type: "weight", value: 160, unit: "lb", measured_at: `${YESTERDAY}T08:00:00Z` },
  });
  expect(seeded.status(), await seeded.text()).toBe(201);
  await page.addInitScript(() => localStorage.setItem("mm.unit.weight", "kg"));
  await page.clock.setFixedTime(new Date());
  await signIn(page, user);
  const bodies: Record<string, unknown>[] = [];
  page.on("request", (r) => { if (isCreate(r, user)) bodies.push(r.postDataJSON()); });
  for (const launcher of ["Log measurement", "Enter several readings"]) {
    await page.goto(`/measurements/${user.selfMemberId}?metric=weight`);
    await page.getByRole("button", { name: launcher, exact: true }).first().click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByLabel("Unit", { exact: true })).toHaveValue("lb");
    const day = launcher === "Enter several readings";
    const fields = day ? dialog.getByRole("group", { name: "Reading 1" }) : dialog;
    if (day) {
      // Yesterday: 08:15 today is still in the future when this runs early in the day (UTC).
      await dialog.getByLabel("Date", { exact: true }).fill(YESTERDAY);
      await fields.getByLabel("Time", { exact: true }).fill("08:15");
    }
    await fields.getByLabel("Value", { exact: true }).fill("160");
    await dialog.getByRole("button", { name: day ? "Save readings" : "Save", exact: true }).click();
    await expect.poll(() => bodies.length).toBe(day ? 2 : 1);
    expect(bodies.at(-1)).toMatchObject({ metric_type: "weight", unit: "lb", value: 160 });
  }
});

for (const width of [320, 360, 390, 430]) {
  test(`the day sheet fits ${width}px with reachable 44px actions and sends nothing while empty`, async ({ page, request }) => {
    const user = await registerFreshUser(request, `Fictional W3D ${width}`);
    await skipFirstRunCard(request, user);
    await page.setViewportSize({ width, height: 800 });
    await signIn(page, user);
    await page.goto(`/measurements/${user.selfMemberId}?metric=blood_pressure`);
    await page.getByRole("button", { name: "Enter several readings", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Enter several readings" });
    for (const name of ["Add row", "Save readings", "Cancel", "Import readings from a file"]) {
      const button = dialog.getByRole("button", { name, exact: true });
      await button.scrollIntoViewIfNeeded();
      const box = (await button.boundingBox())!;
      expect(box.width).toBeGreaterThanOrEqual(44);
      expect(box.height).toBeGreaterThanOrEqual(44);
      expect(box.x + box.width).toBeLessThanOrEqual(width);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    // Everything validates before anything is sent: an empty sheet sends nothing.
    let sent = 0;
    page.on("request", (r) => { if (isCreate(r, user)) sent++; });
    await dialog.getByRole("button", { name: "Save readings", exact: true }).click();
    await expect(dialog.getByText("Enter a time for this reading.")).toBeVisible();
    expect(sent).toBe(0);
  });
}
