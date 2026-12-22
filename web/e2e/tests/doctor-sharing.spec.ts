import { expect, test, type Locator, type Page, type Request, type TestInfo } from "@playwright/test";
import { writeFileSync } from "node:fs";
import { addPerson, asUser, registerFreshUser, trustServerKeys, type FreshUser } from "./helpers";

/**
 * The ONE "Share with a doctor" flow, end to end in a real browser against a
 * RUNNING stack (no route mocks except the one controlled response named below):
 *
 *  - Reports, Sharing and the person page all reach the same review before any final action; no
 *    capability/template/schedule write and no print happens until the deliberate final click.
 *  - Every account here is device-custody (keys held on devices), so a link is SEALED on this
 *    device (ADR-0061): prepare → one sealed upload → activate, the key only in the URL's
 *    `&k=` fragment. Such a link is never emailed: with a care-team contact on file the delivery
 *    step still offers no email option. (The emailed flow of a server-custody family is covered
 *    by web/src/components/DoctorSharingEntries.test.tsx.)
 *  - A real, unmodified sealed link opens through the public read with its separately supplied
 *    password; the authorized list shows it and Revoke withdraws it.
 *  - Print / PDF preserves condition and hub-only scope through `/reports/print` (scoped POST,
 *    zero broader GETs) and prints only on its own deliberate click.
 *  - The created-link panel never overflows at 320/390/670/768 px, at 200% text,
 *    or in an explicit 670 px dialog box; the copied value is the FULL URL (the one controlled
 *    response replaces only the activated link's token with a long synthetic one), and a refused
 *    clipboard leaves manual copy reachable.
 *
 * Fictional data only. Serial (one worker), like every running-stack journey. The named project
 * disables traces/screenshots-on-failure (the recent-auth prompt types a password); the fictional
 * screenshots and ancestor measurements below go to testInfo.outputPath.
 *
 * Needs: the `reports` and `condition_hubs` flags (default on) and `hub_builder` (seeded OFF by
 * the baseline migration — the stack must enable it; see web/e2e/README.md). A missing flag FAILS setup.
 */

// One worker (the config), but NOT serial mode: a failed journey must not skip the others. The
// longer timeout covers one browser-admission wait in signIn.
test.describe.configure({ timeout: 180_000 });
test.use({ permissions: ["clipboard-read", "clipboard-write"] });

// Sign-in checks the server's signed key epoch against this browser's clock (a skew of up to 15
// minutes is absorbed), so the frozen clock starts at the real time, never a fixed date.
const fixedNow = () => new Date();
const CREATE_LINK = "Create protected link";
const REVIEW_ACTION = "Review what your doctor will see";
const CONTINUE_TO_DELIVERY = "Continue to delivery";
const PRINT_ACTION = "Print / Save PDF";


/** Sign in through the real login page; the server-side disclaimer appears only the first time.
 *  The patient browser admission allows 60 `/auth/browser-context` reads per network per minute
 *  (helpers.ts ADMISSION_RESET; CI clears it before each new account) and this one-worker file
 *  can still pass it within one journey; the page then renders no form or no app. Wait the bucket
 *  out ONCE and retry — never a limit change. */
async function signIn(page: Page, user: FreshUser): Promise<void> {
  const email = page.getByLabel("Email", { exact: true });
  const disclaimer = page.getByRole("dialog", { name: "Before you start" });
  const chrome = page.getByRole("button", { name: "Quick add" });
  const limited: string[] = [];
  const onResponse = (res: import("@playwright/test").Response) => {
    if (res.status() === 429) limited.push(new URL(res.url()).pathname);
  };
  page.on("response", onResponse);
  try {
    for (let attempt = 0; attempt < 2; attempt += 1) {
      if (attempt > 0) {
        console.log(`signIn: waiting out the browser admission (429s: ${[...new Set(limited)].join(", ") || "none seen"})`);
        // Leave the app while waiting: a mounted SPA keeps asking for its browser context and
        // would spend the next window before the retry.
        await page.goto("about:blank");
        await page.waitForTimeout(61_000);
      }
      await page.goto("/login");
      const landedFirst = await email.or(chrome).first().waitFor({ timeout: 15_000 }).then(() => true, () => false);
      if (!landedFirst) continue;
      if (await email.isVisible()) {
        await email.fill(user.email);
        await page.getByLabel("Password", { exact: true }).fill(user.password);
        await page.getByRole("button", { name: "Sign in", exact: true }).click();
        await trustServerKeys(page, disclaimer.or(chrome).first());
      }
      // Both render with the signed-in user; the gate shows only until it was accepted once.
      // The app chrome can render a moment before the gate, so ask the server whether the
      // gate is still owed instead of trusting whichever of the two painted first.
      const me = await asUser(page.request, user).get("/me");
      const owed = me.ok() && !(await me.json()).disclaimer_acknowledged_at;
      const landed = owed ? disclaimer : disclaimer.or(chrome).first();
      if (!(await landed.waitFor({ timeout: 15_000 }).then(() => true, () => false))) continue;
      if (owed || (await disclaimer.isVisible())) {
        await disclaimer.getByRole("checkbox", { name: /does not provide medical advice/ }).check();
        await disclaimer.getByRole("button", { name: "I understand — continue" }).click();
        await expect(disclaimer).toBeHidden();
      }
      await expect(chrome).toBeVisible();
      return;
    }
    throw new Error(`sign-in did not land at ${page.url()} (429s: ${[...new Set(limited)].join(", ") || "none"})`);
  } finally {
    page.off("response", onResponse);
  }
}

// The three steps of a sealed link (web/src/lib/outwardFlows.ts `sealReportLink`).
const SEALED_PREPARE = /\/members\/[^/]+\/report-links\/prepare$/;
const SEALED_UPLOAD = /\/outward-blobs\/[^/]+$/;
const SEALED_ACTIVATE = /\/report-links\/[^/]+\/activate$/;

/** The writes of exactly one sealed link: one or two prepares (the second is the step-up
 *  retry), one sealed upload, one activate, and nothing else. */
function expectOneSealedLink(writes: string[]): void {
  const count = (method: string, path: RegExp) =>
    writes.filter((w) => w.startsWith(`${method} `) && path.test(w.slice(method.length + 1))).length;
  const prepares = count("POST", SEALED_PREPARE);
  expect(prepares).toBeGreaterThanOrEqual(1);
  expect(prepares).toBeLessThanOrEqual(2);
  expect(count("PUT", SEALED_UPLOAD)).toBe(1);
  expect(count("POST", SEALED_ACTIVATE)).toBe(1);
  expect(writes).toHaveLength(prepares + 2);
}

/** Every capability/template/schedule/sealed-copy write, and every request to the broader report GET. */
function watch(page: Page) {
  const writes: string[] = [];
  const reportGets: string[] = [];
  const previews: Record<string, unknown>[] = [];
  // Links actually created: an activated sealed link. A 428 asking for the sharing step-up is
  // answered by ONE captured-action retry of the prepare (recentAuth twin), so prepares can be two.
  const mints: string[] = [];
  page.on("response", (res) => {
    const path = new URL(res.url()).pathname;
    if (res.request().method() === "POST" && SEALED_ACTIVATE.test(path) && res.ok()) mints.push(path);
  });
  page.on("request", (req: Request) => {
    const path = new URL(req.url()).pathname;
    if (["POST", "PATCH", "PUT", "DELETE"].includes(req.method()) &&
        /\/(report-links|report-templates|report-schedules|outward-blobs)(\/|$)/.test(path)) {
      writes.push(`${req.method()} ${path}`);
    }
    if (req.method() === "GET" && /\/members\/[^/]+\/report$/.test(path)) reportGets.push(path);
    if (req.method() === "POST" && path.endsWith("/report-preview")) previews.push(req.postDataJSON());
  });
  return { writes, reportGets, previews, mints };
}

/** Count `window.print()` calls instead of opening the print dialog. */
async function countPrints(page: Page): Promise<void> {
  await page.addInitScript(() => {
    (window as Window & { doctorPrints?: number }).doctorPrints = 0;
    window.print = () => { (window as Window & { doctorPrints: number }).doctorPrints += 1; };
  });
}
const prints = (page: Page) => page.evaluate(() => (window as Window & { doctorPrints?: number }).doctorPrints ?? 0);

/** The sharing step-up: a live `sharing` receipt is asked for once per TTL. */
async function confirmIfAsked(page: Page, user: FreshUser, settled: Locator): Promise<void> {
  const prompt = page.getByRole("dialog", { name: "Confirm it's you" });
  await expect(prompt.or(settled)).toBeVisible();
  if (await prompt.isVisible()) {
    await prompt.getByLabel("Current password", { exact: true }).fill(user.password);
    await prompt.getByRole("button", { name: "Confirm", exact: true }).click();
    await expect(prompt).toBeHidden();
  }
  await expect(settled).toBeVisible();
}

const flow = (page: Page) => page.getByTestId("doctor.flow");

/** Person (already chosen) → Sections → Review → delivery, asserting nothing was written. */
async function reviewToDelivery(page: Page, writes: string[]): Promise<void> {
  const dialog = flow(page);
  await dialog.getByRole("button", { name: "Continue", exact: true }).click();
  const review = dialog.getByRole("button", { name: REVIEW_ACTION, exact: true });
  await expect(review).toBeEnabled();
  await review.click();
  await expect(dialog.getByRole("heading", { name: REVIEW_ACTION })).toBeVisible();
  expect(writes).toEqual([]);
  const proceed = dialog.getByRole("button", { name: CONTINUE_TO_DELIVERY, exact: true });
  await expect(proceed).toBeEnabled();
  await proceed.click();
  expect(writes).toEqual([]);
}

async function createRecord(user: FreshUser, request: import("@playwright/test").APIRequestContext, title: string): Promise<string> {
  const res = await asUser(request, user).post(`/families/${user.familyId}/records`, {
    data: { member_id: user.selfMemberId, record_type: "condition", title, occurred_on: "2024-01-01" },
  });
  // A test run alone or after another seeds the same fictional condition once (409 condition_exists).
  if (res.status() === 409) return (await res.json()).detail.record_id;
  expect(res.status(), await res.text()).toBe(201);
  return (await res.json()).id;
}

async function measure(panel: Locator, testInfo: TestInfo, name: string) {
  const widths = await panel.evaluate((element) => {
    const result: { tag: string; classes: string; scroll: number; client: number }[] = [];
    let node: HTMLElement | null = element as HTMLElement;
    while (node) {
      result.push({ tag: node.tagName, classes: String(node.className), scroll: node.scrollWidth, client: node.clientWidth });
      if (node.getAttribute("role") === "dialog") break;
      node = node.parentElement;
    }
    return result;
  });
  // Which descendants stick out past the panel's own right edge (names the cause, not just the box).
  // Every descendant whose own content overflows it (ignoring deliberate truncation), with its
  // children's widths, so a failure names the cause rather than only the box.
  const sticking = await panel.evaluate((element) => {
    // Scan from the first overflowing box in the chain up to the dialog (it may be an ancestor).
    let root: HTMLElement = element as HTMLElement;
    for (let node: HTMLElement | null = root; node; node = node.parentElement) {
      if (node.scrollWidth > node.clientWidth + 1) { root = node; break; }
      if (node.getAttribute("role") === "dialog") break;
    }
    return [root, ...root.querySelectorAll<HTMLElement>("*")]
      .filter((node) => node.scrollWidth > node.clientWidth + 1 && getComputedStyle(node).overflowX !== "hidden")
      .slice(0, 8)
      .map((node) => ({
        tag: node.tagName,
        classes: String(node.className).slice(0, 140),
        scroll: node.scrollWidth,
        client: node.clientWidth,
        children: [...node.children].map((child) =>
          `${child.tagName}.${String(child.className).split(" ").slice(0, 3).join(".")}=${(child as HTMLElement).offsetWidth}/${child.scrollWidth}`),
      }));
  });
  const page = panel.page();
  const doc = await page.evaluate(() => ({
    scroll: document.documentElement.scrollWidth,
    viewport: window.innerWidth,
    // The widest boxes past the viewport edge, outside any dialog (the page behind the modal).
    wide: [...document.querySelectorAll<HTMLElement>("body *")]
      .filter((node) => !node.closest("[role=dialog]") && node.getBoundingClientRect().right > window.innerWidth + 1)
      .slice(0, 5)
      .map((node) => `${node.tagName}.${String(node.className).split(" ").slice(0, 4).join(".")}@${Math.round(node.getBoundingClientRect().right)}`),
  }));
  const body = JSON.stringify({ widths, sticking, documentElement: doc }, null, 2);
  await testInfo.attach(`created-panel-widths-${name}`, { body, contentType: "application/json" });
  writeFileSync(testInfo.outputPath(`created-panel-widths-${name}.json`), body);
  return { widths, doc, sticking };
}

// --- 1. three entries reach review before any final action ----------------------------------

let entryUser: FreshUser | undefined;

for (const entry of ["reports", "sharing", "person"] as const) {
  test(`${entry} reaches review before any final action`, async ({ page, request }) => {
    entryUser ??= await registerFreshUser(request, "Dr Amina 長谷川");
    const account = entryUser;
    await page.clock.setFixedTime(fixedNow());
    await countPrints(page);
    await signIn(page, account);
    const { writes, mints } = watch(page);
    await page.goto(entry === "person" ? `/people/${account.selfMemberId}` : `/${entry}`);
    const trigger = page.getByTestId("doctor.entry");
    await expect(trigger).toHaveAccessibleName(/Share.*with a doctor|Share with a doctor/);
    await trigger.click();
    const dialog = flow(page);
    await expect(dialog).toBeVisible();
    if (entry === "sharing") {
      // Sharing starts with an explicit, empty person choice.
      const person = dialog.getByRole("combobox", { name: "Person", exact: true });
      await expect(person).toHaveValue("");
      await person.fill(account.displayName);
      await dialog.getByRole("option", { name: account.displayName, exact: true }).click();
    }
    await reviewToDelivery(page, writes);
    expect(await prints(page)).toBe(0);
    await dialog.getByRole("button", { name: CREATE_LINK, exact: true }).click();
    await confirmIfAsked(page, account, dialog.getByRole("button", { name: "Copy Link", exact: true }));
    expect(mints).toHaveLength(1);
    // Only the one sealed link (and at most its one step-up retry) was sent; nothing else was written.
    expectOneSealedLink(writes);
    expect(await prints(page)).toBe(0);
  });
}

// --- 2. a device-custody family's link is never emailed, even with a contact on file ---------

test("a device-custody family is offered no emailed link, even with a care-team contact, and mints once", async ({ page, request }) => {
  entryUser ??= await registerFreshUser(request, "Dr Amina 長谷川");
  const account = entryUser;
  const contact = await asUser(request, account).post(`/families/${account.familyId}/care-providers`, {
    data: { name: "Dr Ifeoma Adeyemi-Thornton", specialty: "General practice", email: "gp.adeyemi@example.com" },
  });
  expect(contact.status(), await contact.text()).toBe(201);
  await signIn(page, account);
  const { writes, mints } = watch(page);
  await page.goto("/reports");
  await page.getByTestId("doctor.entry").click();
  await reviewToDelivery(page, writes);
  const dialog = flow(page);
  // The link's key rides only in the URL the person copies, so no delivery sends it by email.
  await expect(dialog.getByRole("radio").first()).toBeVisible();
  await expect(dialog.getByRole("radio", { name: /email/i })).toHaveCount(0);
  await expect(dialog.getByRole("combobox", { name: "Email to recipient" })).toHaveCount(0);
  await dialog.getByRole("button", { name: CREATE_LINK, exact: true }).click();
  const panel = dialog.getByTestId("doctor-created");
  await confirmIfAsked(page, account, panel);
  expect(mints).toHaveLength(1);
  expectOneSealedLink(writes);
  // The created link carries its key in the fragment and was not emailed.
  await expect(panel.locator("code").first()).toHaveText(/\/report#token=[^&]+&k=[A-Za-z0-9_-]{43}$/);
  await expect(panel.getByText(/emailed|email delivery/i)).toHaveCount(0);
});

// --- 3. a real sealed link → protected public read; authorized list and revoke --------------

test("a real protected link opens publicly with its separate password and revokes from the list", async ({ page, browser, request }) => {
  entryUser ??= await registerFreshUser(request, "Dr Amina 長谷川");
  const account = entryUser;
  await signIn(page, account);
  const { writes } = watch(page);
  await page.goto("/reports");
  await page.getByTestId("doctor.entry").click();
  await reviewToDelivery(page, writes);
  const dialog = flow(page);
  await dialog.getByLabel("Label (optional)").fill("Fictional GP visit");
  await dialog.getByRole("button", { name: CREATE_LINK, exact: true }).click();
  const panel = dialog.getByTestId("doctor-created");
  await confirmIfAsked(page, account, panel);
  const codes = panel.locator("code");
  const url = (await codes.nth(0).innerText()).trim();
  const password = (await codes.nth(1).innerText()).trim();
  expect(url).toMatch(/\/report#token=[^&]+&k=[A-Za-z0-9_-]{43}$/);
  expect(password.length).toBeGreaterThan(5);

  // A stranger's browser: no session, password supplied separately.
  const stranger = await browser.newContext();
  const pub = await stranger.newPage();
  await pub.goto(url);
  await pub.getByLabel("Report password").fill(password);
  await pub.getByRole("button", { name: "View report", exact: true }).click();
  await expect(pub.getByText(account.displayName).first()).toBeVisible();

  // The authorized list shows it; Revoke withdraws it for the stranger too.
  await dialog.getByRole("button", { name: "Create another", exact: true }).click();
  await expect(dialog.getByText("Fictional GP visit", { exact: true })).toBeVisible();
  const before = writes.length;
  await dialog.locator("div.rounded-md.border", { hasText: "Fictional GP visit" }).last()
    .getByRole("button", { name: "Revoke link" }).click();
  await expect.poll(() => writes.slice(before).some((w) => w.startsWith("DELETE"))).toBe(true);
  await pub.reload();
  await expect(pub.getByLabel("Report password")).toHaveCount(0);
  await stranger.close();
});

// --- 4. print keeps condition and hub-only scope, prints only on a deliberate click ----------

let printUser: FreshUser | undefined;

test("Print / PDF keeps a condition scope through the print route and prints only on its own click", async ({ page, request }) => {
  printUser ??= await registerFreshUser(request, "Print Pat Ōkubo");
  const account = printUser;
  const included = await createRecord(account, request, "CONDITION_A_INCLUDED");
  await createRecord(account, request, "UNRELATED_CONDITION_SENTINEL");
  await page.clock.setFixedTime(fixedNow());
  await countPrints(page);
  await signIn(page, account);
  const { writes, reportGets, previews } = watch(page);
  let opened = 0;
  page.context().on("page", () => { opened += 1; });
  await page.goto("/reports");
  await page.getByTestId("doctor.entry").click();
  const dialog = flow(page);
  await dialog.getByRole("button", { name: "Continue", exact: true }).click();
  // Records-only scope (no documents renderer hold), one condition.
  for (const box of await dialog.getByRole("checkbox").all()) {
    const name = (await box.getAttribute("aria-label")) ?? (await box.evaluate((n) => n.closest("label")?.textContent ?? ""));
    if (name.includes("Conditions & records")) await box.check();
    else if (await box.isChecked()) await box.uncheck();
  }
  await dialog.getByRole("button", { name: "CONDITION_A_INCLUDED" }).click();
  await dialog.getByRole("button", { name: REVIEW_ACTION, exact: true }).click();
  await dialog.getByRole("button", { name: CONTINUE_TO_DELIVERY, exact: true }).click();
  await dialog.getByRole("radio", { name: "Print / PDF" }).check();
  expect(await prints(page)).toBe(0);
  // The Reports builder's own preview reads the broader GET; from the print hand-off on, none.
  const getsBefore = reportGets.length;
  await dialog.getByRole("button", { name: PRINT_ACTION, exact: true }).click();
  await expect(page).toHaveURL(/\/reports\/print\?/);
  const params = new URL(page.url()).searchParams;
  expect(params.toString()).toContain(included);
  const action = page.getByRole("button", { name: PRINT_ACTION, exact: true });
  await expect(action).toBeEnabled();
  await expect(page.getByText("CONDITION_A_INCLUDED").first()).toBeVisible();
  await expect(page.getByText("UNRELATED_CONDITION_SENTINEL")).toHaveCount(0);
  // The print route re-reviewed exactly that scope (the last preview), never the broader GET.
  const last = previews[previews.length - 1];
  expect(last).toMatchObject({ sections: ["records"], condition_ids: [included] });
  expect(reportGets.slice(getsBefore)).toEqual([]);
  expect(await prints(page)).toBe(0);
  await action.click();
  expect(await prints(page)).toBe(1);
  expect(writes).toEqual([]);
  expect(opened).toBe(0);
});

for (const win of [null, 30] as const) {
  test(`a note-only hub keeps hub_ref, empty sections/conditions and window ${win ?? "default"} through print`, async ({ page, request }) => {
    printUser ??= await registerFreshUser(request, "Print Pat Ōkubo");
    const account = printUser;
    const flags = await asUser(request, account).get(`/feature-flags?family_id=${account.familyId}`);
    expect(flags.status()).toBe(200);
    const enabled = await flags.json();
    expect(enabled.hub_builder, "hub_builder must be enabled on this test stack (web/e2e/README.md)").toBe(true);
    // Ordinary conditions exist, and must not appear in a hub-only print.
    await createRecord(account, request, "CONDITION_A_INCLUDED");
    await createRecord(account, request, "UNRELATED_CONDITION_SENTINEL");
    const created = await asUser(request, account).post(`/families/${account.familyId}/members/${account.selfMemberId}/hubs`, {
      data: { mode: "blank", title: "Fictional hub-only review" },
    });
    expect(created.status(), await created.text()).toBe(201);
    const hub = await created.json();
    const saved = await asUser(request, account).put(`/families/${account.familyId}/hubs/${encodeURIComponent(hub.id)}`, {
      data: {
        version: hub.version, title: hub.title, default_window: { preset: "90d" },
        tiles: [{ id: "note1", kind: "note", width: "full", height: "short", title: "Plan", text: "HUB_ONLY_INCLUDED" }],
      },
    });
    expect(saved.status(), await saved.text()).toBe(200);
    const hubId: string = (await saved.json()).id;

    await countPrints(page);
    await signIn(page, account);
    const { writes, reportGets, previews } = watch(page);
    await page.goto(`/hubs/${encodeURIComponent(hubId)}`);
    if (win === 30) {
      await page.getByRole("tab", { name: "30D", exact: true }).click();
    }
    await page.getByRole("button", { name: "Share", exact: true }).click();
    const dialog = flow(page);
    await reviewToDelivery(page, writes);
    await dialog.getByRole("radio", { name: "Print / PDF" }).check();
    await dialog.getByRole("button", { name: PRINT_ACTION, exact: true }).click();
    await expect(page).toHaveURL(/\/reports\/print\?/);
    await expect(page.getByRole("button", { name: PRINT_ACTION, exact: true })).toBeEnabled();
    await expect(page.getByText("HUB_ONLY_INCLUDED").first()).toBeVisible();
    await expect(page.getByText("CONDITION_A_INCLUDED")).toHaveCount(0);
    await expect(page.getByText("UNRELATED_CONDITION_SENTINEL")).toHaveCount(0);
    const last = previews[previews.length - 1];
    expect(last).toMatchObject({ hub_ref: hubId, sections: [], condition_ids: [] });
    expect(last.window_days ?? null).toBe(win);
    expect(reportGets).toEqual([]);
    expect(writes).toEqual([]);
    expect(await prints(page)).toBe(0);
    await page.getByRole("button", { name: PRINT_ACTION, exact: true }).click();
    expect(await prints(page)).toBe(1);
  });
}

test("an ordinary read-only print route prints through the authorized GET on its own click", async ({ page, request }) => {
  printUser ??= await registerFreshUser(request, "Print Pat Ōkubo");
  const account = printUser;
  await countPrints(page);
  await signIn(page, account);
  const { reportGets, writes } = watch(page);
  await page.goto(`/reports/print?member=${account.selfMemberId}&sections=profile,records`);
  const action = page.getByRole("button", { name: PRINT_ACTION, exact: true });
  await expect(action.or(page.getByText(/unavailable|couldn't|could not/i)).first()).toBeVisible({ timeout: 30_000 })
    .catch(async () => { console.log("print page:", (await page.locator("body").innerText()).slice(0, 600)); });
  await expect(action).toBeEnabled();
  expect(reportGets.length).toBeGreaterThan(0);
  expect(await prints(page)).toBe(0);
  await action.click();
  expect(await prints(page)).toBe(1);
  expect(writes).toEqual([]);
});

// --- 5. The created-link panel at every width, 200% text and a 670 px box -----

let layoutUser: FreshUser | undefined;
// A sealed link's URL is built on this device from the page origin, the activated token and the
// link key, so the long synthetic part is the token; the key after it is the device's own.
const LONG_TOKEN = `${"fictional-very-long-token-".repeat(5)}${"Z9".repeat(120)}`;
const LONG_URL = new RegExp(`^http://[^/]+/report#token=${LONG_TOKEN}&k=[A-Za-z0-9_-]{43}$`);
// Exactly 80 Unicode characters (the label cap); every character is in the BMP.
const LONG_LABEL = "診察メモ Ōkubo-Hasegawa — follow-up visit, Ifeoma Adeyemi-Thornton clinic 長谷川 ".repeat(2).slice(0, 80);

async function createdPanel(page: Page, request: import("@playwright/test").APIRequestContext, writes: string[]) {
  layoutUser ??= await registerFreshUser(request, "Layout Lin 長谷川");
  const account = layoutUser;
  const long = await addPerson(request, account, "Amina Ōkubo-Hasegawa 長谷川 Adeyemi-Thornton de la Fuente-Wolfeschlegel");
  await signIn(page, account);
  // The one controlled response: only the activated link's TOKEN is replaced, which only
  // lengthens the DISPLAYED url (the full value is what the clipboard must receive); the link,
  // its password, its key and everything else are the real ones.
  await page.route(SEALED_ACTIVATE, async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    const response = await route.fetch();
    const body = await response.json();
    // The client refuses an answer whose key-less `url` names another token than `token`
    // (outwardSeal.ts `keyedLinkUrl`), so the same replacement is made in both.
    const url = typeof body.url === "string" ? body.url.replace(body.token, LONG_TOKEN) : body.url;
    await route.fulfill({ response, json: { ...body, token: LONG_TOKEN, url } });
  });
  await page.goto(`/people/${long}`);
  await page.getByTestId("doctor.entry").click();
  await reviewToDelivery(page, writes);
  const dialog = flow(page);
  await dialog.getByLabel("Label (optional)").fill(LONG_LABEL);
  await dialog.getByRole("button", { name: CREATE_LINK, exact: true }).click();
  const panel = dialog.getByTestId("doctor-created");
  await confirmIfAsked(page, account, panel);
  return { dialog, panel };
}

test("the created panel never overflows at 320/390/670/768 px, at 200% text, or in a 670 px box", async ({ page, request }, testInfo) => {
  expect([...LONG_LABEL].length).toBe(80);
  const { writes } = watch(page);
  await page.setViewportSize({ width: 768, height: 1000 });
  const { dialog, panel } = await createdPanel(page, request, writes);
  const mints = writes.length;
  const failures: string[] = [];
  const pageOverflow: string[] = [];
  for (const width of [320, 390, 670, 768]) {
    for (const scale of [100, 200]) {
      await page.setViewportSize({ width, height: 1000 });
      await page.evaluate((s) => { document.documentElement.style.fontSize = `${s}%`; }, scale);
      const name = `${width}${scale === 200 ? "-200pct" : ""}`;
      const { widths, doc, sticking } = await measure(panel, testInfo, name);
      const offender = widths.find((w) => w.scroll > w.client + 1);
      if (offender) {
        failures.push(`${name}: first offender ${offender.tag}.${offender.classes} ${offender.scroll}>${offender.client}; ` +
          `overflowing: ${JSON.stringify(sticking)}`);
      }
      // The page BEHIND the modal is measured too and must not scroll sideways either.
      if (doc.scroll > doc.viewport + 1) pageOverflow.push(`${name}: documentElement ${doc.scroll}>${doc.viewport} ${doc.wide.join(" ")}`);
      const copy = dialog.getByRole("button", { name: "Copy Link", exact: true });
      await copy.scrollIntoViewIfNeeded();
      await expect(copy).toBeInViewport();
      await expect(dialog.getByRole("button", { name: "Copy Password", exact: true })).toBeVisible();
      if (["320", "390-200pct", "768"].includes(name)) {
        await panel.screenshot({ path: testInfo.outputPath(`doctor-created-${name}.png`) });
      }
    }
  }
  // An explicit 670 px panel BOX in a wide viewport (a 670 px viewport is not a 670 px box).
  await page.setViewportSize({ width: 1280, height: 1000 });
  await page.evaluate(() => { document.documentElement.style.fontSize = "100%"; });
  await dialog.evaluate((node) => {
    (node as HTMLElement).style.width = "670px";
    (node as HTMLElement).style.maxWidth = "670px";
  });
  const box = await measure(panel, testInfo, "670box");
  const boxOffender = box.widths.find((w) => w.scroll > w.client + 1);
  if (boxOffender) failures.push(`670box: first offender ${boxOffender.tag}.${boxOffender.classes} ${boxOffender.scroll}>${boxOffender.client}`);
  await panel.screenshot({ path: testInfo.outputPath("doctor-created-670box.png") });
  writeFileSync(testInfo.outputPath("page-overflow.json"), JSON.stringify(pageOverflow, null, 2));
  expect(failures).toEqual([]);
  expect(pageOverflow).toEqual([]);

  // Keyboard: Tab reaches Copy Link, Enter copies the FULL url and announces it; no request.
  const copy = dialog.getByRole("button", { name: "Copy Link", exact: true });
  await panel.locator("code").first().click();
  for (let n = 0; n < 40; n += 1) {
    if (await copy.evaluate((node) => node === document.activeElement)) break;
    await page.keyboard.press("Tab");
  }
  await expect(copy).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(dialog.getByText("Link copied", { exact: true })).toBeAttached();
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  expect(copied).toMatch(LONG_URL);
  // The visible cell may truncate; the copied value never does.
  expect((await panel.locator("code").first().innerText()).trim()).toBe(copied);
  expect(writes.length).toBe(mints);
});

test("a refused clipboard leaves the full value for manual copy and Copy reachable", async ({ page, request }) => {
  const { writes } = watch(page);
  await page.setViewportSize({ width: 390, height: 900 });
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: () => Promise.reject(new DOMException("denied", "NotAllowedError")), readText: () => Promise.reject(new Error("denied")) },
    });
  });
  const { dialog, panel } = await createdPanel(page, request, writes);
  const mints = writes.length;
  const copy = dialog.getByRole("button", { name: "Copy Link", exact: true });
  await copy.click();
  await expect(dialog.getByText("Couldn't copy automatically — select the link above and copy it yourself.")).toBeVisible();
  await expect(copy).toBeInViewport();
  await expect(panel.locator("code").first()).toHaveText(LONG_URL);
  expect((await panel.locator("code").first().innerText()).trim().length).toBeGreaterThan(400);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
  expect(writes.length).toBe(mints);
});
